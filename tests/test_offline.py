from app.pipeline.offline import extract


def test_persian_offline():
    rows = [{"text": "قرار شد گزارش تا سه‌شنبه آماده بشه. بودجه چقدر باشه؟", "start": 8},
            {"text": "باید فایل رو بفرستیم.", "start": 11}]
    draft = extract(rows, str)
    assert draft["action_items"][0]["due"] == "سه‌شنبه"
    assert draft["action_items"][0]["owner"] is None
    assert draft["action_items"][1]["due"] is None
    assert draft["decisions"][0]["time"] == "8"
    assert draft["open_questions"] == ["بودجه چقدر باشه؟"]


def test_no_tasks_from_questions():
    assert not extract([{"text": "تا شنبه باید انجامش بدیم؟", "start": 0}], str)["action_items"]
