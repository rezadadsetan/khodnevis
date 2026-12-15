from app.pipeline import analytics, diarize, llm, minutes


def test_parse_json_variants():
    assert llm.parse_json('{"a": 1}') == {"a": 1}
    assert llm.parse_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert llm.parse_json('<think>hmm</think>Sure! {"a": "ب"} done') == {"a": "ب"}


def test_normalise_handles_strings_and_missing_keys():
    out = minutes._normalise({"decisions": ["X"], "action_items": ["do Y"]})
    assert out["decisions"] == [{"text": "X", "time": None}]
    assert out["action_items"][0]["owner"] is None
    assert out["topics"] == [] and out["summary"] == ""


def test_chunks_split_on_lines():
    text = "\n".join(f"line {i} " + "x" * 50 for i in range(100))
    parts = minutes._chunks(text, 1000)
    assert len(parts) > 1 and all(len(p) <= 1100 for p in parts)
    assert "\n".join(parts) == text


def test_transcript_merges_same_speaker():
    segs = [
        {"start": 0, "end": 2, "text": "سلام", "speaker": "SPEAKER_00"},
        {"start": 2, "end": 4, "text": "خوبید؟", "speaker": "SPEAKER_00"},
        {"start": 65, "end": 66, "text": "Hi", "speaker": "SPEAKER_01"},
    ]
    txt = minutes.transcript_to_text(segs, {"SPEAKER_01": "Sara"})
    assert txt == "[00:00] SPEAKER_00: سلام خوبید؟\n[01:05] Sara: Hi"


def test_assign_speakers_by_overlap():
    segs = [{"start": 0, "end": 4, "text": "a", "speaker": "SPEAKER_00"},
            {"start": 5, "end": 9, "text": "b", "speaker": "SPEAKER_00"}]
    turns = [(0, 4.5, "B"), (4.5, 10, "A")]
    out = diarize.assign_speakers(segs, turns)
    assert [s["speaker"] for s in out] == ["SPEAKER_00", "SPEAKER_01"]


def test_balance_index():
    assert analytics.balance_index([0.5, 0.5]) == 1.0
    assert analytics.balance_index([1.0]) == 0.0
    assert 0 < analytics.balance_index([0.9, 0.1]) < 0.6


def test_score_rewards_accountability():
    segs = [{"start": 0, "end": 600, "text": "x", "speaker": "SPEAKER_00"},
            {"start": 600, "end": 1200, "text": "y", "speaker": "SPEAKER_01"}]
    base = {"decisions": [{"text": "d"}], "open_questions": [], "topics": [], "agenda_coverage": []}
    good = analytics.compute(segs, {}, {**base, "action_items": [{"task": "t", "owner": "Ali", "due": "Sat"}]},
                             1200, 4, 1000, False, True)
    bad = analytics.compute(segs, {}, {**base, "action_items": [{"task": "t", "owner": None, "due": None}]},
                            1200, 4, 1000, False, True)
    assert good["score"] > bad["score"]
    assert good["cost"] == round(4 * (1200 / 3600) * 1000)
    assert any("no owner" in t for t in bad["tips"])
    assert good["balance_index"] == 1.0


def test_off_agenda_share():
    segs = [{"start": 0, "end": 600, "text": "x", "speaker": "SPEAKER_00"}]
    mins = {"decisions": [], "action_items": [], "open_questions": [],
            "topics": [{"title": "a", "start": "00:00", "end": "07:30", "on_agenda": True},
                       {"title": "b", "start": "07:30", "end": "10:00", "on_agenda": False}],
            "agenda_coverage": [{"item": "a", "covered": True}, {"item": "c", "covered": False}]}
    a = analytics.compute(segs, {}, mins, 600, 0, 0, True, False)
    assert a["off_agenda_share"] == 0.25
    assert a["agenda_coverage_share"] == 0.5
    assert a["cost"] is None and a["balance_index"] is None


def test_chat_drops_rejected_temperature(monkeypatch):
    import json as _json

    import httpx

    seen = []

    def handler(req):
        body = _json.loads(req.content)
        seen.append(body)
        if "temperature" in body:
            return httpx.Response(400, json={"error": {"message": "Unsupported value: 'temperature' does not support 0.2"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok": true}'}}]})

    monkeypatch.setattr(llm, "_client", lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    assert llm.chat_json("s", "u") == {"ok": True}
    assert "temperature" in seen[0] and "temperature" not in seen[-1]
    assert "response_format" in seen[-1]  # JSON mode kept


def test_load_wav(tmp_path):
    import subprocess

    from app.pipeline import audio, transcribe

    src = tmp_path / "a.mp3"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=2", str(src)], check=True)
    wav = audio.to_wav16k(src, tmp_path / "a.wav")
    arr = transcribe.load_wav(wav)
    assert arr.dtype.name == "float32" and 31000 < len(arr) < 33000
    assert 0 < abs(arr).max() <= 1.0


def test_gpu_failure_falls_back_to_cpu(monkeypatch, tmp_path):
    import subprocess
    from types import SimpleNamespace

    from app.pipeline import audio, transcribe

    src = tmp_path / "a.mp3"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=duration=1", str(src)], check=True)
    wav = audio.to_wav16k(src, tmp_path / "a.wav")

    class FakeModel:
        def __init__(self, device):
            self.device = device

        def transcribe(self, *a, **k):
            def gen():
                if self.device == "cuda":
                    raise RuntimeError("Library cublas64_12.dll is not found or cannot be loaded")
                yield SimpleNamespace(start=0.0, end=1.0, text=" سلام ")
            return gen(), SimpleNamespace(language="fa")

    devices = []

    def fake_get_model():
        dev = "cpu" if transcribe._gpu_broken else "cuda"
        devices.append(dev)
        transcribe._model_device = dev
        return FakeModel(dev)

    monkeypatch.setattr(transcribe, "get_model", fake_get_model)
    monkeypatch.setattr(transcribe, "_gpu_broken", False)
    segs, lang = transcribe.transcribe(wav, "fa", 1.0)
    assert devices == ["cuda", "cpu"]
    assert segs[0]["text"] == "سلام" and lang == "fa"
    assert transcribe._resolve_device()[0] == "cpu"
