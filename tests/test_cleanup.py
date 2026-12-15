import json

import httpx

from app.config import settings
from app.pipeline import cleanup, llm

RAW = [
    {"start": 0, "end": 2, "text": "سلام", "speaker": "SPEAKER_00"},
    {"start": 2, "end": 4, "text": "من یکی هم از ایچ آر خود رو 45 تماس گرفتم", "speaker": "SPEAKER_00"},
    {"start": 4, "end": 6, "text": "متاسفانه باید بگم هیچی نمیشنستم", "speaker": "SPEAKER_00"},
]


def _mock(monkeypatch, responder):
    seen = []

    def handler(req):
        body = json.loads(req.content)
        seen.append(body)
        content = json.dumps(responder(body), ensure_ascii=False)
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    monkeypatch.setattr(llm, "_client", lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    return seen


def test_corrects_text_and_assigns_speakers(monkeypatch):
    monkeypatch.setattr(settings, "glossary", "خودرو۴۵")
    seen = _mock(monkeypatch, lambda body: {
        "segments": [
            {"i": 0, "text": "سلام", "speaker": "SPEAKER_00"},
            {"i": 1, "text": "من یکی از اچ‌آر خودرو۴۵ تماس گرفتم", "speaker": "SPEAKER_00"},
            {"i": 2, "text": "متاسفانه باید بگم هیچی نمی‌شناسم", "speaker": "SPEAKER_01"},
            {"i": 99, "text": "invented line", "speaker": "SPEAKER_05"},
        ],
        "speakers": {"SPEAKER_00": "HR recruiter", "SPEAKER_01": "candidate"},
    })
    out, speakers = cleanup.correct_transcript(RAW, "fa", "Khodro45", "", 2, True)
    assert out[1]["text"] == "من یکی از اچ‌آر خودرو۴۵ تماس گرفتم"
    assert out[1]["raw"] == RAW[1]["text"]
    assert out[2]["speaker"] == "SPEAKER_01"
    assert len(out) == 3 and RAW[2]["speaker"] == "SPEAKER_00"  # input untouched
    assert speakers["SPEAKER_01"] == "candidate"
    prompt = seen[0]["messages"][1]["content"]
    assert "خودرو۴۵" in prompt and "There are 2 speakers" in seen[0]["messages"][0]["content"]


def test_rejects_rewrites_and_keeps_speakers_when_diarized(monkeypatch):
    _mock(monkeypatch, lambda body: {"segments": [
        {"i": 0, "text": "سلام " * 20, "speaker": "SPEAKER_03"},  # 20x longer: rejected
        {"i": 1, "text": "", "speaker": "SPEAKER_03"},  # empty: rejected
    ]})
    out, _ = cleanup.correct_transcript(RAW, "fa", "", "", 0, False)
    assert [s["text"] for s in out] == [s["text"] for s in RAW]
    assert all(s["speaker"] == "SPEAKER_00" for s in out)


def test_chunks_and_recorrects_from_raw(monkeypatch):
    monkeypatch.setattr(settings, "cleanup_chunk_segments", 10)
    segs = [{"start": i, "end": i + 1, "text": f"line {i}", "speaker": "SPEAKER_00"} for i in range(25)]

    def responder(body):
        user = body["messages"][1]["content"]
        items = [json.loads(l) for l in user.splitlines() if l.startswith('{"i"')]
        return {"segments": [{"i": it["i"], "text": it["text"] + " ok", "speaker": "SPEAKER_01"} for it in items]}

    seen = _mock(monkeypatch, responder)
    out, _ = cleanup.correct_transcript(segs, "fa", "", "", 0, True)
    assert len(seen) == 3
    assert all(s["text"].endswith(" ok") for s in out)
    assert "Previous lines" in seen[1]["messages"][1]["content"]
    # Running again starts from the original ASR text, not the corrected one
    out2, _ = cleanup.correct_transcript(out, "fa", "", "", 0, True)
    assert out2[0]["text"] == "line 0 ok" and out2[0]["raw"] == "line 0"


def test_failed_chunk_keeps_transcript(monkeypatch):
    def handler(req):
        return httpx.Response(500, text="boom")

    monkeypatch.setattr(llm, "_client", lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    out, _ = cleanup.correct_transcript(RAW, "fa", "", "", 0, True)
    assert [s["text"] for s in out] == [s["text"] for s in RAW]
