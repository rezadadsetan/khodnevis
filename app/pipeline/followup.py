"""Action-item tracking across meetings of the same series.

Flow for each meeting in a series:
1. Before writing the minutes, collect the series' open action items from earlier meetings.
2. The minutes LLM is asked, for each of them, whether this meeting shows it done,
   in progress, dropped, or not discussed.
3. The answers update the items' status; this meeting's own new action items are stored.

Everything is reversible: re-generating a meeting's minutes first undoes what that
meeting changed, so results never double-count.
"""
from __future__ import annotations

import json
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import db

STATUSES = ("done", "in_progress", "not_discussed", "dropped")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[‌‏‎]", " ", text or "")).strip().lower()


def previous_open_items(s: Session, m: db.Meeting) -> list[db.ActionItem]:
    """Open items from earlier meetings of the same series (oldest first)."""
    if not m.series:
        return []
    earlier = select(db.Meeting.id).where(
        db.Meeting.series == m.series, db.Meeting.id != m.id, db.Meeting.created_at < m.created_at
    )
    return (
        s.query(db.ActionItem)
        .filter(db.ActionItem.meeting_id.in_(earlier), db.ActionItem.status == "open")
        .order_by(db.ActionItem.id)
        .all()
    )


def prompt_items(items: list[db.ActionItem], titles: dict[int, str]) -> list[dict]:
    return [
        {"id": it.id, "task": it.task, "owner": it.owner, "due": it.due, "from_meeting": titles.get(it.meeting_id, "")}
        for it in items
    ]


def revert(s: Session, m: db.Meeting) -> None:
    """Undo the effects this meeting previously had on earlier items."""
    for f in m.followups:
        it = s.get(db.ActionItem, f.get("item_id"))
        if it is None:
            continue
        if it.closed_meeting_id == m.id:
            it.status, it.closed_meeting_id = "open", None
        if f.get("status") == "not_discussed" and it.times_carried > 0:
            it.times_carried -= 1
        if f.get("note") and it.status_note == f.get("note"):
            it.status_note = ""
    m.followups_json = None


def apply(s: Session, m: db.Meeting, items: list[db.ActionItem], answers: list[dict],
          titles: dict[int, str]) -> list[dict]:
    """Update earlier items from the LLM's follow-up answers; return the record stored on the meeting."""
    by_id = {a["id"]: a for a in answers if isinstance(a, dict) and "id" in a}
    record = []
    for it in items:
        a = by_id.get(it.id, {})
        status = a.get("status") if a.get("status") in STATUSES else "not_discussed"
        note = str(a.get("note") or "").strip()
        if status in ("done", "dropped"):
            it.status, it.closed_meeting_id = status, m.id
        elif status == "not_discussed":
            it.times_carried += 1
        if note:
            it.status_note = note
        record.append({
            "item_id": it.id, "task": it.task, "owner": it.owner, "due": it.due,
            "from_meeting_id": it.meeting_id, "from_title": titles.get(it.meeting_id, ""),
            "status": status, "note": note, "times_carried": it.times_carried,
        })
    m.followups_json = json.dumps(record, ensure_ascii=False)
    return record


def sync_meeting_items(s: Session, m: db.Meeting) -> None:
    """Store this meeting's action items (from its minutes), keeping status of items that still exist."""
    minutes = m.minutes or {}
    existing = {_norm(it.task): it for it in s.query(db.ActionItem).filter(db.ActionItem.meeting_id == m.id)}
    seen = set()
    for a in minutes.get("action_items", []):
        key = _norm(a.get("task", ""))
        if not key or key in seen:
            continue
        seen.add(key)
        it = existing.get(key)
        if it is None:
            it = db.ActionItem(meeting_id=m.id, task=a["task"])
            s.add(it)
        it.owner, it.due, it.time, it.series = a.get("owner"), a.get("due"), a.get("time"), m.series
    for key, it in existing.items():
        if key not in seen:
            s.delete(it)


def delete_meeting(s: Session, m: db.Meeting) -> None:
    """Remove a meeting's items and reopen anything it had closed."""
    revert(s, m)
    s.query(db.ActionItem).filter(db.ActionItem.meeting_id == m.id).delete()



def backfill(s: Session) -> int:
    """Create action-item rows for meetings processed before action items were tracked."""
    have = {mid for (mid,) in s.query(db.ActionItem.meeting_id).distinct()}
    n = 0
    for m in s.query(db.Meeting).filter(db.Meeting.minutes_json.isnot(None)):
        if m.id not in have and (m.minutes or {}).get("action_items"):
            sync_meeting_items(s, m)
            n += 1
    return n
