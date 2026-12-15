"""Word (.docx) export written by hand (no extra dependency), and text extraction from attachments."""
from __future__ import annotations

import io
import re
import zipfile
from xml.sax.saxutils import escape

from . import db
from .pipeline.minutes import _fmt_time

KIND_LABEL = {"meeting": "جلسه", "class": "کلاس", "interview": "مصاحبه", "call": "تماس", "note": "یادداشت صوتی"}

_CT = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
</Types>"""
_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>"""


def _p(text: str, size: int = 22, bold: bool = False, rtl: bool = True) -> str:
    rpr = f'<w:rPr><w:rFonts w:ascii="Vazirmatn" w:hAnsi="Vazirmatn" w:cs="Vazirmatn"/>{"<w:b/><w:bCs/>" if bold else ""}<w:sz w:val="{size}"/><w:szCs w:val="{size}"/>{"<w:rtl/>" if rtl else ""}</w:rPr>'
    ppr = f'<w:pPr>{"<w:bidi/>" if rtl else ""}<w:spacing w:after="120"/></w:pPr>'
    return f'<w:p>{ppr}<w:r>{rpr}<w:t xml:space="preserve">{escape(text)}</w:t></w:r></w:p>'


def meeting_paragraphs(m: db.Meeting, include_transcript: bool = True) -> list[tuple[str, str]]:
    """(style, text) pairs shared by Word export and the public page."""
    x = m.minutes or {}
    out: list[tuple[str, str]] = [("title", m.title),
                                  ("meta", f"{KIND_LABEL.get(m.kind or 'meeting', 'جلسه')} · {m.created_at:%Y-%m-%d}"
                                   + (f" · {_fmt_time(m.duration)}" if m.duration else ""))]

    def section(name, items):
        items = [i for i in items if i]
        if items:
            out.append(("h", name))
            out.extend(("li", i) for i in items)

    def t(v):
        return f" [{v}]" if v else ""

    if x.get("summary"):
        out += [("h", "خلاصه"), ("p", x["summary"])]
    section("نکات کلیدی", x.get("key_points") or [])
    for s in x.get("sections") or []:
        section(s.get("title") or "بخش", s.get("points") or [])
    section("تعریف‌ها", [f"{d.get('term')}: {d.get('definition')}{t(d.get('time'))}" for d in x.get("definitions") or []])
    section("فرمول‌ها و قاعده‌ها", [f"{d.get('formula')} — {d.get('note') or ''}{t(d.get('time'))}" for d in x.get("formulas") or []])
    section("نکته‌های مورد تأکید", [f"{d.get('text')}{t(d.get('time'))}" for d in x.get("emphasis") or []])
    section("تصمیم‌ها", [f"{d.get('text')}{t(d.get('time'))}" for d in x.get("decisions") or []])
    section("اقدام‌ها", [f"{a.get('task')} — مسئول: {a.get('owner') or 'نامشخص'} — موعد: {a.get('due') or 'نامشخص'}"
                         for a in x.get("action_items") or []])
    section("تکلیف‌ها", [f"{h.get('task')}" + (f" — موعد: {h['due']}" if h.get("due") else "") for h in x.get("homework") or []])
    section("پرسش و پاسخ", [f"پرسش: {q.get('question')} — پاسخ: {q.get('answer') or 'بی‌پاسخ'}{t(q.get('time'))}" for q in x.get("qa") or []])
    section("ارزیابی", [f"{e.get('criterion')}: {e.get('score') if e.get('score') is not None else '—'}/5 — {e.get('evidence') or ''}"
                        for e in x.get("evaluation") or []])
    section("موارد باز", x.get("open_questions") or [])
    if include_transcript and m.transcript:
        out.append(("h", "متن کامل"))
        names = m.speaker_names
        multi = len({s.get("speaker") for s in m.transcript}) > 1
        for seg in m.transcript:
            who = f"{names.get(seg.get('speaker'), seg.get('speaker'))}: " if multi else ""
            out.append(("p", f"[{_fmt_time(seg['start'])}] {who}{seg['text']}"))
    return out


def to_docx(m: db.Meeting, include_transcript: bool = True) -> bytes:
    body = []
    for style, text in meeting_paragraphs(m, include_transcript):
        if style == "title":
            body.append(_p(text, 36, True))
        elif style == "meta":
            body.append(_p(text, 20))
        elif style == "h":
            body.append(_p(text, 28, True))
        elif style == "li":
            body.append(_p("• " + text))
        else:
            body.append(_p(text))
    doc = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
           '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
           + "".join(body) +
           '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1134" w:right="1134" w:bottom="1134" w:left="1134"/><w:bidi/></w:sectPr>'
           '</w:body></w:document>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", _CT)
        z.writestr("_rels/.rels", _RELS)
        z.writestr("word/document.xml", doc)
    return buf.getvalue()


ATTACH_EXT = {".txt", ".md", ".docx", ".csv"}


def attachment_text(name: str, data: bytes) -> str:
    """Plain text of an attached document. Raises ValueError for unsupported types."""
    ext = ("." + name.rsplit(".", 1)[-1].lower()) if "." in name else ""
    if ext not in ATTACH_EXT:
        raise ValueError("پیوست باید TXT، MD، CSV یا DOCX باشد.")
    if ext == ".docx":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                xml = z.read("word/document.xml").decode("utf-8", "replace")
        except (zipfile.BadZipFile, KeyError) as e:
            raise ValueError("فایل Word خوانده نشد.") from e
        xml = re.sub(r"</w:p>", "\n", xml)
        text = re.sub(r"<[^>]+>", "", xml)
        import html
        return html.unescape(text).strip()[:40000]
    for enc in ("utf-8-sig", "utf-16", "cp1256"):
        try:
            return data.decode(enc).strip()[:40000]
        except UnicodeDecodeError:
            continue
    raise ValueError("متن پیوست خوانده نشد.")
