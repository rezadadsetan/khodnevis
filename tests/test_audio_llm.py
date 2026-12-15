import json
import subprocess

from app.config import settings
from app.pipeline import audio, audio_llm, llm


def test_choose_cuts_prefers_long_pause_near_target():
    # speech with a 2s pause around 170s and a 0.3s pause at 180s
    spans = [(0, 169), (171, 179.85), (180.15, 400)]
    cuts = audio_llm.choose_cuts(spans, 400, 180)
    assert cuts[0] == 170.0
    assert all(b - a > 90 for a, b in zip([0] + cuts, cuts + [400]))


def test_choose_cuts_short_audio_has_no_cuts():
    assert audio_llm.choose_cuts([(0, 100)], 190, 180) == []


def test_choose_cuts_without_pauses_cuts_at_target():
    assert audio_llm.choose_cuts([(0, 500)], 500, 180) == [180, 360]


def test_to_segments_offsets_orders_and_spreads():
    lines = [
        {"t": "00:00", "speaker": "SPEAKER_01", "text": "سلام"},
        {"t": "00:05", "speaker": "SPEAKER_00", "text": "سلام، خوبید؟"},
        {"t": "00:03", "speaker": "SPEAKER_01", "text": "بله"},  # goes backwards -> clamped
        {"t": None, "speaker": "who?", "text": "ممنون"},  # no time, bad label
        {"text": ""},
    ]
    segs = audio_llm._to_segments(lines, 100.0, 120.0)
    assert [s["start"] for s in segs][0] == 100.0
    assert all(a["start"] <= b["start"] for a, b in zip(segs, segs[1:]))
    assert all(s["end"] >= s["start"] for s in segs) and segs[-1]["end"] == 120.0
    assert segs[-1]["speaker"] == "SPEAKER_00" and len(segs) == 4
    # the three lines stuck at 105s were spread across 105..120
    assert len({s["start"] for s in segs}) == 4


def test_transcribe_chunks_and_keeps_speakers(monkeypatch, tmp_path):
    src = tmp_path / "call.m4a"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=duration=400", str(src)], check=True)
    wav = audio.to_wav16k(src, tmp_path / "a.wav")
    monkeypatch.setattr(audio_llm, "speech_spans", lambda w: [(0, 169), (171, 400)])
    monkeypatch.setattr(settings, "audio_model", "google/gemini-3.8-flash")
    monkeypatch.setattr(settings, "glossary", "خودرو۴۵")
    calls = []

    def fake_chat(messages, json_mode=None, model=None):
        calls.append((messages, model))
        n = len(calls)
        return json.dumps({
            "lines": [{"t": "00:00", "speaker": "SPEAKER_00", "text": f"بخش {n}"},
                      {"t": "00:10", "speaker": "SPEAKER_01", "text": "بله"}],
            "speakers": {"SPEAKER_00": "HR خودرو۴۵", "SPEAKER_01": "Hossein"},
        }, ensure_ascii=False)

    monkeypatch.setattr(llm, "chat", fake_chat)
    progress = []
    segs = audio_llm.transcribe(wav, 400.0, "fa", "Khodro45", "", 2, on_progress=progress.append)
    assert len(calls) == 2 and calls[0][1] == "google/gemini-3.8-flash"
    content = calls[0][0][0]["content"]
    assert content[1]["type"] == "input_audio" and len(content[1]["input_audio"]["data"]) > 1000
    assert "خودرو۴۵" in content[0]["text"]
    second_prompt = calls[1][0][0]["content"][0]["text"]
    assert "SPEAKER_00 = HR خودرو۴۵" in second_prompt and "starts at 02:50" in second_prompt
    assert [s["start"] for s in segs] == [0.0, 10.0, 170.0, 180.0]
    assert progress[-1] == 1.0
