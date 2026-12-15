"""FastAPI app: JSON API + the static single-page web UI."""
from __future__ import annotations

import json
import logging
import mimetypes
import secrets
import shutil
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func
from pydantic import BaseModel

from . import accounts, db, docs, export, features, mattermost, team, worker
from .config import settings
from .pipeline import quality, followup

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


class _IgnoreClientDisconnects(logging.Filter):
    """On Windows, asyncio logs a scary traceback whenever the browser aborts a request
    (e.g. the audio player seeking). It is harmless, so hide it."""

    def filter(self, record: logging.LogRecord) -> bool:
        exc = record.exc_info[1] if record.exc_info else None
        return not isinstance(exc, (ConnectionResetError, ConnectionAbortedError))


logging.getLogger("asyncio").addFilter(_IgnoreClientDisconnects())

mimetypes.add_type("application/manifest+json", ".webmanifest")
STATIC = Path(__file__).parent / "static"
ALLOWED_EXT = {
    ".mp3", ".wav", ".m4a", ".aac", ".ogg", ".oga", ".opus", ".flac", ".wma", ".amr", ".3gp",
    ".webm", ".mp4", ".mkv", ".mov", ".avi",
}


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init_db()
    accounts.bootstrap()
    with db.get_session() as s:
        if followup.backfill(s):
            s.commit()
    worker.start()
    yield


app = FastAPI(title="Meeting Assistant", lifespan=lifespan, dependencies=[Depends(accounts.authenticate)])


def _summary(m: db.Meeting) -> dict:
    a = m.analytics or {}
    return {
        "id": m.id,
        "title": m.title,
        "quality_mode": m.quality_mode,
        "audio_review": bool(m.audio_review),
        "audio_profile": m.audio_profile,
        "created_at": m.created_at.isoformat(),
        "status": m.status,
        "progress": m.progress,
        "duration": m.duration,
        "score": a.get("score"),
        "error": m.error,
        "series": m.series,
        "kind": m.kind or "meeting",
        "owner_id": m.owner_id,
        "team_id": m.team_id,
        "source": m.source,
    }


def _detail(m: db.Meeting) -> dict:
    d = _summary(m)
    d.update(
        language=m.language,
        output_language=m.output_language,
        detected_language=m.detected_language,
        agenda=m.agenda,
        attendees=m.attendees,
        num_speakers=m.num_speakers,
        hourly_cost=m.hourly_cost,
        currency=settings.currency,
        original_filename=m.original_filename,
        transcript=m.transcript,
        speaker_names=m.speaker_names,
        minutes=m.minutes,
        analytics=m.analytics,
        followups=m.followups,
        posted_at=m.posted_at.isoformat() if m.posted_at else None,
        post_error=m.post_error,
        criteria=m.criteria,
        has_context_doc=bool(m.context_doc),
        share_token=m.share_token,
        share_views=m.share_views,
        share_last_view=m.share_last_view.isoformat() if m.share_last_view else None,
        audio_deleted=bool(m.audio_deleted),
    )
    return d


def _get(s, meeting_id: int, level: str = "edit") -> db.Meeting:
    """Load a meeting the caller may use. 'edit' (the default) needs owner, team or admin access."""
    m = s.get(db.Meeting, meeting_id)
    if m is None:
        raise HTTPException(404, "Meeting not found")
    accounts.require(m, level)
    return m


@app.get("/api/config")
def get_config():
    return {
        "default_language": settings.default_language,
        "default_hourly_cost": settings.default_hourly_cost,
        "currency": settings.currency,
        "whisper_model": settings.whisper_model,
        "transcribe_engine": settings.transcribe_engine,
        "diarization_enabled": settings.diarization_enabled,
        "llm_configured": bool(settings.llm_model),
        "second_model_ready": (quality.model_path() / "model.bin").is_file(),
        "cleanup_provider": settings.cleanup_provider,
        "transcript_cleanup": settings.transcript_cleanup and settings.cleanup_configured,
        "mattermost_enabled": mattermost.enabled(),
        "mattermost_auto_post": settings.mattermost_auto_post,
        "max_upload_mb": settings.max_upload_mb,
        "max_audio_seconds": settings.max_audio_seconds,
    }


def _set_series(s, m: db.Meeting, name: str, channel: str | None = None) -> None:
    name = name.strip()
    m.series = name
    for it in s.query(db.ActionItem).filter(db.ActionItem.meeting_id == m.id):
        it.series = name
    if name:
        p = accounts.current()
        ser = s.get(db.Series, name)
        if ser is None:
            ser = db.Series(name=name, owner_id=p.id)
        elif not (p.is_admin or ser.owner_id in (None, p.id) or name in accounts.series_names(p.id)):
            raise HTTPException(403, "این نام سری متعلق به کس دیگری است. نام دیگری انتخاب کنید یا از صاحب سری دعوت بگیرید.")
        if channel is not None:
            ser.mattermost_channel = channel.strip().lstrip("~")
        s.add(ser)


@app.get("/api/series")
def list_series():
    with db.get_session() as s:
        p = accounts.current()
        counts = dict(accounts.visible_filter(s.query(db.Meeting.series, func.count(db.Meeting.id)), p).group_by(db.Meeting.series))
        own = {x.name: x for x in s.query(db.Series)}
        mine = accounts.series_names(p.id)
        channels = {n: x.mattermost_channel for n, x in own.items() if p.is_admin or x.owner_id == p.id or n in mine or n in counts}
        names = sorted({n for n in counts if n} | set(channels))
        return [{"name": n, "meetings": counts.get(n, 0), "mattermost_channel": channels.get(n, "")} for n in names]


@app.get("/api/meetings")
def list_meetings():
    with db.get_session() as s:
        rows = accounts.visible_filter(s.query(db.Meeting), accounts.current()).order_by(db.Meeting.id.desc()).all()
        return [_summary(m) for m in rows]


@app.post("/api/meetings")
def create_meeting(
    file: UploadFile = File(...),
    quality_mode: str = Form("standard"),
    audio_review: bool = Form(False),
    title: str = Form(""),
    language: str = Form(""),
    output_language: str = Form(""),
    agenda: str = Form(""),
    attendees: int = Form(0),
    num_speakers: int = Form(0),
    hourly_cost: float = Form(-1),
    series: str = Form(""),
    mattermost_channel: str | None = Form(None),
    kind: str = Form("meeting"),
    criteria: str = Form(""),
    attachment: UploadFile | None = File(None),
    team_id: int | None = Form(None),
    request: Request = None,
):
    p = accounts.current()
    if team_id is not None and not (p.is_admin or accounts.is_team_member(p.id, team_id)):
        raise HTTPException(403, "عضو این تیم نیستید.")
    if p.token_team_id is not None:
        team_id = p.token_team_id
    source = "api" if p.via == "token" else "web"
    idem = (request.headers.get("idempotency-key", "").strip()[:100] if request is not None else "") or None
    if idem:
        with db.get_session() as s:
            prior = s.query(db.Meeting).filter(db.Meeting.owner_id == p.id, db.Meeting.idempotency_key == idem).first()
            if prior is not None:
                return _summary(prior)
    if kind not in docs.KIND_LABEL:
        raise HTTPException(422, "نوع ضبط نامعتبر است.")
    if language not in ("", "fa", "en", "auto") or output_language not in ("", "fa", "en"):
        raise HTTPException(422, "فقط فارسی و انگلیسی پشتیبانی می‌شود.")
    context_doc = ""
    if attachment is not None and attachment.filename:
        data = attachment.file.read(5 * 1024 * 1024 + 1)
        if len(data) > 5 * 1024 * 1024:
            raise HTTPException(413, "حجم پیوست بیشتر از ۵ مگابایت است.")
        try:
            context_doc = docs.attachment_text(attachment.filename, data)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
    if quality_mode not in ("fast", "standard", "accurate"):
        raise HTTPException(422, "حالت پردازش نامعتبر است.")
    if audio_review and not (quality_mode == "accurate" and settings.cleanup_provider == "gemini"
                             and settings.transcript_cleanup and settings.cleanup_configured
                             and settings.transcribe_engine == "whisper"):
        raise HTTPException(422, "بازشنوی صوت با این تنظیمات در دسترس نیست.")
    if not 0 <= num_speakers <= 30:
        raise HTTPException(422, "تعداد گویندگان باید بین صفر و ۳۰ باشد.")
    ext = Path(file.filename or "").suffix.lower() or ".webm"
    if ext not in ALLOWED_EXT:
        raise HTTPException(400, f"Unsupported file type {ext}")
    lang = language or settings.default_language
    with db.get_session() as s:
        m = db.Meeting(
            quality_mode=quality_mode,
            audio_review=int(audio_review),
            title=title.strip() or Path(file.filename or "Meeting").stem,
            language=lang,
            output_language=output_language or (lang if lang in ("fa", "en") else "fa"),
            agenda=agenda,
            attendees=max(attendees, 0),
            num_speakers=max(num_speakers, 0),
            hourly_cost=settings.default_hourly_cost if hourly_cost < 0 else hourly_cost,
            audio_path="",
            original_filename=file.filename or "",
            kind=kind,
            criteria=criteria.strip()[:4000],
            context_doc=context_doc,
            owner_id=p.id,
            team_id=team_id,
            idempotency_key=idem,
            source=source,
        )
        s.add(m)
        _set_series(s, m, series, mattermost_channel)
        s.flush()
        folder = settings.uploads_dir / str(m.id)
        folder.mkdir(parents=True, exist_ok=True)
        dest = folder / f"original{ext}"
        limit = settings.max_upload_mb * 1024 * 1024
        written = 0
        with dest.open("wb") as f:
            while chunk := file.file.read(1024 * 1024):
                written += len(chunk)
                if written > limit:
                    break
                f.write(chunk)
        if written > limit:
            s.rollback()
            shutil.rmtree(folder, ignore_errors=True)
            raise HTTPException(413, f"حجم فایل بیشتر از {settings.max_upload_mb} مگابایت است.")
        m.audio_path = str(dest)
        s.commit()
        worker.enqueue(m.id)
        return _summary(m)


@app.get("/api/meetings/{meeting_id}")
def get_meeting(meeting_id: int):
    with db.get_session() as s:
        m = _get(s, meeting_id, "view")
        d = _detail(m)
        level = accounts.access(accounts.current(), m)
        d["access"] = level
        if level != "full":  # series members: minutes and text, never the audio or the attachment
            d.update(share_token=None, share_views=0, audio_deleted=True, original_filename="", has_context_doc=False)
        return d


@app.get("/api/meetings/{meeting_id}/corrections.jsonl")
def corrections(meeting_id: int):
    with db.get_session() as session:
        rows = _get(session, meeting_id).transcript
    pairs = ({"start": row["start"], "end": row["end"], "raw": row["raw"],
              "before": row.get("prior_text", row["raw"]), "approved": row["text"]}
             for row in rows if row.get("reviewed") and row.get("raw"))
    return PlainTextResponse("".join(json.dumps(pair, ensure_ascii=False) + "\n" for pair in pairs),
                             headers={"Content-Disposition": f"attachment; filename=review-{meeting_id}.jsonl"})


class CaptionCorrection(BaseModel):
    index: int
    original: str
    replacement: str
    speaker: str | None = None
    original_speaker: str | None = None


@app.patch("/api/meetings/{meeting_id}/caption")
def correct_caption(meeting_id: int, change: CaptionCorrection):
    replacement = change.replacement.strip()
    if not replacement or len(replacement) > 5000:
        raise HTTPException(422, "متن باید بین ۱ تا ۵۰۰۰ نویسه باشد.")
    with db.get_session() as s:
        m = _get(s, meeting_id)
        rows = m.transcript
        if m.status in worker.PENDING or not 0 <= change.index < len(rows):
            raise HTTPException(409, "در حال پردازش یا شماره بخش نامعتبر است.")
        row = rows[change.index]
        if row["text"] != change.original:
            raise HTTPException(409, "متن تغییر کرده است. صفحه را تازه کنید.")
        if change.speaker is not None:
            if row["speaker"] != change.original_speaker:
                raise HTTPException(409, "گوینده تغییر کرده است. صفحه را تازه کنید.")
            if change.speaker not in {r["speaker"] for r in rows}:
                raise HTTPException(422, "گوینده در این جلسه وجود ندارد.")
            row["speaker_uncertain"] = False
            if change.speaker != row["speaker"]:
                row.setdefault("original_speaker", row["speaker"])
                row.update(speaker=change.speaker, speaker_uncertain=False)
        row.setdefault("raw", row["text"])
        if row["text"] != replacement:
            row.setdefault("prior_text", row["text"])
        row.update(text=replacement, reviewed=True, needs_review=False)
        old = m.transcript_json
        updated = s.query(db.Meeting).filter(
            db.Meeting.id == meeting_id, db.Meeting.transcript_json == old,
            db.Meeting.status == m.status
        ).update({"transcript_json": json.dumps(rows, ensure_ascii=False)}, synchronize_session=False)
        if not updated:
            raise HTTPException(409, "متن تغییر کرده است. صفحه را تازه کنید.")
        if change.speaker is not None and m.minutes is not None:
            s.refresh(m)
            m.analytics_json = json.dumps(worker.recompute_analytics(m), ensure_ascii=False)
        s.commit()
        return row


class MeetingUpdate(BaseModel):
    title: str | None = None
    agenda: str | None = None
    attendees: int | None = None
    hourly_cost: float | None = None
    output_language: str | None = None
    speaker_names: dict[str, str] | None = None
    minutes: dict | None = None  # allow manual edits to minutes
    series: str | None = None
    mattermost_channel: str | None = None


@app.patch("/api/meetings/{meeting_id}")
def update_meeting(meeting_id: int, body: MeetingUpdate):
    with db.get_session() as s:
        m = _get(s, meeting_id)
        for field in ("title", "agenda", "attendees", "hourly_cost", "output_language"):
            val = getattr(body, field)
            if val is not None:
                setattr(m, field, val)
        if body.speaker_names is not None:
            names = {k: v.strip() for k, v in body.speaker_names.items() if v and v.strip()}
            m.speaker_names_json = json.dumps(names, ensure_ascii=False)
        if body.series is not None:
            _set_series(s, m, body.series, body.mattermost_channel)
        if body.minutes is not None:
            m.minutes_json = json.dumps(body.minutes, ensure_ascii=False)
            followup.sync_meeting_items(s, m)
        if m.minutes is not None:
            m.analytics_json = json.dumps(worker.recompute_analytics(m), ensure_ascii=False)
        s.commit()
        return _detail(m)


@app.post("/api/meetings/{meeting_id}/regenerate")
def regenerate(meeting_id: int, scope: str = "minutes"):
    """scope=minutes: re-run the minutes only (e.g. after renaming speakers).
    scope=cleanup: re-run the transcript correction + minutes. scope=full: redo everything."""
    with db.get_session() as s:
        m = _get(s, meeting_id)
        if m.status in worker.PENDING:
            raise HTTPException(409, "Meeting is already being processed")
        if scope not in ("minutes", "cleanup", "full"):
            raise HTTPException(400, "scope must be minutes, cleanup or full")
        if scope in ("full", "cleanup") and any(row.get("reviewed") for row in m.transcript):
            raise HTTPException(409, "این پردازش ویرایش دستی را بازنویسی می‌کند. فقط صورت‌جلسه را بازسازی کنید.")
        if scope in ("minutes", "cleanup") and not m.transcript_json:
            scope = "full"
        m.status, m.progress, m.error = "queued", 0.0, None
        s.commit()
    worker.enqueue(meeting_id, scope)
    return {"ok": True}


@app.delete("/api/meetings/{meeting_id}")
def delete_meeting(meeting_id: int):
    with db.get_session() as s:
        m = _get(s, meeting_id)
        if m.status in worker.PENDING and m.status != "queued":
            raise HTTPException(409, "Meeting is being processed; try again when it finishes")
        folder = Path(m.audio_path).parent
        followup.delete_meeting(s, m)
        s.delete(m)
        s.commit()
    if folder.is_dir() and folder.parent == settings.uploads_dir:
        shutil.rmtree(folder, ignore_errors=True)
    return {"ok": True}


@app.get("/api/meetings/{meeting_id}/audio")
def get_audio(meeting_id: int):
    with db.get_session() as s:
        m = _get(s, meeting_id)
    wav = worker.wav_path_for(m)
    path = wav if wav.exists() else Path(m.audio_path)
    if not path.exists():
        raise HTTPException(404, "Audio not found")
    return FileResponse(path)


@app.get("/api/meetings/{meeting_id}/export.md", response_class=PlainTextResponse)
def export_md(meeting_id: int):
    with db.get_session() as s:
        m = _get(s, meeting_id, "view")
    return PlainTextResponse(
        export.to_markdown(m),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="meeting-{m.id}.md"'},
    )


@app.post("/api/meetings/{meeting_id}/post-mattermost")
def post_to_mattermost(meeting_id: int):
    with db.get_session() as s:
        m = _get(s, meeting_id)
        if m.minutes is None:
            raise HTTPException(409, "Minutes are not ready yet")
    try:
        mattermost.post_meeting(meeting_id)
    except mattermost.MattermostError as e:
        raise HTTPException(502, str(e)) from e
    return {"ok": True}


def _item_dict(it: db.ActionItem, meetings: dict[int, db.Meeting]) -> dict:
    src = meetings.get(it.meeting_id)
    closed = meetings.get(it.closed_meeting_id) if it.closed_meeting_id else None
    return {
        "id": it.id, "task": it.task, "owner": it.owner, "due": it.due, "status": it.status,
        "status_note": it.status_note, "times_carried": it.times_carried, "series": it.series,
        "meeting_id": it.meeting_id, "meeting_title": src.title if src else "",
        "meeting_date": src.created_at.isoformat() if src else None,
        "closed_meeting_id": it.closed_meeting_id, "closed_meeting_title": closed.title if closed else None,
    }


@app.get("/api/action-items")
def list_action_items(status: str = "open", series: str | None = None, owner: str | None = None):
    with db.get_session() as s:
        visible = accounts.visible_filter(s.query(db.Meeting.id), accounts.current())
        q = s.query(db.ActionItem).filter(db.ActionItem.meeting_id.in_(visible.scalar_subquery()))
        if status != "all":
            q = q.filter(db.ActionItem.status == status)
        if series is not None:
            q = q.filter(db.ActionItem.series == series)
        if owner is not None:
            q = q.filter(db.ActionItem.owner.is_(None) if owner == "" else db.ActionItem.owner == owner)
        items = q.order_by(db.ActionItem.owner, db.ActionItem.id).all()
        ids = {i.meeting_id for i in items} | {i.closed_meeting_id for i in items if i.closed_meeting_id}
        meetings = {m.id: m for m in s.query(db.Meeting).filter(db.Meeting.id.in_(ids))} if ids else {}
        return [_item_dict(i, meetings) for i in items]


class ActionItemUpdate(BaseModel):
    status: str | None = None
    owner: str | None = None
    due: str | None = None


@app.patch("/api/action-items/{item_id}")
def update_action_item(item_id: int, body: ActionItemUpdate):
    with db.get_session() as s:
        it = s.get(db.ActionItem, item_id)
        if it is None:
            raise HTTPException(404, "Action item not found")
        _get(s, it.meeting_id)
        if body.status is not None:
            if body.status not in ("open", "done", "dropped"):
                raise HTTPException(400, "status must be open, done or dropped")
            if body.status != it.status:
                it.status = body.status
                it.closed_meeting_id = None
                it.status_note = "" if body.status == "open" else "updated manually"
        if body.owner is not None:
            it.owner = body.owner.strip() or None
        if body.due is not None:
            it.due = body.due.strip() or None
        s.commit()
        m = s.get(db.Meeting, it.meeting_id)
        return _item_dict(it, {m.id: m} if m else {})


app.include_router(features.router)
app.include_router(team.router)
app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")
