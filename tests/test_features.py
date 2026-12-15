"""Recording kinds, memory, vocabulary, search, Q&A, share links, Word export and retention."""
import io
import json
import zipfile
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app import db, docs, worker
from app.config import settings
from app.pipeline import ask as qa
from app.pipeline import llm, minutes
from tests.conftest import ADMIN_ID

TRANSCRIPT = [
    {"start": 0.0, "end": 6.0, "speaker": "SPEAKER_00", "text": "سلام، امروز دربارهٔ بودجهٔ اسکاي‌روم صحبت می‌کنیم"},
    {"start": 6.0, "end": 14.0, "speaker": "SPEAKER_01", "text": "تصمیم گرفتیم انتشار را یک هفته عقب بیندازیم"},
    {"start": 14.0, "end": 20.0, "speaker": "SPEAKER_00", "text": "علی تا پنج‌شنبه گزارش خطا را آماده می‌کند"},
]


def fake_minutes(system, user, retries=1, model=None):
    calls.append({"system": system, "user": user})
    return {"title": "", "summary": "بودجه بررسی شد", "key_points": ["انتشار عقب افتاد"],
            "decisions": [{"text": "انتشار یک هفته عقب افتاد", "time": "00:06"}],
            "action_items": [{"task": "گزارش خطا", "owner": "علی", "due": "پنج‌شنبه", "time": "00:14"}],
            "open_questions": [], "topics": [], "agenda_coverage": [], "tips": [], "follow_ups": [],
            "sections": [{"title": "مقدمه", "start": "00:00", "points": ["بودجه"]}],
            "definitions": [{"term": "OKR", "definition": "هدف و نتیجهٔ کلیدی", "time": "00:03"}],
            "qa": [{"question": "کی؟", "answer": None, "time": "00:10"}],
            "evaluation": [{"criterion": "حل مسئله", "score": 4, "evidence": "مثال خوب", "time": "00:12"}],
            "memory": ["علی مسئول گزارش خطاهای تیم است", "  "]}


calls: list[dict] = []


@pytest.fixture
def client(monkeypatch):
    calls.clear()
    monkeypatch.setattr(minutes, "chat_json", fake_minutes)
    monkeypatch.setattr(settings, "llm_model", "test-model")
    with TestClient(__import__("app.main", fromlist=["app"]).app) as c:
        yield c


def make_meeting(kind="meeting", title="جلسهٔ بودجه", series="", created=None) -> int:
    with db.get_session() as s:
        m = db.Meeting(title=title, kind=kind, series=series, owner_id=ADMIN_ID, audio_path=str(settings.uploads_dir / "x" / "original.wav"),
                       transcript_json=json.dumps(TRANSCRIPT, ensure_ascii=False), status="summarizing", duration=20.0,
                       criteria="حل مسئله" if kind == "interview" else "", context_doc="اسلاید: بودجهٔ ۱۴۰۵")
        if created:
            m.created_at = created
        s.add(m)
        s.commit()
        return m.id


def test_minutes_use_kind_vocabulary_memory_and_attachment(client):
    client.put("/api/settings", json={"glossary": "اسکای‌روم\nOKR", "memory_enabled": True})
    client.post("/api/memory", json={"text": "سارا مدیر محصول است"})
    mid = make_meeting(kind="interview")
    worker._run_minutes(mid)
    user = calls[-1]["user"]
    assert "JOB INTERVIEW" in user and "حل مسئله" in user
    assert "اسکای‌روم" in user and "سارا مدیر محصول است" in user and "بودجهٔ ۱۴۰۵" in user
    m = client.get(f"/api/meetings/{mid}").json()
    assert m["status"] == "done" and m["kind"] == "interview"
    assert m["minutes"]["evaluation"][0]["score"] == 4 and m["minutes"]["definitions"][0]["term"] == "OKR"
    assert "memory" not in m["minutes"]
    mem = [r["text"] for r in client.get("/api/memory").json()]
    assert "علی مسئول گزارش خطاهای تیم است" in mem and "" not in mem
    # a second run does not store the same fact twice
    worker._run_minutes(mid)
    assert [r["text"] for r in client.get("/api/memory").json()].count("علی مسئول گزارش خطاهای تیم است") == 1
    # memory switched off: nothing injected, nothing learned
    client.put("/api/settings", json={"memory_enabled": False})
    worker._run_minutes(mid)
    assert "Known context" not in calls[-1]["user"]
    client.put("/api/settings", json={"memory_enabled": True})


def test_search_normalises_persian_and_ranks_minutes_first(client):
    mid = make_meeting(title="بودجه")
    worker._run_minutes(mid)
    hits = client.get("/api/search", params={"q": "اسکای روم"}).json()  # ی/ي and ZWNJ differences
    assert any(h["meeting_id"] == mid and h["where"] == "متن" and h["time"] == 0.0 for h in hits)
    hits = client.get("/api/search", params={"q": "انتشار"}).json()
    assert hits[0]["where"] in ("تصمیم", "نکات", "خلاصه")
    assert client.get("/api/search", params={"q": "x"}).json() == []


def test_ask_cites_only_known_meetings(client, monkeypatch):
    mid = make_meeting(series="هفتگی")
    worker._run_minutes(mid)
    seen = {}

    def fake_ask(system, user, retries=1, model=None):
        seen["user"] = user
        return {"answer": "علی", "citations": [{"meeting_id": f"M{mid}", "time": "00:14", "quote": "علی تا پنج‌شنبه"},
                                              {"meeting_id": 999999, "time": "00:01", "quote": "invented"}]}
    monkeypatch.setattr(llm, "chat_json", fake_ask)
    r = client.post(f"/api/meetings/{mid}/ask", json={"question": "چه کسی گزارش را آماده می‌کند؟"}).json()
    assert r["answer"] == "علی" and len(r["citations"]) == 1
    assert r["citations"][0]["time"] == 14.0 and r["citations"][0]["title"] == "جلسهٔ بودجه"
    assert f"[M{mid} 00:14]" in seen["user"]
    r = client.post("/api/ask", json={"question": "تصمیم چه بود؟", "series": "هفتگی",
                                      "history": [{"q": "قبلی", "a": "جواب قبلی"}]}).json()
    assert "جواب قبلی" in seen["user"]
    assert client.post("/api/ask", json={"question": "x", "series": "ناموجود"}).status_code == 404


def test_ask_without_model_falls_back_to_search(client, monkeypatch):
    mid = make_meeting()
    monkeypatch.setattr(settings, "llm_model", "")
    r = client.post(f"/api/meetings/{mid}/ask", json={"question": "گزارش خطا"}).json()
    assert r["offline"] and r["citations"] and r["citations"][0]["meeting_id"] == mid


def test_share_link_is_public_read_only_and_revocable(client, monkeypatch):
    mid = make_meeting()
    worker._run_minutes(mid)
    token = client.post(f"/api/meetings/{mid}/share").json()["token"]
    anon = TestClient(__import__("app.main", fromlist=["app"]).app, login=False)
    assert anon.get(f"/api/meetings/{mid}").status_code == 401
    pub = anon.get(f"/api/public/share/{token}")
    assert pub.status_code == 200 and pub.json()["minutes"]["summary"] == "بودجه بررسی شد"
    assert "audio_path" not in pub.text and "context_doc" not in pub.text
    assert client.get(f"/api/meetings/{mid}").json()["share_views"] == 1
    client.delete(f"/api/meetings/{mid}/share")
    assert client.get(f"/api/public/share/{token}").status_code == 404
    assert client.get("/api/public/share/short").status_code == 404


def test_word_export_is_valid_docx(client):
    mid = make_meeting()
    worker._run_minutes(mid)
    r = client.get(f"/api/meetings/{mid}/export.docx")
    assert r.status_code == 200
    z = zipfile.ZipFile(io.BytesIO(r.content))
    xml = z.read("word/document.xml").decode()
    assert "انتشار یک هفته عقب افتاد" in xml and "<w:bidi/>" in xml and "گزارش خطا" in xml
    assert "SPEAKER_01" in xml  # transcript with speakers included by default


def test_attachment_text_formats():
    assert docs.attachment_text("a.txt", "سلام".encode("utf-8")) == "سلام"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", "<w:document><w:p><w:r><w:t>بند &amp; یک</w:t></w:r></w:p></w:document>")
    assert docs.attachment_text("cv.docx", buf.getvalue()) == "بند & یک"
    with pytest.raises(ValueError):
        docs.attachment_text("a.pdf", b"%PDF")


def test_upload_rejects_unsupported_language_kind_and_attachment(client):
    wav = ("a.wav", b"RIFF0000WAVE", "audio/wav")
    assert client.post("/api/meetings", files={"file": wav}, data={"language": "de"}).status_code == 422
    assert client.post("/api/meetings", files={"file": wav}, data={"kind": "podcast"}).status_code == 422
    r = client.post("/api/meetings", files={"file": wav, "attachment": ("x.pdf", b"%PDF", "application/pdf")})
    assert r.status_code == 422


def test_delete_audio_and_retention(client, tmp_path):
    mid = make_meeting()
    folder = settings.uploads_dir / str(mid)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "original.wav").write_bytes(b"x")
    with db.get_session() as s:
        s.get(db.Meeting, mid).audio_path = str(folder / "original.wav")
        s.commit()
    db.set_setting("delete_audio_after_processing", "1")
    worker._run_minutes(mid)
    db.set_setting("delete_audio_after_processing", "0")
    assert not (folder / "original.wav").exists()
    m = client.get(f"/api/meetings/{mid}").json()
    assert m["audio_deleted"] and m["minutes"]["summary"]

    old = make_meeting(created=datetime.now(timezone.utc) - timedelta(hours=30))
    with db.get_session() as s:
        s.get(db.Meeting, old).status = "done"
        s.commit()
    assert worker.purge_expired() == 0  # retention off by default
    client.put("/api/settings", json={"retention_hours": 24})
    try:
        assert worker.purge_expired() >= 1
        assert client.get(f"/api/meetings/{old}").status_code == 404
        assert client.get(f"/api/meetings/{mid}").status_code == 200
    finally:
        client.put("/api/settings", json={"retention_hours": 0})
    assert client.put("/api/settings", json={"retention_hours": -1}).status_code == 422


def test_speaker_stats_include_speaking_rate():
    from app.pipeline import analytics
    rows = analytics.speaker_stats(TRANSCRIPT, {})
    assert rows[0]["words"] > 0 and rows[0]["words_per_minute"] > 0


def test_search_helper_requires_every_word():
    class M:  # minimal stand-in
        id, title, minutes = 1, "t", None
        transcript = TRANSCRIPT
    assert qa.search([M()], "علی پنج‌شنبه")
    assert not qa.search([M()], "علی سارا")
