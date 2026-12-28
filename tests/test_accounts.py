"""Accounts, teams, series sharing, API tokens, guest links, webhooks, events and email."""
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app import accounts, db, integrations, worker
from app.config import settings
from app.main import app
from tests.conftest import ADMIN_ID

TRANSCRIPT = [{"start": 0.0, "end": 5.0, "speaker": "SPEAKER_00", "text": "گزارش فروش آماده است"}]
WAV = ("a.wav", b"RIFF0000WAVEfmt ", "audio/wav")


@pytest.fixture
def admin():
    with TestClient(app) as c:
        yield c


def user(admin, name, role="member"):
    r = admin.post("/api/admin/users", json={"username": name, "password": "password-123456", "role": role})
    assert r.status_code in (200, 409), r.text
    c = TestClient(app, login=False)
    assert c.post("/api/auth/login", json={"username": name, "password": "password-123456"}).status_code == 200
    return c


def uid(name):
    with db.get_session() as s:
        return s.query(db.User).filter(db.User.username == name).first().id


def meeting(owner_id, title="m", team_id=None, series="", status="done") -> int:
    with db.get_session() as s:
        m = db.Meeting(title=title, owner_id=owner_id, team_id=team_id, series=series, status=status,
                       audio_path=str(settings.uploads_dir / "none" / "original.wav"),
                       transcript_json=json.dumps(TRANSCRIPT, ensure_ascii=False),
                       minutes_json=json.dumps({"summary": "خلاصه", "decisions": [], "action_items": [],
                                                "open_questions": [], "key_points": [], "topics": []}))
        s.add(m)
        if series:
            s.merge(db.Series(name=series, owner_id=owner_id))
        s.commit()
        return m.id


def test_login_logout_and_lockout(admin):
    anon = TestClient(app, login=False)
    assert anon.get("/api/meetings").status_code == 401
    assert anon.get("/").status_code == 200  # the page itself loads and shows the login form
    user(admin, "lockme")
    for _ in range(5):
        assert anon.post("/api/auth/login", json={"username": "lockme", "password": "wrong-password"}).status_code == 401
    assert anon.post("/api/auth/login", json={"username": "lockme", "password": "password-123456"}).status_code == 429
    c = user(admin, "logout1")
    assert c.get("/api/me").json()["username"] == "logout1"
    c.post("/api/auth/logout")
    assert c.get("/api/me").status_code == 401


def test_members_only_see_their_own_recordings(admin):
    a, b = user(admin, "alice"), user(admin, "bob")
    mine = meeting(uid("alice"), "مال آلیس")
    other = meeting(uid("bob"), "مال باب")
    ids = [m["id"] for m in a.get("/api/meetings").json()]
    assert mine in ids and other not in ids
    assert a.get(f"/api/meetings/{other}").status_code == 404
    assert a.get(f"/api/meetings/{other}/export.docx").status_code == 404
    assert a.delete(f"/api/meetings/{other}").status_code == 404
    assert a.post(f"/api/meetings/{other}/share").status_code == 404
    assert all(h["meeting_id"] != other for h in a.get("/api/search", params={"q": "فروش"}).json())
    assert a.get("/api/admin/users").status_code == 403
    assert admin.get(f"/api/meetings/{other}").status_code == 200  # system admin sees everything
    assert b.put("/api/settings", json={"retention_hours": 24}).status_code == 403


def test_team_access_and_leaving(admin):
    lead, member = user(admin, "lead"), user(admin, "member1")
    team = lead.post("/api/teams", json={"name": "تیم پرداخت"}).json()["id"]
    mid = meeting(uid("lead"), "جلسهٔ تیم", team_id=team)
    assert member.get(f"/api/meetings/{mid}").status_code == 404
    assert member.post(f"/api/teams/{team}/members", json={"username": "member1"}).status_code == 404  # not in team
    assert lead.post(f"/api/teams/{team}/members", json={"username": "member1"}).status_code == 200
    assert member.get(f"/api/meetings/{mid}").json()["access"] == "full"
    assert member.put(f"/api/teams/{team}/glossary", json={"glossary": "x"}).status_code == 403  # not team admin
    lead.put(f"/api/teams/{team}/glossary", json={"glossary": "سپاس"})
    with db.get_session() as s:
        assert "سپاس" in worker.glossary_for(s.get(db.Meeting, mid))
    assert lead.delete(f"/api/teams/{team}/members/{uid('lead')}").status_code == 409  # last team admin
    member.delete(f"/api/teams/{team}/members/{uid('member1')}")
    assert member.get(f"/api/meetings/{mid}").status_code == 404


def test_series_members_get_minutes_and_text_but_not_audio(admin):
    owner, guest = user(admin, "sowner"), user(admin, "sguest")
    mid = meeting(uid("sowner"), series="درس شبکه")
    pending = meeting(uid("sowner"), series="درس شبکه", status="transcribing")
    token = owner.post("/api/series/درس شبکه/invite").json()["invite_token"]
    assert guest.post("/api/series/join/" + token).json()["series"] == "درس شبکه"
    d = guest.get(f"/api/meetings/{mid}").json()
    assert d["access"] == "series" and d["minutes"]["summary"] == "خلاصه" and d["audio_deleted"]
    assert guest.get(f"/api/meetings/{mid}/audio").status_code == 404
    assert guest.patch(f"/api/meetings/{mid}", json={"title": "x"}).status_code == 404
    assert guest.get(f"/api/meetings/{pending}").status_code == 404  # only finished recordings are shared
    assert guest.get("/api/series/درس شبکه/members").status_code == 404  # only the owner manages members
    assert guest.patch(f"/api/meetings/{meeting(uid('sguest'))}", json={"series": "درس شبکه"}).status_code == 200
    third = user(admin, "sthird")
    assert third.patch(f"/api/meetings/{meeting(uid('sthird'))}/series", json={"series": "درس شبکه"}).status_code == 403
    owner.delete("/api/series/درس شبکه/invite")
    assert third.post("/api/series/join/" + token).status_code == 404


def test_api_tokens_scopes_limits_and_revocation(admin, monkeypatch):
    monkeypatch.setattr(settings, "llm_model", "")  # offline answer, no network
    c = user(admin, "tokenuser")
    mid = meeting(uid("tokenuser"))
    r = c.post("/api/tokens", json={"name": "n8n", "scopes": ["meetings:read", "meetings:ask"], "expires_days": 30, "daily_limit": 1})
    raw, tid = r.json()["token"], r.json()["id"]
    assert raw.startswith("fgk_") and "token" not in c.get("/api/tokens").json()["tokens"][0]
    t = TestClient(app, login=False, headers={"Authorization": "Bearer " + raw})
    assert t.get(f"/api/meetings/{mid}").status_code == 200
    assert t.post("/api/meetings", files={"file": WAV}).status_code == 403  # no meetings:create
    assert t.delete(f"/api/meetings/{mid}").status_code == 403  # never with a token
    assert t.post("/api/tokens", json={"name": "x", "scopes": ["meetings:read"]}).status_code == 403
    assert t.get("/api/admin/users").status_code == 403
    assert t.post(f"/api/meetings/{mid}/ask", json={"question": "فروش"}).status_code == 200
    assert t.post(f"/api/meetings/{mid}/ask", json={"question": "فروش"}).status_code == 429  # daily limit 1
    c.delete(f"/api/tokens/{tid}")
    assert t.get(f"/api/meetings/{mid}").status_code == 401
    assert TestClient(app, login=False, headers={"Authorization": "Bearer fgk_bogus"}).get("/api/meetings").status_code == 401
    # expired token
    raw2 = c.post("/api/tokens", json={"name": "old", "scopes": ["meetings:read"], "expires_days": 30}).json()["token"]
    with db.get_session() as s:
        s.query(db.ApiToken).filter(db.ApiToken.token_hash == accounts._sha(raw2)).update(
            {"expires_at": datetime.now(timezone.utc) - timedelta(days=1)})
        s.commit()
    assert TestClient(app, login=False, headers={"Authorization": "Bearer " + raw2}).get("/api/meetings").status_code == 401
    assert c.post("/api/tokens", json={"name": "x", "scopes": ["root"]}).status_code == 422
    assert c.post("/api/tokens", json={"name": "x", "scopes": ["meetings:read"], "expires_days": 7}).status_code == 422
    for _ in range(10):
        c.post("/api/tokens", json={"name": "many", "scopes": ["meetings:read"]})
    assert c.post("/api/tokens", json={"name": "eleven", "scopes": ["meetings:read"]}).status_code == 409


def test_team_token_sees_only_team_recordings(admin):
    lead = user(admin, "tlead")
    team = lead.post("/api/teams", json={"name": "t2"}).json()["id"]
    in_team, personal = meeting(uid("tlead"), team_id=team), meeting(uid("tlead"))
    raw = lead.post("/api/tokens", json={"name": "team", "scopes": ["meetings:read"], "team_id": team}).json()["token"]
    t = TestClient(app, login=False, headers={"Authorization": "Bearer " + raw})
    ids = [m["id"] for m in t.get("/api/meetings").json()]
    assert in_team in ids and personal not in ids


def test_cookie_requests_from_other_origins_are_refused(admin):
    c = user(admin, "csrf")
    assert c.post("/api/memory", json={"text": "x"}, headers={"Origin": "http://evil.example"}).status_code == 403
    assert c.post("/api/memory", json={"text": "x"}, headers={"Origin": "http://testserver"}).status_code == 200


def test_guest_link_uploads_into_owner_account_once(admin, monkeypatch):
    monkeypatch.setattr(worker, "enqueue", lambda *a, **k: None)
    owner = user(admin, "gowner")
    token = owner.post("/api/guest-links", json={"title": "مصاحبه با نامزد", "kind": "interview", "max_uses": 1}).json()["token"]
    anon = TestClient(app, login=False)
    assert anon.get(f"/api/guest/{token}").json()["kind"] == "interview"
    assert anon.post(f"/api/guest/{token}/upload", files={"file": WAV}).status_code == 422  # no consent
    assert anon.post(f"/api/guest/{token}/upload", files={"file": WAV}, data={"consent": "true"}).status_code == 200
    mine = owner.get("/api/meetings").json()
    assert mine[0]["source"] == "guest" and mine[0]["kind"] == "interview" and mine[0]["owner_id"] == uid("gowner")
    assert anon.post(f"/api/guest/{token}/upload", files={"file": WAV}, data={"consent": "true"}).status_code == 404
    bad = owner.post("/api/guest-links", json={"title": "x"}).json()["token"]
    r = anon.post(f"/api/guest/{bad}/upload", files={"file": ("a.exe", b"MZ", "application/octet-stream")}, data={"consent": "true"})
    assert r.status_code == 400 and anon.get(f"/api/guest/{bad}").status_code == 200  # failed upload gives the use back


def test_idempotent_upload(admin, monkeypatch):
    monkeypatch.setattr(worker, "enqueue", lambda *a, **k: None)
    c = user(admin, "idem")
    a = c.post("/api/meetings", files={"file": WAV}, headers={"Idempotency-Key": "abc"}).json()
    b = c.post("/api/meetings", files={"file": WAV}, headers={"Idempotency-Key": "abc"}).json()
    assert a["id"] == b["id"]


def test_webhook_signed_delivery_and_events_feed(admin, monkeypatch):
    sent = []
    monkeypatch.setattr(integrations.httpx, "post", lambda url, content, timeout, headers: sent.append((url, content, headers)) or type("R", (), {"status_code": 200})())
    monkeypatch.setattr(integrations.threading, "Thread", lambda target, args, daemon: type("T", (), {"start": lambda self: target(*args)})())
    c = user(admin, "hooker")
    monkeypatch.setattr(settings, "webhook_allowed_hosts", "")
    assert c.post("/api/webhooks", json={"url": "http://n8n.local/hook", "events": ["meeting.done"]}).status_code == 422
    monkeypatch.setattr(settings, "webhook_allowed_hosts", "n8n.local")
    assert c.post("/api/webhooks", json={"url": "ftp://x", "events": ["meeting.done"]}).status_code == 422
    secret = c.post("/api/webhooks", json={"url": "http://n8n.local/hook", "events": ["meeting.done"]}).json()["secret"]
    mid = meeting(uid("hooker"))
    worker.notify(mid, "meeting.done")
    url, body, headers = sent[-1]
    assert url == "http://n8n.local/hook" and json.loads(body)["meeting_id"] == mid
    assert headers["X-Falgoosh-Signature"] == "sha256=" + integrations.sign(secret, body, headers["X-Falgoosh-Timestamp"])
    monkeypatch.setattr(settings, "webhook_allowed_hosts", "")
    worker.notify(mid, "meeting.done")
    assert len(sent) == 1
    feed = c.get("/api/events").json()
    assert feed[-1]["meeting_id"] == mid and feed[-1]["type"] == "meeting.done"
    other = user(admin, "nosy")
    assert all(e["meeting_id"] != mid for e in other.get("/api/events").json())


def test_email_needs_approval_of_exact_content_and_sends_once(admin, monkeypatch):
    c = user(admin, "mailer")
    mid = meeting(uid("mailer"))
    body = {"recipients": ["a@example.com"], "subject": "خلاصه", "body": "متن", "attach_docx": True}
    assert c.get(f"/api/meetings/{mid}/email").json()["enabled"] is False
    approval = c.post(f"/api/meetings/{mid}/email/approve", json=body).json()["approval"]
    assert c.post(f"/api/meetings/{mid}/email/send", json={**body, "approval": approval}).status_code == 503
    monkeypatch.setattr(settings, "smtp_host", "smtp.local")
    monkeypatch.setattr(settings, "smtp_from", "noreply@example.com")
    outbox = []
    monkeypatch.setattr(integrations, "send", lambda rec, subj, text, att: outbox.append((rec, subj, text, att)))
    changed = {**body, "body": "متن دیگر", "approval": approval}
    assert c.post(f"/api/meetings/{mid}/email/send", json=changed).status_code == 409
    assert c.post(f"/api/meetings/{mid}/email/send", json={**body, "approval": approval}).json()["status"] == "sent"
    assert c.post(f"/api/meetings/{mid}/email/send", json={**body, "approval": approval}).json()["duplicate"]
    assert len(outbox) == 1 and outbox[0][3][0].endswith(".docx")
    assert c.post(f"/api/meetings/{mid}/email/approve", json={**body, "recipients": ["not-an-email"]}).status_code == 422


def test_admin_cannot_remove_the_last_admin(admin):
    assert admin.patch(f"/api/admin/users/{ADMIN_ID}", json={"role": "member"}).status_code == 409
    assert admin.post("/api/admin/users", json={"username": "x", "password": "password-123456"}).status_code == 422
    assert admin.post("/api/admin/users", json={"username": "shortpw", "password": "short"}).status_code == 422
    u = admin.get("/api/admin/usage").json()
    assert any(r["user_id"] == ADMIN_ID for r in u)


def test_password_change_ends_other_sessions(admin):
    c = user(admin, "pwchange")
    other = TestClient(app, login=False)
    other.post("/api/auth/login", json={"username": "pwchange", "password": "password-123456"})
    assert c.post("/api/me/password", json={"current": "wrong", "new": "new-password-123"}).status_code == 403
    assert c.post("/api/me/password", json={"current": "password-123456", "new": "new-password-123"}).status_code == 200
    assert other.get("/api/me").status_code == 401 and c.get("/api/me").status_code == 200


def test_basic_auth_still_works_for_old_scripts(admin):
    import base64
    basic = lambda pw: {"Authorization": "Basic " + base64.b64encode(f"admin:{pw}".encode()).decode()}
    assert TestClient(app, login=False, headers=basic("test-admin-password")).get("/api/meetings").status_code == 200
    assert TestClient(app, login=False, headers=basic("nope")).get("/api/meetings").status_code == 401


def test_admin_renames_user(admin):
    c = user(admin, "rename-me")
    target = uid("rename-me")
    assert admin.patch(f"/api/admin/users/{target}", json={"username": "BAD NAME"}).status_code == 422
    user(admin, "taken-name")
    assert admin.patch(f"/api/admin/users/{target}", json={"username": "taken-name"}).status_code == 409
    r = admin.patch(f"/api/admin/users/{target}", json={"username": "Renamed.User"})
    assert r.status_code == 200 and r.json()["username"] == "renamed.user"
    assert c.get("/api/me").status_code == 401  # old sessions end
    fresh = TestClient(app, login=False)
    assert fresh.post("/api/auth/login", json={"username": "rename-me", "password": "password-123456"}).status_code == 401
    assert fresh.post("/api/auth/login", json={"username": "renamed.user", "password": "password-123456"}).status_code == 200
