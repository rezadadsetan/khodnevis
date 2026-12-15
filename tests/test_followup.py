"""Action items across a meeting series, plus Mattermost posting."""
import json
import subprocess
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from app import mattermost
from app.config import settings
from app.pipeline import llm, transcribe

SERIES = "Weekly test sync"


def minutes_for(user: str) -> dict:
    base = {"title": "", "summary": "خلاصه", "key_points": [], "decisions": [{"text": "تصمیم", "time": "00:01"}],
            "open_questions": [], "topics": [], "agenda_coverage": [], "tips": [], "follow_ups": []}
    if "Sync two" in user:
        ids = [int(x) for x in __import__("re").findall(r"- id (\d+):", user)]
        assert len(ids) == 2, user
        base["follow_ups"] = [{"id": ids[0], "status": "done", "note": "Ali finished it"},
                              {"id": ids[1], "status": "not_discussed", "note": ""},
                              {"id": 999999, "status": "done", "note": "invented id is ignored"}]
        base["action_items"] = [{"task": "Prepare budget", "owner": "Sara", "due": "Sunday", "time": "00:02"}]
    else:
        base["action_items"] = [{"task": "Finish payment module", "owner": "Ali", "due": "Thursday", "time": "00:01"},
                                {"task": "Schedule interviews", "owner": None, "due": None, "time": "00:02"}]
    return base


def llm_handler(req: httpx.Request) -> httpx.Response:
    body = json.loads(req.content)
    system, user = body["messages"][0]["content"], body["messages"][1]["content"]
    out = {"segments": []} if "speech-recognition" in system else minutes_for(user)
    return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(out, ensure_ascii=False)}}]})


posts: list[dict] = []
mm_status = {"code": 200}


def mm_handler(req: httpx.Request) -> httpx.Response:
    posts.append(json.loads(req.content))
    return httpx.Response(mm_status["code"], text="ok" if mm_status["code"] < 400 else "boom")


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(transcribe, "transcribe", lambda wav, lang, dur, on_progress=None: (
        [{"start": 0.0, "end": 3.0, "text": "سلام", "speaker": "SPEAKER_00"}], "fa"))
    monkeypatch.setattr(llm, "_client", lambda: httpx.Client(transport=httpx.MockTransport(llm_handler)))
    monkeypatch.setattr(mattermost, "_client", lambda: httpx.Client(transport=httpx.MockTransport(mm_handler)))
    monkeypatch.setattr(settings, "mattermost_webhook_url", "https://mm.example/hooks/abc")
    monkeypatch.setattr(settings, "mattermost_auto_post", True)
    posts.clear()
    mm_status["code"] = 200
    from app.main import app
    with TestClient(app) as c:
        yield c


def _upload(client, tmp_path, title, **data):
    f = tmp_path / f"{title}.m4a"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=duration=3", str(f)], check=True)
    with f.open("rb") as fh:
        r = client.post("/api/meetings", files={"file": (f.name, fh, "audio/mp4")}, data={"title": title, **data})
    assert r.status_code == 200, r.text
    return _wait(client, r.json()["id"])


def _wait(client, mid):
    for _ in range(300):
        m = client.get(f"/api/meetings/{mid}").json()
        if m["status"] in ("done", "failed"):
            assert m["status"] == "done", m["error"]
            # The worker commits "done" before the mock auto-post result.
            if m["posted_at"] or m["post_error"]:
                return m
        time.sleep(0.05)
    raise AssertionError("timeout")


def _items(client, **params):
    return client.get("/api/action-items", params={"series": SERIES, **params}).json()


def test_series_follow_up_and_mattermost(client, tmp_path):
    # Meeting 1: creates two action items, auto-posts to the series channel
    m1 = _upload(client, tmp_path, "Sync one", series=SERIES, mattermost_channel="~product-sync")
    assert m1["series"] == SERIES and m1["posted_at"]
    items = _items(client)
    assert {i["task"] for i in items} == {"Finish payment module", "Schedule interviews"}
    assert len(posts) == 1 and posts[0]["channel"] == "product-sync"
    assert "Sync one" in posts[0]["text"] and "Finish payment module" in posts[0]["text"]
    assert any(x["name"] == SERIES and x["mattermost_channel"] == "product-sync" for x in client.get("/api/series").json())

    # Meeting 2 in the same series: follows up on meeting 1's items
    m2 = _upload(client, tmp_path, "Sync two", series=SERIES)
    fu = {f["task"]: f for f in m2["followups"]}
    assert fu["Finish payment module"]["status"] == "done" and fu["Finish payment module"]["note"] == "Ali finished it"
    assert fu["Schedule interviews"]["status"] == "not_discussed"
    assert len(m2["followups"]) == 2
    assert m2["analytics"]["follow_through"] == 0.5
    assert any(c["key"] == "follow_through" for c in m2["analytics"]["score_components"])
    assert any("not discussed" in t for t in m2["analytics"]["tips"])
    assert "follow_ups" not in m2["minutes"]

    all_items = {i["task"]: i for i in _items(client, status="all")}
    assert all_items["Finish payment module"]["status"] == "done"
    assert all_items["Finish payment module"]["closed_meeting_id"] == m2["id"]
    assert all_items["Schedule interviews"]["status"] == "open" and all_items["Schedule interviews"]["times_carried"] == 1
    assert all_items["Prepare budget"]["status"] == "open"
    assert "Follow-up from previous meetings" in posts[-1]["text"] and posts[-1]["channel"] == "product-sync"

    # Regenerating meeting 2 is idempotent (no double counting); no second auto-post
    n_posts = len(posts)
    client.post(f"/api/meetings/{m2['id']}/regenerate?scope=minutes")
    m2b = _wait(client, m2["id"])
    assert len(m2b["followups"]) == 2
    again = {i["task"]: i for i in _items(client, status="all")}
    assert again["Schedule interviews"]["times_carried"] == 1
    assert again["Finish payment module"]["status"] == "done"
    assert len(posts) == n_posts

    # Manual post works and records the time
    assert client.post(f"/api/meetings/{m2['id']}/post-mattermost").json()["ok"]
    assert len(posts) == n_posts + 1

    # Markdown export includes follow-ups
    md = client.get(f"/api/meetings/{m2['id']}/export.md").text
    assert "Follow-up from previous meetings" in md and "Series: " + SERIES in md

    # Manual status change on the Action items page
    sched = again["Schedule interviews"]
    r = client.patch(f"/api/action-items/{sched['id']}", json={"status": "done"}).json()
    assert r["status"] == "done" and r["status_note"] == "updated manually"
    assert client.patch(f"/api/action-items/{sched['id']}", json={"status": "bogus"}).status_code == 400
    owners = {i["owner"] for i in client.get("/api/action-items", params={"owner": "Sara"}).json()}
    assert owners == {"Sara"}

    # Deleting meeting 2 reopens what it closed and removes its own items
    client.delete(f"/api/meetings/{m2['id']}")
    left = {i["task"]: i for i in _items(client, status="all")}
    assert "Prepare budget" not in left
    assert left["Finish payment module"]["status"] == "open" and left["Finish payment module"]["closed_meeting_id"] is None


def test_mattermost_failure_does_not_fail_meeting(client, tmp_path):
    mm_status["code"] = 500
    m = _upload(client, tmp_path, "Standalone call")
    assert m["status"] == "done" and m["posted_at"] is None and "500" in m["post_error"]
    r = client.post(f"/api/meetings/{m['id']}/post-mattermost")
    assert r.status_code == 502
    mm_status["code"] = 200
    assert client.post(f"/api/meetings/{m['id']}/post-mattermost").json()["ok"]
    assert client.get(f"/api/meetings/{m['id']}").json()["post_error"] is None


def test_message_is_truncated_and_escaped():
    from types import SimpleNamespace
    from datetime import datetime, timezone

    m = SimpleNamespace(
        id=7, title="T", series="", duration=60, created_at=datetime.now(timezone.utc), speaker_names={},
        transcript=[], followups=[],
        minutes={"summary": "x" * 20000, "decisions": [], "action_items": [{"task": "a|b", "owner": None, "due": None}],
                 "open_questions": []},
        analytics={"score": 50, "tips": []},
    )
    text = mattermost.build_message(m)
    assert len(text) <= mattermost.MAX_LEN and "truncated" in text and "/#/meeting/7" in text


def test_migration_adds_new_columns(tmp_path):
    from sqlalchemy import create_engine, inspect, text

    from app import db

    eng = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with eng.begin() as c:  # a database created by the first version of the app
        c.execute(text("CREATE TABLE meetings (id INTEGER PRIMARY KEY, title VARCHAR(300), created_at DATETIME, "
                       "status VARCHAR(20), audio_path VARCHAR(500))"))
        c.execute(text("INSERT INTO meetings (id, title, status, audio_path) VALUES (1, 'old', 'done', '')"))
    db.Base.metadata.create_all(eng)
    db._migrate(eng)
    cols = {c["name"] for c in inspect(eng).get_columns("meetings")}
    assert {"series", "followups_json", "posted_at", "post_error", "minutes_json"} <= cols
    with eng.begin() as c:
        assert c.execute(text("SELECT series, title FROM meetings")).one() == ("", "old")
    assert inspect(eng).has_table("action_items")
