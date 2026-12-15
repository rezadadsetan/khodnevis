"""Post meeting minutes to Mattermost through an incoming webhook.

Setup (once, by anyone allowed to create integrations):
Mattermost → Integrations → Incoming Webhooks → Add → pick a default channel, and
(optionally) allow it to post to other channels. Put the URL in MATTERMOST_WEBHOOK_URL.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

import httpx

from . import db
from .config import settings
from .pipeline.minutes import _fmt_time

log = logging.getLogger(__name__)

MAX_LEN = 15000  # Mattermost's post limit is 16383 characters

STATUS_ICON = {"done": "✅", "in_progress": "⏳", "not_discussed": "⚠️", "dropped": "✖️"}
STATUS_TEXT = {"done": "done", "in_progress": "in progress", "not_discussed": "not discussed", "dropped": "dropped"}


class MattermostError(RuntimeError):
    pass


def enabled() -> bool:
    return bool(settings.mattermost_webhook_url)


def _cell(text: str | None) -> str:
    return (text or "—").replace("|", "/").replace("\n", " ")


def build_message(m: db.Meeting) -> str:
    mins = m.minutes or {}
    a = m.analytics or {}
    names = m.speaker_names
    link = f"{settings.app_base_url}/#/meeting/{m.id}"

    head = [f"#### :memo: {m.title}"]
    meta = [f"{m.created_at:%Y-%m-%d}"]
    if m.series:
        meta.append(f"series: **{m.series}**")
    if m.duration:
        meta.append(f"duration {_fmt_time(m.duration)}")
    if a.get("score") is not None:
        meta.append(f"meeting score **{a['score']}/100**")
    head.append(" · ".join(meta) + f" · [open in Meeting Assistant]({link})")
    out = head + [""]

    if mins.get("summary"):
        out += [mins["summary"], ""]
    if mins.get("decisions"):
        out += ["**Decisions**"] + [f"- {d['text']}" for d in mins["decisions"]] + [""]
    if mins.get("action_items"):
        out += ["**Action items**", "", "| Task | Owner | Due |", "|---|---|---|"]
        out += [f"| {_cell(x['task'])} | {_cell(x.get('owner'))} | {_cell(x.get('due'))} |" for x in mins["action_items"]]
        out.append("")
    if m.followups:
        out += ["**Follow-up from previous meetings**"]
        for f in m.followups:
            owner = f" ({f['owner']})" if f.get("owner") else ""
            note = f" — {f['note']}" if f.get("note") else ""
            out.append(f"- {STATUS_ICON.get(f['status'], '')} {f['task']}{owner}: {STATUS_TEXT.get(f['status'], f['status'])}{note}")
        out.append("")
    if mins.get("open_questions"):
        out += ["**Open questions**"] + [f"- {q}" for q in mins["open_questions"]] + [""]
    tips = (a.get("tips") or [])[:3]
    if tips:
        out += ["**For the next meeting**"] + [f"- {t}" for t in tips] + [""]
    if settings.mattermost_include_transcript and m.transcript:
        from .pipeline.minutes import transcript_to_text

        out += ["**Transcript**", "", transcript_to_text(m.transcript, names)]

    text = "\n".join(out).strip()
    if len(text) > MAX_LEN:
        text = text[: MAX_LEN - 80].rstrip() + f"\n\n… (truncated, [see the full minutes]({link}))"
    return text


def _client() -> httpx.Client:
    return httpx.Client(timeout=30, verify=settings.mattermost_verify_ssl)


def post(m: db.Meeting, channel: str | None = None) -> None:
    if not enabled():
        raise MattermostError("Mattermost is not configured (MATTERMOST_WEBHOOK_URL is empty)")
    payload = {"text": build_message(m), "username": settings.mattermost_username}
    channel = (channel or settings.mattermost_channel or "").strip().lstrip("~")
    if channel:
        payload["channel"] = channel
    try:
        with _client() as client:
            resp = client.post(settings.mattermost_webhook_url, json=payload)
    except httpx.HTTPError as e:
        raise MattermostError(f"Cannot reach Mattermost: {e}") from e
    if resp.status_code >= 400:
        raise MattermostError(f"Mattermost rejected the post ({resp.status_code}): {resp.text[:300]}")


def channel_for(s, m: db.Meeting) -> str:
    if m.series:
        ser = s.get(db.Series, m.series)
        if ser and ser.mattermost_channel:
            return ser.mattermost_channel
    return settings.mattermost_channel


def post_meeting(meeting_id: int) -> None:
    """Post and record the result on the meeting. Raises MattermostError on failure."""
    with db.get_session() as s:
        m = s.get(db.Meeting, meeting_id)
        if m is None:
            raise MattermostError("Meeting not found")
        try:
            post(m, channel_for(s, m))
        except MattermostError as e:
            m.post_error = str(e)
            s.commit()
            raise
        m.posted_at, m.post_error = datetime.now(timezone.utc), None
        s.commit()
