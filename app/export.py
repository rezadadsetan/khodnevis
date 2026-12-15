"""Export meeting minutes as Markdown (paste into Mattermost / Teams / email, or convert to PDF)."""
from __future__ import annotations

from . import db
from .pipeline.minutes import _fmt_time, transcript_to_text


def to_markdown(m: db.Meeting, include_transcript: bool = True) -> str:
    mins = m.minutes or {}
    a = m.analytics or {}
    out = [f"# {m.title}", ""]
    out.append(f"- Date: {m.created_at:%Y-%m-%d}")
    if m.series:
        out.append(f"- Series: {m.series}")
    if m.duration:
        out.append(f"- Duration: {_fmt_time(m.duration)}")
    if a.get("score") is not None:
        out.append(f"- Meeting score: {a['score']}/100")
    out.append("")

    if mins.get("summary"):
        out += ["## Summary", "", mins["summary"], ""]
    if mins.get("key_points"):
        out += ["## Key points", ""] + [f"- {p}" for p in mins["key_points"]] + [""]
    if mins.get("decisions"):
        out += ["## Decisions", ""] + [f"- {d['text']}" for d in mins["decisions"]] + [""]
    if mins.get("action_items"):
        out += ["## Action items", "", "| Task | Owner | Due |", "|---|---|---|"]
        for x in mins["action_items"]:
            out.append(f"| {x['task']} | {x.get('owner') or '—'} | {x.get('due') or '—'} |")
        out.append("")
    if m.followups:
        labels = {"done": "done", "in_progress": "in progress", "not_discussed": "not discussed", "dropped": "dropped"}
        out += ["## Follow-up from previous meetings", ""]
        for f in m.followups:
            owner = f" ({f['owner']})" if f.get("owner") else ""
            note = f" — {f['note']}" if f.get("note") else ""
            out.append(f"- [{'x' if f['status'] in ('done', 'dropped') else ' '}] {f['task']}{owner}: "
                       f"{labels.get(f['status'], f['status'])}{note}")
        out.append("")
    if mins.get("open_questions"):
        out += ["## Open questions", ""] + [f"- {q}" for q in mins["open_questions"]] + [""]
    if mins.get("agenda_coverage"):
        out += ["## Agenda coverage", ""]
        out += [f"- [{'x' if c['covered'] else ' '}] {c['item']}" for c in mins["agenda_coverage"]] + [""]
    tips = (a.get("tips") or []) + (mins.get("tips") or [])
    if tips:
        out += ["## Suggestions for next meeting", ""] + [f"- {t}" for t in tips] + [""]
    if include_transcript and m.transcript:
        out += ["## Transcript", "", transcript_to_text(m.transcript, m.speaker_names), ""]
    return "\n".join(out)
