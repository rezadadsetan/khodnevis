"""Search, Q&A, vocabulary, memory, retention, share links and Word export."""
from __future__ import annotations

import secrets
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel

from . import accounts, db, docs, worker
from .config import settings
from .pipeline import ask as qa
from .pipeline.llm import LLMError

router = APIRouter()


def _done_meetings(s, ids: list[int] | None = None, series: str | None = None, limit: int = 30):
    q = accounts.visible_filter(s.query(db.Meeting), accounts.current()).filter(db.Meeting.transcript_json.isnot(None))
    if ids:
        q = q.filter(db.Meeting.id.in_(ids))
    if series:
        q = q.filter(db.Meeting.series == series)
    return q.order_by(db.Meeting.id.desc()).limit(limit).all()


# ---------- search & ask ----------
@router.get("/api/search")
def search(q: str, series: str = ""):
    if len(q.strip()) < 2:
        return []
    with db.get_session() as s:
        return qa.search(_done_meetings(s, series=series or None, limit=1000), q)


class AskBody(BaseModel):
    question: str
    history: list[dict] | None = None
    series: str | None = None
    meeting_ids: list[int] | None = None


def _ask(meetings, body: AskBody) -> dict:
    if not body.question.strip():
        raise HTTPException(422, "پرسش خالی است.")
    if not meetings:
        raise HTTPException(404, "جلسهٔ پردازش‌شده‌ای برای پرسش پیدا نشد.")
    try:
        result = qa.ask(meetings, body.question[:1000], body.history)
    except LLMError as e:
        raise HTTPException(502, f"مدل هوش مصنوعی پاسخ نداد: {e}") from e
    titles = {m.id: m.title for m in meetings}
    for c in result["citations"]:
        c["title"] = titles.get(c["meeting_id"], "")
    return result


@router.post("/api/meetings/{meeting_id}/ask")
def ask_meeting(meeting_id: int, body: AskBody):
    with db.get_session() as s:
        return _ask(_done_meetings(s, ids=[meeting_id]), body)


@router.post("/api/ask")
def ask_many(body: AskBody):
    with db.get_session() as s:
        return _ask(_done_meetings(s, ids=body.meeting_ids, series=body.series or None, limit=12), body)


# ---------- workspace settings ----------
class SettingsBody(BaseModel):
    glossary: str | None = None
    memory_enabled: bool | None = None
    delete_audio_after_processing: bool | None = None
    retention_hours: float | None = None


def _settings() -> dict:
    p = accounts.current()
    return {
        "glossary": db.user_setting("glossary", p.id),
        "memory_enabled": db.user_setting("memory_enabled", p.id) == "1",
        "delete_audio_after_processing": db.get_setting("delete_audio_after_processing") == "1",
        "retention_hours": float(db.get_setting("retention_hours") or 0),
        "llm_configured": bool(settings.llm_model),
        "can_edit_workspace": p.is_admin,
    }


@router.get("/api/settings")
def get_settings():
    return _settings()


@router.put("/api/settings")
def put_settings(body: SettingsBody):
    p = accounts.current()
    if body.glossary is not None:
        db.set_setting(f"glossary:u{p.id}", body.glossary.strip()[:8000])
    if body.memory_enabled is not None:
        db.set_setting(f"memory_enabled:u{p.id}", "1" if body.memory_enabled else "0")
    if body.delete_audio_after_processing is not None or body.retention_hours is not None:
        if not p.is_admin:
            raise HTTPException(403, "فقط مدیر سیستم تنظیمات نگهداری داده را تغییر می‌دهد.")
    if body.delete_audio_after_processing is not None:
        db.set_setting("delete_audio_after_processing", "1" if body.delete_audio_after_processing else "0")
    if body.retention_hours is not None:
        if not 0 <= body.retention_hours <= 24 * 3650:
            raise HTTPException(422, "مدت نگهداری نامعتبر است.")
        db.set_setting("retention_hours", str(body.retention_hours))
    return _settings()


# ---------- memory ----------
class MemoryBody(BaseModel):
    text: str


def _mem(r: db.Memory) -> dict:
    return {"id": r.id, "text": r.text, "source_meeting_id": r.source_meeting_id, "created_at": r.created_at.isoformat()}


@router.get("/api/memory")
def list_memory():
    with db.get_session() as s:
        uid = accounts.current().id
        return [_mem(r) for r in s.query(db.Memory).filter(db.Memory.user_id == uid).order_by(db.Memory.id.desc())]


@router.post("/api/memory")
def add_memory(body: MemoryBody):
    text = body.text.strip()
    if not text:
        raise HTTPException(422, "متن خالی است.")
    with db.get_session() as s:
        r = db.Memory(text=text[:500], user_id=accounts.current().id)
        s.add(r)
        s.commit()
        return _mem(r)


@router.patch("/api/memory/{mem_id}")
def edit_memory(mem_id: int, body: MemoryBody):
    with db.get_session() as s:
        r = s.get(db.Memory, mem_id)
        if r is None or r.user_id != accounts.current().id:
            raise HTTPException(404, "پیدا نشد.")
        r.text = body.text.strip()[:500]
        s.commit()
        return _mem(r)


@router.delete("/api/memory/{mem_id}")
def delete_memory(mem_id: int):
    with db.get_session() as s:
        s.query(db.Memory).filter(db.Memory.id == mem_id, db.Memory.user_id == accounts.current().id).delete()
        s.commit()
    return {"ok": True}


@router.delete("/api/memory")
def clear_memory():
    with db.get_session() as s:
        s.query(db.Memory).filter(db.Memory.user_id == accounts.current().id).delete()
        s.commit()
    return {"ok": True}


# ---------- share links ----------
def _meeting(s, meeting_id: int, level: str = "edit") -> db.Meeting:
    m = s.get(db.Meeting, meeting_id)
    if m is None:
        raise HTTPException(404, "Meeting not found")
    accounts.require(m, level)
    return m


@router.post("/api/meetings/{meeting_id}/share")
def share(meeting_id: int):
    with db.get_session() as s:
        m = _meeting(s, meeting_id)
        if not m.share_token:
            m.share_token = secrets.token_urlsafe(18)
            m.share_views, m.share_last_view = 0, None
        s.commit()
        return {"token": m.share_token, "views": m.share_views}


@router.delete("/api/meetings/{meeting_id}/share")
def unshare(meeting_id: int):
    with db.get_session() as s:
        m = _meeting(s, meeting_id)
        m.share_token = None
        s.commit()
    return {"ok": True}


@router.get("/api/public/share/{token}")
def public_share(token: str):
    """Read-only minutes and transcript for whoever has the link. Never the audio."""
    if len(token) < 16:
        raise HTTPException(404, "این لینک معتبر نیست.")
    with db.get_session() as s:
        m = s.query(db.Meeting).filter(db.Meeting.share_token == token).first()
        if m is None or m.status != "done":
            raise HTTPException(404, "این لینک معتبر نیست یا باطل شده است.")
        m.share_views += 1
        m.share_last_view = datetime.now(timezone.utc)
        s.commit()
        return {"title": m.title, "kind": m.kind, "created_at": m.created_at.isoformat(), "duration": m.duration,
                "minutes": m.minutes, "transcript": [{"start": r["start"], "speaker": m.speaker_names.get(r.get("speaker"), r.get("speaker")),
                                                      "text": r["text"]} for r in m.transcript]}


# ---------- export & audio ----------
@router.get("/api/meetings/{meeting_id}/export.docx")
def export_docx(meeting_id: int, transcript: bool = True):
    with db.get_session() as s:
        m = _meeting(s, meeting_id, "view")
        data = docs.to_docx(m, transcript)
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    headers={"Content-Disposition": f'attachment; filename="meeting-{meeting_id}.docx"'})


@router.delete("/api/meetings/{meeting_id}/audio")
def delete_meeting_audio(meeting_id: int):
    with db.get_session() as s:
        m = _meeting(s, meeting_id)
        if m.status in worker.PENDING:
            raise HTTPException(409, "جلسه در حال پردازش است.")
    worker.delete_audio(meeting_id)
    return {"ok": True}
