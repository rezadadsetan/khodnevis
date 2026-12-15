from types import SimpleNamespace as Obj

from app.pipeline import transcribe


def test_persian_review_uses_word_boundaries():
    words = [Obj(word=w, start=i, end=i+1, probability=prob)
             for i, (w, prob) in enumerate([("سلام", .98), (" دوستان.", .95), (" فردا", .21), (" جلسه", .9)])]
    seg = Obj(text="سلام دوستان. فردا جلسه", start=0, end=4, words=words)
    assert list(transcribe.split_speech(seg)) == [
        (0, 2, "سلام دوستان.", False), (2, 4, "فردا جلسه", True)]
    seg.text += " داریم"
    assert list(transcribe.split_speech(seg)) == [(0, 4, seg.text, False)]


def test_persian_vad_is_scoped(monkeypatch):
    options = []
    def run(_, **params):
        options.append(params)
        return iter([Obj(start=0, end=2, text="نمونه", avg_logprob=-.6)]), Obj(language=params["language"])
    monkeypatch.setattr(transcribe, "get_model", lambda: Obj(transcribe=run))
    monkeypatch.setattr(transcribe, "load_wav", lambda _: None)
    for lang in ("fa", "en"):
        rows, _ = transcribe.transcribe(None, lang, 2)
        assert rows[0]["needs_review"]
    assert options[0]["word_timestamps"] and options[0]["vad_parameters"]["threshold"] < .5
    assert not options[1]["word_timestamps"] and "threshold" not in options[1]["vad_parameters"]
def test_caption_changes_preserve_original():
    import json
    from fastapi.testclient import TestClient
    from app.main import app
    from app import db
    with TestClient(app) as client:
        with db.get_session() as session:
            row = db.Meeting(title="sample", status="done", audio_path="", original_filename="test.wav",
                             transcript_json=json.dumps([dict(start=1, end=3, text="اول", needs_review=True)]))
            session.add(row)
            session.commit()
            url = f"/api/meetings/{row.id}"
        edit = dict(index=0, original="اول", replacement="دوم")
        result = client.patch(url + "/caption", json=edit)
        assert result.status_code == 200 and result.json()["raw"] == "اول"
        assert client.patch(url + "/caption", json=edit).status_code == 409
        edit.update(original="دوم", replacement="سوم")
        assert client.patch(url + "/caption", json=edit).json()["raw"] == "اول"
        assert client.post(url + "/regenerate?scope=full").status_code == 409
        assert not client.get(url).json()["transcript"][0]["needs_review"]
        client.delete(url)


def test_decoder_loop_recovery_preserves_original_and_normal_repetitions():
    original = "دیگر " * 50
    rows = [dict(start=1, end=1.08, text=original),
            dict(start=2, end=6, text="این مورد انجام شد. " * 4),
            dict(start=8, end=11, text="بله بله بله بله"),
            dict(start=12, end=60, text="جلسه شروع شد. " * 4)]
    transcribe.flag_decoder_loops(rows)
    assert rows[0]["text"] == "[نامفهوم]" and rows[0]["raw"] == original
    assert rows[1]["needs_review"] and rows[1]["text"].count("انجام") == 1
    assert "raw" not in rows[2] and "raw" not in rows[3]
    assert transcribe.flag_decoder_loops(rows)[0]["raw"] == original


def test_retry_checks_original_and_bounds(monkeypatch):
    segs = [dict(start=1, end=4, speaker="a", text="سلام " * 22)]
    monkeypatch.setattr(transcribe, "load_wav", lambda _: range(80000))
    def retry(data, **options):
        assert len(data) == 48000
        assert options["no_repeat_ngram_size"] == 4
        return [Obj(text="سلام دوستان", avg_logprob=-.2, no_speech_prob=.01)], None
    rows = transcribe.retry_loops(transcribe.flag_decoder_loops(segs), None, Obj(transcribe=retry))
    assert rows[0]["retried"] and rows[0]["needs_review"] and rows[0]["raw"].count("سلام") == 22


def test_uncertain_speech_cannot_become_a_deadline():
    from app.pipeline.offline import extract
    draft = extract([dict(text="قرار شد تا شنبه فایل ارسال شود.", start=0, needs_review=True),
                     dict(text="جلسه شروع شد. جلسه شروع شد.", start=3)], str)
    assert draft["action_items"] == [] and draft["decisions"] == []
    assert draft["key_points"] == ["جلسه شروع شد."]


def test_nearby_tenfold_numbers_are_not_autocorrected():
    rows = [dict(start=0, end=4, text="۳۸٬۰۰۰ دلار"),
            dict(start=10, end=15, text="3800 دلار"),
            dict(start=120, end=125, text="۳۸۰۰۰ دلار")]
    transcribe.flag_number_conflicts(rows)
    assert rows[0]["number_conflict"] and rows[1]["needs_review"]
    assert rows[0]["text"] == "۳۸٬۰۰۰ دلار"
    assert "needs_review" not in rows[2]


def test_speaker_switch_mid_caption():
    from app.pipeline.diarize import assign_speakers
    words = [(0., .5, "سلام"), (.5, 1., " دوستان."), (1.2, 1.9, " ممنون")]
    seg = dict(start=0., end=1.9, text="سلام دوستان. ممنون", _words=words, speaker="SPEAKER_00")
    out = assign_speakers([seg], [(0.,1.1,"z"), (1.1,2.1,"b")])
    assert [r["text"] for r in out] == ["سلام دوستان.", "ممنون"]
    assert out[1]["speaker"] == "SPEAKER_01" and out[1]["start"] == 1.2
    assert all("_words" not in row for row in out)


def test_quiet_boundary_does_not_skip_samples():
    import numpy as np
    samples = np.ones(240 * 16000, dtype=np.float32)
    samples[178 * 16000:179 * 16000] = 0
    cuts = transcribe.quiet_boundaries(samples)
    assert len(cuts) == 3 and 178 < cuts[1] / 16000 < 179
    assert cuts[0] == 0 and cuts[-1] == len(samples)


def test_second_window_timestamps_are_absolute(monkeypatch):
    from app.config import settings
    import numpy as np
    monkeypatch.setattr(settings, "diarization_enabled", True)
    def run(*a, **k):
        word = Obj(start=1, end=2, word="سلام", probability=.8)
        return [Obj(start=1, end=2, text="سلام", words=[word])], Obj(language="fa")
    monkeypatch.setattr(transcribe, "get_model", lambda: Obj(transcribe=run))
    monkeypatch.setattr(transcribe, "load_wav", lambda _: np.zeros(210*16000, dtype=np.float32))
    rows, _ = transcribe.transcribe(None, "fa", 210)
    assert len(rows) == 2 and rows[1]["start"] > 170
    assert rows[1]["_words"][0][0] == rows[1]["start"]


def test_speech_gap_detector_ignores_short_silences():
    from app.pipeline.diarize import missing_speech
    rows = [dict(start=1, end=3), dict(start=9, end=12)]
    turns = [(0.,1.1,"a"), (3.4,6.1,"a"), (5.8,8.0,"b"), (12.5,13.3,"b")]
    gaps = list(missing_speech(rows, turns, 14))
    assert len(gaps) == 1
    assert 3 <= gaps[0][0] <= 3.4 and 8 <= gaps[0][1] <= 9


def test_speaker_edits_validate_speaker():
    from fastapi.testclient import TestClient
    from app.main import app
    import json
    from app import db
    with TestClient(app) as client:
        with db.get_session() as s:
            row = db.Meeting(title="sample", status="done", audio_path="", original_filename="test.wav",
                             transcript_json=json.dumps([dict(start=i, end=i+1, text="x", speaker=k)
                                                         for i,k in enumerate(("a","b"))]))
            s.add(row)
            s.commit()
            url = f"/api/meetings/{row.id}"
        edit = dict(index=0, original="x", replacement="x", original_speaker="a", speaker="c")
        assert client.patch(url + "/caption", json=edit).status_code == 422
        edit["speaker"] = "b"
        assert client.patch(url + "/caption", json=edit).json()["original_speaker"] == "a"
        assert client.patch(url + "/caption", json=edit).status_code == 409
        client.delete(url)
