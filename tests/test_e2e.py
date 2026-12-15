"""Full API flow with a stubbed Whisper and a mocked OpenAI-compatible LLM server."""
import json
import subprocess
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from app.pipeline import llm, transcribe

FAKE_SEGMENTS = [
    {"start": 0.0, "end": 5.0, "text": "سلام، جلسه را شروع کنیم.", "speaker": "SPEAKER_00"},
    {"start": 5.0, "end": 9.0, "text": "تصمیم گرفتیم نسخه جدید را هفته بعد منتشر کنیم.", "speaker": "SPEAKER_00"},
]

FAKE_MINUTES = {
    "title": "جلسه انتشار",
    "summary": "تیم درباره انتشار نسخه جدید صحبت کرد.",
    "key_points": ["انتشار هفته بعد"],
    "decisions": [{"text": "انتشار نسخه جدید هفته بعد", "time": "00:05"}],
    "action_items": [{"task": "آماده‌سازی یادداشت انتشار", "owner": None, "due": "شنبه", "time": "00:07"}],
    "open_questions": [],
    "topics": [{"title": "انتشار", "start": "00:00", "end": "00:09", "on_agenda": True}],
    "agenda_coverage": [{"item": "انتشار", "covered": True, "notes": ""}],
    "tips": ["مسئول هر کار را مشخص کنید."],
}

calls = []


def fake_llm_handler(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content)
    calls.append(body)
    assert request.url.path == "/v1/chat/completions"
    assert body["model"] == "test-model"
    if "response_format" in body:  # simulate a server that doesn't support JSON mode
        return httpx.Response(400, json={"error": "response_format not supported"})
    content = "```json\n" + json.dumps(FAKE_MINUTES, ensure_ascii=False) + "\n```"
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(transcribe, "transcribe",
                        lambda wav, lang, dur, on_progress=None: ([dict(s) for s in FAKE_SEGMENTS], "fa"))
    monkeypatch.setattr(llm, "_client", lambda: httpx.Client(transport=httpx.MockTransport(fake_llm_handler),
                                                            headers={"Authorization": "Bearer k"}))
    from app.main import app
    with TestClient(app) as c:
        yield c


def _wait(client, mid, timeout=30):
    for _ in range(timeout * 10):
        m = client.get(f"/api/meetings/{mid}").json()
        if m["status"] in ("done", "failed"):
            return m
        time.sleep(0.1)
    raise AssertionError("timeout")


def test_full_flow(client, tmp_path):
    audio = tmp_path / "call.m4a"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=9",
                    str(audio)], check=True)
    with audio.open("rb") as f:
        r = client.post("/api/meetings", files={"file": ("call.m4a", f, "audio/mp4")},
                        data={"title": "Release sync", "agenda": "انتشار", "attendees": "3", "hourly_cost": "500000"})
    assert r.status_code == 200, r.text
    m = _wait(client, r.json()["id"])
    assert m["status"] == "done", m["error"]
    assert 8.5 < m["duration"] < 9.5
    assert m["minutes"]["decisions"][0]["text"].startswith("انتشار")
    a = m["analytics"]
    assert a["action_items"] == 1 and a["action_items_with_owner"] == 0
    assert a["cost"] == round(3 * (m["duration"] / 3600) * 500000)
    assert 0 < a["score"] <= 100
    # JSON mode rejected -> retried without it
    assert "response_format" in calls[-2] and "response_format" not in calls[-1]

    # Fix the missing owner -> score goes up
    mins = m["minutes"]
    mins["action_items"][0]["owner"] = "Sara"
    m2 = client.patch(f"/api/meetings/{m['id']}", json={"minutes": mins, "speaker_names": {"SPEAKER_00": "Ali"}}).json()
    assert m2["analytics"]["score"] > a["score"]
    assert m2["speaker_names"] == {"SPEAKER_00": "Ali"}

    md = client.get(f"/api/meetings/{m['id']}/export.md").text
    assert "## Decisions" in md and "Sara" in md and "Ali:" in md

    # Regenerate minutes only: prompt must use the new speaker name
    assert client.post(f"/api/meetings/{m['id']}/regenerate?scope=minutes").json()["ok"]
    _wait(client, m["id"])
    assert "Ali:" in calls[-1]["messages"][1]["content"]

    assert client.get(f"/api/meetings/{m['id']}/audio").status_code == 200
    assert client.get("/").status_code == 200

    # Re-correct transcript: runs correction + minutes again and finishes
    assert client.post(f"/api/meetings/{m['id']}/regenerate?scope=cleanup").json()["ok"]
    assert _wait(client, m["id"])["status"] == "done"
    assert any("speech-recognition" in c["messages"][0]["content"] for c in calls)
    assert client.post(f"/api/meetings/{m['id']}/regenerate?scope=bogus").status_code == 400

    assert client.delete(f"/api/meetings/{m['id']}").json()["ok"]
    assert client.get(f"/api/meetings/{m['id']}").status_code == 404


def test_rejects_unknown_file_type(client):
    r = client.post("/api/meetings", files={"file": ("x.exe", b"MZ", "application/octet-stream")})
    assert r.status_code == 400


def test_auto_engine_falls_back_to_whisper(client, tmp_path, monkeypatch):
    from app.config import settings
    from app.pipeline import audio_llm

    monkeypatch.setattr(settings, "transcribe_engine", "auto")

    def boom(*a, **k):
        raise llm.LLMError("upstream_credentials_exhausted", status=502)

    monkeypatch.setattr(audio_llm, "transcribe", boom)
    audio_file = tmp_path / "c.m4a"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=duration=9", str(audio_file)], check=True)
    with audio_file.open("rb") as f:
        r = client.post("/api/meetings", files={"file": ("c.m4a", f, "audio/mp4")}, data={"title": "auto"})
    m = _wait(client, r.json()["id"])
    assert m["status"] == "done", m["error"]
    assert m["transcript"][0]["text"].startswith("سلام")  # came from (stubbed) Whisper
