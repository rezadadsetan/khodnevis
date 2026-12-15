from app.pipeline import cleanup, quality


def test_overlapping_context_preserves_index():
    rows = [dict(start=n, end=n+9, needs_review=True) for n in (0, 9, 18, 27)]
    rows[-1]["reviewed"] = True
    assert [[i for i, _ in group] for group in quality.windows(rows)] == [[0, 1], [2]]


def test_audio_requires_accurate_mode_and_permission(monkeypatch):
    calls = []
    monkeypatch.setattr(quality, "prepare", lambda wav: (wav, "clean"))
    monkeypatch.setattr(quality.transcribe, "load_wav", lambda path: [])
    monkeypatch.setattr(quality.transcribe, "get_model", lambda: object())
    monkeypatch.setattr(quality, "second_model", lambda: object())
    monkeypatch.setattr(quality, "decode_window", lambda *args: [])
    monkeypatch.setattr(quality, "listen", lambda *args: calls.append(args))
    for mode, consent in [("standard", True), ("fast", True), ("accurate", False), ("accurate", True)]:
        row = dict(start=2, end=4, text="متن", needs_review=True)
        quality.review([row], None, "fa", mode, consent, lambda progress: None)
    assert len(calls) == 1
    assert calls[0][1:3] == (1, 5)


def test_name_number_and_technical_terms():
    assert cleanup.sensitive_change("نوسف جان", "یوسف جان")
    assert cleanup.sensitive_change("ثبت و سوال", "صد تا سؤال")
    assert not cleanup.sensitive_change("توی جیرا", "توی Jira")
