"""Search the archive and answer questions about one meeting or several, with citations."""
from __future__ import annotations

import re

from ..config import settings
from .minutes import _fmt_time

_DIACRITICS = re.compile("[ً-ٰٟ]")
_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
_STOP = set("و در به از که این آن را با برای تا یا هم می است بود شد کرد چه چی کی کجا چرا چطور آیا چیست چیه کیه کدام چند چقدر گفت گفتیم".split())
_STOP |= set("the a an of to in on and or is are was what who when why how".split())


def normalize(text: str) -> str:
    text = (text or "").translate(_DIGITS)
    text = text.replace("ي", "ی").replace("ك", "ک").replace("ة", "ه").replace("ۀ", "ه").replace("أ", "ا").replace("إ", "ا")
    text = text.replace("‌", " ").replace("‏", "").replace("ـ", "")
    text = _DIACRITICS.sub("", text)
    return re.sub(r"\s+", " ", text).strip().lower()


def terms(query: str) -> list[str]:
    words = re.sub(r"[^\w\s]", " ", normalize(query)).split()
    return [w for w in words if len(w) > 1 and w not in _STOP]


def _minutes_lines(m) -> list[tuple[str, float | None, str]]:
    """(kind, seconds, text) entries from the minutes, so search and ask can cite them."""
    from .analytics import parse_time
    x = m.minutes or {}
    rows = []
    if x.get("summary"):
        rows.append(("خلاصه", None, x["summary"]))
    for d in x.get("decisions") or []:
        rows.append(("تصمیم", parse_time(d.get("time")), d.get("text", "")))
    for a in x.get("action_items") or []:
        extra = " — ".join(v for v in (a.get("owner"), a.get("due")) if v)
        rows.append(("اقدام", parse_time(a.get("time")), a.get("task", "") + (f" ({extra})" if extra else "")))
    for q in x.get("open_questions") or []:
        rows.append(("مورد باز", None, q))
    return rows


def search(meetings, query: str, limit: int = 60) -> list[dict]:
    """Every word of the query must appear (after Persian normalisation). Hits in the minutes come first."""
    words = terms(query) or [normalize(query)]
    words = [w for w in words if w]
    if not words:
        return []
    hits = []
    for m in meetings:
        title_hit = all(w in normalize(m.title) for w in words)
        for kind, t, text in _minutes_lines(m):
            if all(w in normalize(text) for w in words):
                hits.append({"meeting_id": m.id, "title": m.title, "where": kind, "time": t, "text": text, "rank": 0})
        for seg in m.transcript:
            if all(w in normalize(seg.get("text", "")) for w in words):
                hits.append({"meeting_id": m.id, "title": m.title, "where": "متن", "time": seg.get("start"),
                             "text": seg.get("text", ""), "rank": 1})
        if title_hit and not any(h["meeting_id"] == m.id for h in hits):
            hits.append({"meeting_id": m.id, "title": m.title, "where": "عنوان", "time": None, "text": m.title, "rank": 0})
    hits.sort(key=lambda h: (h["rank"], -h["meeting_id"], h["time"] or 0))
    return hits[:limit]


def search_any(meetings, query: str, limit: int = 8) -> list[dict]:
    """Lines sharing the most query words (prefix match, so «پن» finds «پنه»). For answers without a model."""
    words = terms(query)
    if not words:
        return []
    scored = []
    for m in meetings:
        rows = [("متن", seg.get("start"), seg.get("text", "")) for seg in m.transcript] + list(_minutes_lines(m))
        for where, t, text in rows:
            toks = normalize(text).split()
            score = sum(1 for w in words if any(tok.startswith(w) for tok in toks))
            if score:
                scored.append((score, {"meeting_id": m.id, "title": m.title, "where": where, "time": t, "text": text}))
    scored.sort(key=lambda x: -x[0])
    return [h for _, h in scored[:limit]]


def _evidence(meetings, question: str, budget: int) -> str:
    """Transcript lines tagged [M<id> mm:ss]. If everything does not fit, keep the lines that share
    the most words with the question plus their neighbours, and always keep each meeting's minutes."""
    words = set(terms(question))
    blocks = []
    for m in meetings:
        head = f"### M{m.id} — {m.title} ({m.created_at:%Y-%m-%d})"
        mins = "\n".join(f"[M{m.id} {_fmt_time(t) if t is not None else '--'}] ({k}) {txt}" for k, t, txt in _minutes_lines(m))
        names = m.speaker_names
        lines = [(f"[M{m.id} {_fmt_time(seg['start'])}] {names.get(seg.get('speaker'), seg.get('speaker') or '')}: {seg['text']}",
                  len(words & set(normalize(seg["text"]).split()))) for seg in m.transcript]
        blocks.append((head, mins, lines))
    full = "\n\n".join("\n".join([h, mn, *(ln for ln, _ in ls)]) for h, mn, ls in blocks)
    if len(full) <= budget:
        return full
    out, used = [], 0
    per = max(budget // max(len(blocks), 1), 2000)
    for head, mins, lines in blocks:
        keep = set()
        for i, (_, score) in enumerate(lines):
            if score:
                keep.update({i - 1, i, i + 1})
        ranked = sorted((i for i in keep if 0 <= i < len(lines)), key=lambda i: -lines[i][1])
        chosen, size = [], len(head) + len(mins)
        for i in ranked:
            if size + len(lines[i][0]) > per:
                break
            chosen.append(i)
            size += len(lines[i][0]) + 1
        part = "\n".join([head, mins, *(lines[i][0] for i in sorted(chosen))])
        out.append(part)
        used += len(part)
        if used > budget:
            break
    return "\n\n".join(out)


ASK_SYSTEM = """You answer questions about recorded meetings, classes, interviews and calls.
Use ONLY the evidence given. Every evidence line starts with a tag like [M12 03:41] (meeting id and time).
Reply with ONLY a JSON object: {"answer": "...", "citations": [{"meeting_id": 12, "time": "03:41", "quote": "short quote"}]}
Rules:
- Answer in the language of the question, briefly and directly. Mention dates or meeting titles when several meetings are involved.
- Cite 1-5 evidence lines that support the answer, using their exact tags.
- If the evidence does not contain the answer, say so plainly and return no citations. Never guess names, dates or numbers."""


def ask(meetings, question: str, history: list[dict] | None = None) -> dict:
    from .analytics import parse_time
    from .llm import chat_json
    question = question.strip()
    if not settings.llm_model:
        hits = search_any(meetings, question, 8)
        return {
            "answer": "مدل هوش مصنوعی وصل نیست، پس پاسخ نوشته نمی‌شود. بخش‌هایی که با کلمه‌های پرسش جور بودند:" if hits
            else "مدل هوش مصنوعی وصل نیست و بخشی با کلمه‌های این پرسش پیدا نشد.",
            "citations": [{"meeting_id": h["meeting_id"], "time": h["time"], "quote": h["text"][:240]} for h in hits],
            "offline": True,
        }
    evidence = _evidence(meetings, question, settings.llm_max_chars_per_chunk)
    prior = ""
    if history:
        prior = "Earlier in this conversation:\n" + "\n".join(f"Q: {h.get('q','')}\nA: {h.get('a','')}" for h in history[-4:]) + "\n\n"
    raw = chat_json(ASK_SYSTEM, f"{prior}Evidence:\n{evidence}\n\nQuestion: {question}")
    valid = {m.id for m in meetings}
    cites = []
    for c in raw.get("citations") or []:
        if not isinstance(c, dict):
            continue
        try:
            mid = int(str(c.get("meeting_id", "")).lstrip("Mm"))
        except ValueError:
            continue
        if mid in valid:
            cites.append({"meeting_id": mid, "time": parse_time(c.get("time")), "quote": str(c.get("quote") or "")[:240]})
    return {"answer": str(raw.get("answer") or ""), "citations": cites[:5]}
