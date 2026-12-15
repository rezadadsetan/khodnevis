"""Single background worker thread that processes meetings one at a time.

One at a time is deliberate: Whisper and the diarization model are memory-heavy, and a
laptop or a single GPU server is best used sequentially. Jobs survive restarts because
the queue is rebuilt from the database status on startup.
"""
from __future__ import annotations

import json
import logging
import queue
import threading
import time
import traceback
from pathlib import Path

from . import db, mattermost
from .config import settings
from .pipeline import analytics, audio, audio_llm, cleanup, diarize, followup, minutes, quality, transcribe

log = logging.getLogger(__name__)

_jobs: "queue.Queue[tuple[str, int]]" = queue.Queue()
_started = False

_ENV_GLOSSARY = settings.glossary

PENDING = ("queued", "transcribing", "diarizing", "correcting", "summarizing")


def enqueue(meeting_id: int, kind: str = "full") -> None:
    _jobs.put((kind, meeting_id))


def _update(meeting_id: int, **fields) -> None:
    with db.get_session() as s:
        m = s.get(db.Meeting, meeting_id)
        if m is None:
            return
        for k, v in fields.items():
            setattr(m, k, v)
        s.commit()


class _Throttle:
    """Avoid writing progress to SQLite on every segment."""

    def __init__(self, meeting_id: int):
        self.meeting_id, self.last = meeting_id, 0.0

    def __call__(self, p: float) -> None:
        now = time.monotonic()
        if now - self.last > 1.0 or p >= 1.0:
            self.last = now
            _update(self.meeting_id, progress=round(p, 3))


def wav_path_for(m: db.Meeting) -> Path:
    return Path(m.audio_path).parent / "audio16k.wav"


def recompute_analytics(m: db.Meeting) -> dict | None:
    if m.minutes is None:
        return None
    return analytics.compute(
        segments=m.transcript,
        names=m.speaker_names,
        minutes=m.minutes,
        duration=m.duration,
        attendees=m.attendees,
        hourly_cost=m.hourly_cost,
        has_agenda=bool(m.agenda.strip()),
        diarized=len({s["speaker"] for s in m.transcript}) > 1,
        followups=m.followups,
    )


def _run_minutes(meeting_id: int) -> None:
    _update(meeting_id, status="summarizing", progress=0.0)
    with db.get_session() as s:
        m = s.get(db.Meeting, meeting_id)
        # Undo what an earlier run of this meeting changed, then look at the series' open items
        followup.revert(s, m)
        s.flush()
        items = followup.previous_open_items(s, m)
        titles = {mid: t for mid, t in s.query(db.Meeting.id, db.Meeting.title).filter(
            db.Meeting.id.in_({it.meeting_id for it in items}))} if items else {}
        s.commit()
        prev = followup.prompt_items(items, titles)

    result = minutes.generate_minutes(
        segments=m.transcript,
        speaker_names=m.speaker_names,
        title=m.title,
        agenda=m.agenda,
        output_language=m.output_language,
        on_progress=_Throttle(meeting_id),
        previous_items=prev,
        kind=m.kind or "meeting",
        context_doc=m.context_doc or "",
        criteria=m.criteria or "",
        glossary=glossary_for(m),
        memory=db.memory_lines(user_id=m.owner_id, team_id=m.team_id) if memory_on(m) else [],
    )
    learned = result.pop("memory", [])

    first_completion = False
    with db.get_session() as s:
        m = s.get(db.Meeting, meeting_id)
        items = [s.get(db.ActionItem, p["id"]) for p in prev]
        items = [it for it in items if it is not None and it.status == "open"]
        followup.apply(s, m, items, result.pop("follow_ups", []), titles)
        m.minutes_json = json.dumps(result, ensure_ascii=False)
        followup.sync_meeting_items(s, m)
        m.analytics_json = json.dumps(recompute_analytics(m), ensure_ascii=False)
        first_completion = m.posted_at is None
        m.status, m.progress, m.error = "done", 1.0, None
        if learned and memory_on(m) and settings.llm_model:
            known = {x.strip() for x in db.memory_lines(500, user_id=m.owner_id, team_id=m.team_id)}
            for fact in learned:
                if fact.strip() and fact.strip() not in known:
                    s.add(db.Memory(text=fact.strip()[:500], source_meeting_id=meeting_id, user_id=m.owner_id))
        s.commit()
    notify(meeting_id, "meeting.done")
    if db.get_setting("delete_audio_after_processing") == "1":
        delete_audio(meeting_id)

    if first_completion and mattermost.enabled() and settings.mattermost_auto_post:
        try:
            mattermost.post_meeting(meeting_id)
            log.info("Posted meeting %s to Mattermost", meeting_id)
        except mattermost.MattermostError as e:
            log.warning("Could not post meeting %s to Mattermost: %s", meeting_id, e)


def _run_cleanup(meeting_id: int, diarized: bool, retry_audio: bool = False) -> None:
    """LLM correction of the transcript (misheard words, and speakers if not diarized)."""
    if not settings.transcript_cleanup or not settings.cleanup_configured:
        return
    with db.get_session() as s:
        m = s.get(db.Meeting, meeting_id)
    _update(meeting_id, status="correcting", progress=0.0)
    assign = not diarized and m.num_speakers != 1
    rows = m.transcript
    if retry_audio and m.quality_mode == "accurate" and m.audio_review and settings.cleanup_provider == "gemini":
        pending = [row for row in rows if row.get("audio_pending")]
        for targets in quality.windows(pending):
            quality.review_audio(wav_path_for(m), targets)
        if pending:
            _update(meeting_id, transcript_json=json.dumps(rows, ensure_ascii=False))
    segments, speakers = cleanup.correct_transcript(
        segments=rows,
        language=m.detected_language or m.language,
        title=m.title,
        agenda=m.agenda,
        num_speakers=m.num_speakers,
        assign_speakers=assign,
        on_progress=_Throttle(meeting_id),
    )
    log.info("Transcript corrected for meeting %s (speakers: %s)", meeting_id, speakers or "kept")
    _update(meeting_id, transcript_json=json.dumps(segments, ensure_ascii=False))


def _is_diarized(segments: list[dict]) -> bool:
    return any(s.get("diarized") for s in segments)


def _run_full(meeting_id: int) -> None:
    with db.get_session() as s:
        m = s.get(db.Meeting, meeting_id)
    if m is None:
        return
    src = Path(m.audio_path)
    wav = wav_path_for(m)

    _update(meeting_id, status="transcribing", progress=0.0, error=None)
    settings.glossary = glossary_for(m) or _ENV_GLOSSARY
    audio.to_wav16k(src, wav)
    duration = audio.duration_seconds(wav)
    _update(meeting_id, duration=duration)
    if duration > settings.max_audio_seconds:
        raise RuntimeError(f"مدت صدا بیشتر از {settings.max_audio_seconds // 60} دقیقه است و پردازش نمی‌شود.")

    engine = settings.transcribe_engine
    if engine in ("llm_audio", "auto"):
        # The audio LLM already understands context and separates speakers: no diarization/correction needed
        try:
            segments = audio_llm.transcribe(
                wav, duration, m.language, m.title, m.agenda, m.num_speakers, on_progress=_Throttle(meeting_id)
            )
        except Exception as e:  # noqa: BLE001
            if engine != "auto":
                raise
            log.warning("Audio LLM transcription failed (%s); falling back to Whisper", str(e)[:300])
            _update(meeting_id, status="transcribing", progress=0.0)
        else:
            lang = m.language if m.language in ("fa", "en") else "fa"
            _update(meeting_id, transcript_json=json.dumps(segments, ensure_ascii=False), detected_language=lang)
            _run_minutes(meeting_id)
            return

    segments, lang = transcribe.transcribe(wav, m.language, duration, on_progress=_Throttle(meeting_id))
    checkpoint = [{k: v for k, v in row.items() if k != "_words"} for row in segments]
    _update(meeting_id, transcript_json=json.dumps(checkpoint, ensure_ascii=False), detected_language=lang)

    if diarize.available() and (settings.diarization_model != "sherpa" or m.num_speakers > 1):
        _update(meeting_id, status="diarizing", progress=0.0)
        if settings.diarization_model == "sherpa":
            turns = diarize.cpu_turns(wav, m.num_speakers, _Throttle(meeting_id))
        else:
            turns = diarize.diarize(wav, m.num_speakers)
        if turns:
            if engine != "whisper_cpp" and lang == "fa" and settings.diarization_model == "sherpa":
                segments = diarize.recover_speech(segments, turns, wav)
            segments = diarize.assign_speakers(segments, turns)
            if settings.diarization_model == "sherpa":
                diarize.refine_unmatched(segments, turns, wav)
            for seg in segments:
                seg["diarized"] = True
    for seg in segments:
        seg.pop("_words", None)
    _update(meeting_id, transcript_json=json.dumps(segments, ensure_ascii=False))

    if engine == "whisper" and m.quality_mode != "fast" and segments:
        _update(meeting_id, status="correcting", progress=0.0)
        audio_allowed = bool(m.audio_review and settings.transcript_cleanup
                             and settings.cleanup_provider == "gemini" and settings.cleanup_configured)
        profile = quality.review(segments, wav, lang, m.quality_mode, audio_allowed, _Throttle(meeting_id))
        _update(meeting_id, audio_profile=profile or "original")
        _update(meeting_id, transcript_json=json.dumps(segments, ensure_ascii=False))
    _run_cleanup(meeting_id, diarized=_is_diarized(segments))

    _run_minutes(meeting_id)


def _loop() -> None:
    while True:
        kind, meeting_id = _jobs.get()
        log.info("Processing meeting %s (%s)", meeting_id, kind)
        try:
            if kind == "minutes":
                _run_minutes(meeting_id)
            elif kind == "cleanup":
                with db.get_session() as s:
                    m = s.get(db.Meeting, meeting_id)
                _run_cleanup(meeting_id, diarized=_is_diarized(m.transcript), retry_audio=True)
                _run_minutes(meeting_id)
            else:
                _run_full(meeting_id)
        except Exception as e:  # noqa: BLE001
            log.error("Meeting %s failed: %s\n%s", meeting_id, e, traceback.format_exc())
            _update(meeting_id, status="failed", error=str(e)[:2000])
            notify(meeting_id, "meeting.failed")
        finally:
            _jobs.task_done()


def glossary_for(m: db.Meeting) -> str:
    """Owner's personal vocabulary plus the team's shared vocabulary."""
    parts = [db.user_setting("glossary", m.owner_id).strip()]
    if m.team_id is not None:
        with db.get_session() as s:
            t = s.get(db.Team, m.team_id)
            parts.append((t.glossary if t else "").strip())
    if m.owner_id is None:
        parts.append(db.get_setting("glossary").strip())
    return "\n".join(p for p in parts if p)


def memory_on(m: db.Meeting) -> bool:
    return db.user_setting("memory_enabled", m.owner_id) == "1"


def notify(meeting_id: int, event: str) -> None:
    """Record the event and call the owner's webhooks. Never fails the meeting."""
    try:
        db.add_event(meeting_id, event)
        from . import integrations
        integrations.fire_webhooks(meeting_id, event)
    except Exception as e:  # noqa: BLE001
        log.warning("Notifying %s for meeting %s failed: %s", event, meeting_id, e)


def delete_audio(meeting_id: int) -> None:
    """Remove the audio files of a meeting but keep its transcript and minutes."""
    with db.get_session() as s:
        m = s.get(db.Meeting, meeting_id)
        if m is None or m.audio_deleted:
            return
        folder = Path(m.audio_path).parent
        if folder.is_dir() and folder.parent == settings.uploads_dir:
            for f in folder.iterdir():
                if f.is_file():
                    f.unlink(missing_ok=True)
        m.audio_deleted = 1
        s.commit()


def purge_expired() -> int:
    """Delete whole meetings older than the retention window (0 = keep forever)."""
    import shutil
    from datetime import datetime, timedelta, timezone
    try:
        hours = float(db.get_setting("retention_hours") or 0)
    except ValueError:
        hours = 0
    if hours <= 0:
        return 0
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    removed = 0
    with db.get_session() as s:
        for m in s.query(db.Meeting).filter(db.Meeting.status.notin_(PENDING)).all():
            created = m.created_at if m.created_at.tzinfo else m.created_at.replace(tzinfo=timezone.utc)
            if created >= cutoff:
                continue
            folder = Path(m.audio_path).parent
            followup.delete_meeting(s, m)
            s.query(db.Memory).filter(db.Memory.source_meeting_id == m.id).delete()
            s.delete(m)
            s.commit()
            if folder.is_dir() and folder.parent == settings.uploads_dir:
                shutil.rmtree(folder, ignore_errors=True)
            removed += 1
    return removed


def _janitor() -> None:
    while True:
        try:
            n = purge_expired()
            if n:
                log.info("Retention: deleted %d expired meetings", n)
        except Exception as e:  # noqa: BLE001
            log.warning("Retention cleanup failed: %s", e)
        time.sleep(600)


def start() -> None:
    global _started
    if _started:
        return
    _started = True
    # Resume anything interrupted by a restart
    with db.get_session() as s:
        pending = s.query(db.Meeting).filter(db.Meeting.status.in_(PENDING)).order_by(db.Meeting.id).all()
        for m in pending:
            # If a transcript exists and we were only summarising, just redo the minutes
            kind = "full"
            if m.transcript_json and m.status == "summarizing":
                kind = "minutes"
            elif m.transcript_json and m.status == "correcting":
                kind = "cleanup"
            enqueue(m.id, kind)
    threading.Thread(target=_loop, name="meeting-worker", daemon=True).start()
    threading.Thread(target=_janitor, name="retention", daemon=True).start()
    log.info("Worker started (%d pending). Whisper model: %s", len(pending), settings.whisper_model)
