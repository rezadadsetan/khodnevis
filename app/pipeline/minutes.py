"""Turn a transcript into structured meeting minutes using the LLM.

Long meetings are processed map-reduce style: each chunk is extracted separately,
then a final call merges the partial results.
"""
from __future__ import annotations

import json
from typing import Callable

from ..config import settings
from .llm import chat_json

LANG_NAMES = {"fa": "Persian (Farsi)", "en": "English"}

SCHEMA = """{
  "title": "short title for the meeting",
  "summary": "a concise paragraph (4-8 sentences) summarising the meeting",
  "key_points": ["important point", "..."],
  "decisions": [{"text": "what was decided", "time": "mm:ss where it was decided"}],
  "action_items": [{"task": "what must be done", "owner": "person responsible or null", "due": "deadline as said in the meeting or null", "time": "mm:ss"}],
  "open_questions": ["unresolved question or issue", "..."],
  "topics": [{"title": "topic discussed", "start": "mm:ss", "end": "mm:ss", "on_agenda": true}],
  "agenda_coverage": [{"item": "agenda item exactly as given", "covered": true, "notes": "one sentence"}],
  "tips": ["one concrete suggestion to make the next meeting more effective", "..."],
  "follow_ups": [{"id": 12, "status": "done | in_progress | not_discussed | dropped", "note": "one short sentence of evidence, or empty"}]
}"""

EXTRA_SCHEMA = """
Extra keys (always include them; use [] when they do not apply to this recording type):
  "sections": [{"title": "section heading", "start": "mm:ss", "points": ["note", "..."]}],
  "definitions": [{"term": "term", "definition": "as explained", "time": "mm:ss"}],
  "formulas": [{"formula": "formula or rule as stated", "note": "what it means", "time": "mm:ss"}],
  "emphasis": [{"text": "point the speaker stressed", "time": "mm:ss"}],
  "qa": [{"question": "question asked", "answer": "answer given, or null", "time": "mm:ss"}],
  "homework": [{"task": "assignment or exercise", "due": "deadline as said or null", "time": "mm:ss"}],
  "evaluation": [{"criterion": "criterion", "score": 1-5 or null, "evidence": "what the candidate said", "time": "mm:ss"}],
  "memory": ["durable fact worth remembering for future recordings: a person's role, a project name, a team term"]
"""

KIND_GUIDE = {
    "meeting": "This is a work MEETING. Focus on summary, topics, firm decisions, action items with owner and due date, open questions and follow-ups. Leave class/interview keys empty.",
    "class": "This is a CLASS or LECTURE. Write a study note: fill sections (notes per topic), definitions, formulas, emphasis (points the teacher stressed), qa (students' questions and answers) and homework. decisions/action_items may be empty.",
    "interview": "This is a JOB INTERVIEW. Fill qa with every question the interviewer asked and the candidate's answer, key_points with the candidate's main claims, and evaluation with one entry per criterion (use the criteria given; if none are given, pick 4-6 sensible competencies). Score 1-5 only from evidence in the transcript, otherwise null. Never judge protected characteristics.",
    "call": "This is a PHONE CALL. Write a tidy summary and put everything that needs follow-up after the call in action_items. Leave class/interview keys empty.",
    "note": "This is a free-form VOICE NOTE by one person. Turn it into a well-organised note: use sections for structure and action_items for any follow-ups or to-dos it mentions.",
}

RULES = """Rules:
- Use ONLY information present in the transcript. Never invent names, numbers, dates or decisions.
- A "decision" is something the group agreed or concluded. An "action item" is a task someone must do.
- If an owner or deadline is not stated, use null — do not guess.
- Speakers appear as labels such as SPEAKER_00 or real names; refer to people as they appear.
- The transcript comes from automatic speech recognition and may contain errors; interpret sensibly.
- "topics[].on_agenda" and "agenda_coverage" only matter if an agenda is given; otherwise set on_agenda to true and agenda_coverage to [].
- "tips": 2-4 specific, actionable suggestions based on how THIS meeting went (focus, ownership, time use, participation).
- "memory": at most 5 short durable facts (who has which role, project and product names, team jargon). Skip anything already listed under "Known context". Never store opinions or sensitive personal data.
- "follow_ups": only if "Open action items from previous meetings" are listed. Give one entry per listed id: "done" if this meeting says it was completed, "in_progress" if reported as ongoing, "dropped" if the group decided not to do it, otherwise "not_discussed". Do not repeat these items in "action_items" unless the meeting gave them a new owner or deadline. If none are listed, use [].
- Reply with ONLY a JSON object, no markdown, matching this schema:
"""


def _fmt_time(seconds: float) -> str:
    s = int(seconds)
    h, rem = divmod(s, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def transcript_to_text(segments: list[dict], names: dict[str, str]) -> str:
    lines = []
    prev = None
    for seg in segments:
        spk = names.get(seg["speaker"], seg["speaker"])
        if spk == prev:
            lines[-1] += " " + seg["text"]
        else:
            lines.append(f"[{_fmt_time(seg['start'])}] {spk}: {seg['text']}")
            prev = spk
    return "\n".join(lines)


def _chunks(text: str, max_chars: int) -> list[str]:
    if len(text) <= max_chars:
        return [text]
    chunks, cur, size = [], [], 0
    for line in text.split("\n"):
        if size + len(line) > max_chars and cur:
            chunks.append("\n".join(cur))
            cur, size = [], 0
        cur.append(line)
        size += len(line) + 1
    if cur:
        chunks.append("\n".join(cur))
    return chunks


def _system(output_language: str) -> str:
    lang = LANG_NAMES.get(output_language, output_language)
    return (
        "You are an expert meeting secretary and facilitation coach. "
        f"Write all text values in {lang}. Keep JSON keys in English.\n" + RULES + SCHEMA + EXTRA_SCHEMA
    )


def _context(title: str, agenda: str, previous_items: list[dict] | None = None, kind: str = "meeting",
             context_doc: str = "", criteria: str = "", glossary: str = "", memory: list[str] | None = None) -> str:
    parts = [KIND_GUIDE.get(kind, KIND_GUIDE["meeting"]), f"Title: {title or '(none)'}"]
    if glossary.strip():
        parts.append("Vocabulary (spell these names and terms exactly like this):\n" + glossary.strip())
    if memory:
        parts.append("Known context from earlier recordings:\n" + "\n".join(f"- {x}" for x in memory))
    if criteria.strip():
        parts.append("Interview criteria:\n" + criteria.strip())
    if context_doc.strip():
        parts.append("Attached document (use as background, do not summarise it as if it were said):\n"
                     + context_doc.strip()[:12000])
    parts.append("Agenda:\n" + agenda.strip() if agenda.strip() else "Agenda: (none given)")
    if previous_items:
        parts.append(
            "Open action items from previous meetings of this series (check each one):\n"
            + "\n".join(
                f"- id {it['id']}: {it['task']} (owner: {it.get('owner') or 'unassigned'}"
                f"{', due: ' + it['due'] if it.get('due') else ''})"
                for it in previous_items
            )
        )
    return "\n".join(parts)


def generate_minutes(
    segments: list[dict],
    speaker_names: dict[str, str],
    title: str,
    agenda: str,
    output_language: str,
    on_progress: Callable[[float], None] | None = None,
    previous_items: list[dict] | None = None,
    kind: str = "meeting",
    context_doc: str = "",
    criteria: str = "",
    glossary: str = "",
    memory: list[str] | None = None,
) -> dict:
    text = transcript_to_text(segments, speaker_names)
    if not text.strip():
        raise RuntimeError("Transcript is empty — no speech was detected in the recording.")
    if not settings.llm_model:
        from .offline import extract
        return _normalise(extract(segments, _fmt_time))
    chunks = _chunks(text, settings.llm_max_chars_per_chunk)
    system = _system(output_language)
    ctx = _context(title, agenda, previous_items, kind, context_doc, criteria, glossary, memory)
    valid_ids = {it["id"] for it in previous_items or []}

    if len(chunks) == 1:
        result = chat_json(system, f"{ctx}\n\nTranscript:\n{text}")
        if on_progress:
            on_progress(1.0)
        return _normalise(result, valid_ids)

    partials = []
    for i, chunk in enumerate(chunks, 1):
        user = (
            f"{ctx}\n\nThis is PART {i} of {len(chunks)} of a long meeting transcript. "
            f"Extract everything for this part only.\n\nTranscript part {i}:\n{chunk}"
        )
        partials.append(chat_json(system, user))
        if on_progress:
            on_progress(i / (len(chunks) + 1))

    merge_user = (
        f"{ctx}\n\nBelow are JSON extractions from {len(chunks)} consecutive parts of ONE meeting. "
        "Merge them into a single final result for the whole meeting: write one coherent summary, "
        "remove duplicates, keep every distinct decision and action item, merge topics that continue "
        "across parts, and give overall tips. For follow_ups keep one entry per id, using the most "
        "conclusive status found in any part (done/dropped > in_progress > not_discussed).\n\n"
        + json.dumps(partials, ensure_ascii=False)
    )
    result = chat_json(system, merge_user)
    if on_progress:
        on_progress(1.0)
    return _normalise(result, valid_ids)


def _normalise(d: dict, valid_ids: set | None = None) -> dict:
    """Make sure every expected key exists with the right type so the UI never breaks."""
    out = {
        "title": str(d.get("title") or ""),
        "summary": str(d.get("summary") or ""),
        "key_points": [str(x) for x in d.get("key_points") or []],
        "decisions": [],
        "action_items": [],
        "open_questions": [str(x) for x in d.get("open_questions") or []],
        "topics": [],
        "agenda_coverage": [],
        "tips": [str(x) for x in d.get("tips") or []],
        "follow_ups": [],
    }
    def _items(key, fields):
        rows = []
        for x in d.get(key) or []:
            if isinstance(x, str):
                x = {fields[0]: x}
            if isinstance(x, dict):
                rows.append({f: x.get(f) for f in fields})
        return rows
    out["sections"] = [{"title": str(x.get("title") or ""), "start": x.get("start"),
                        "points": [str(p) for p in (x.get("points") or [])]}
                       for x in d.get("sections") or [] if isinstance(x, dict)]
    out["definitions"] = _items("definitions", ["term", "definition", "time"])
    out["formulas"] = _items("formulas", ["formula", "note", "time"])
    out["emphasis"] = _items("emphasis", ["text", "time"])
    out["qa"] = _items("qa", ["question", "answer", "time"])
    out["homework"] = _items("homework", ["task", "due", "time"])
    out["evaluation"] = _items("evaluation", ["criterion", "score", "evidence", "time"])
    out["memory"] = [str(x) for x in d.get("memory") or [] if str(x).strip()][:5]
    for x in d.get("follow_ups") or []:
        if not isinstance(x, dict):
            continue
        try:
            fid = int(x.get("id"))
        except (TypeError, ValueError):
            continue
        if valid_ids is not None and fid not in valid_ids:
            continue
        status = x.get("status") if x.get("status") in ("done", "in_progress", "not_discussed", "dropped") else "not_discussed"
        out["follow_ups"].append({"id": fid, "status": status, "note": str(x.get("note") or "")})
    for x in d.get("decisions") or []:
        if isinstance(x, str):
            x = {"text": x}
        out["decisions"].append({"text": str(x.get("text", "")), "time": x.get("time")})
    for x in d.get("action_items") or []:
        if isinstance(x, str):
            x = {"task": x}
        out["action_items"].append(
            {
                "task": str(x.get("task", "")),
                "owner": x.get("owner") or None,
                "due": x.get("due") or None,
                "time": x.get("time"),
            }
        )
    for x in d.get("topics") or []:
        if isinstance(x, str):
            x = {"title": x}
        out["topics"].append(
            {
                "title": str(x.get("title", "")),
                "start": x.get("start"),
                "end": x.get("end"),
                "on_agenda": bool(x.get("on_agenda", True)),
            }
        )
    for x in d.get("agenda_coverage") or []:
        if isinstance(x, str):
            x = {"item": x, "covered": False}
        out["agenda_coverage"].append(
            {"item": str(x.get("item", "")), "covered": bool(x.get("covered")), "notes": x.get("notes") or ""}
        )
    return out
