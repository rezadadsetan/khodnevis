"""Routes for login, users, teams, series sharing, API tokens, guest links, webhooks, events and email."""
from __future__ import annotations

import re
import secrets
import time
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, File, Form, HTTPException, Request, Response, UploadFile
from pydantic import BaseModel
from sqlalchemy import func

from . import accounts, db, docs, integrations
from .accounts import current

router = APIRouter()

USERNAME_RE = re.compile(r"^[a-z0-9._-]{3,40}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt):
    return dt.replace(tzinfo=timezone.utc) if dt is not None and dt.tzinfo is None else dt


def _need_admin():
    if not current().is_admin:
        raise HTTPException(403, "فقط مدیر سیستم.")


def _no_token():
    if current().via == "token":
        raise HTTPException(403, "این کار با توکن ممکن نیست.")


# ---------- login ----------
_failures: dict[str, list[float]] = {}


class LoginBody(BaseModel):
    username: str
    password: str


@router.post("/api/auth/login")
def login(body: LoginBody, request: Request, response: Response):
    name = body.username.strip().lower()
    key = f"{name}|{request.client.host if request.client else ''}"
    recent = [t for t in _failures.get(key, []) if time.time() - t < 300]
    if len(recent) >= 5:
        raise HTTPException(429, "چند بار پشت سر هم اشتباه وارد شد. پنج دقیقهٔ دیگر دوباره امتحان کنید.")
    with db.get_session() as s:
        user = s.query(db.User).filter(db.User.username == name).first()
        ok = user is not None and user.active and accounts.check_password(body.password, user.password_hash)
    if not ok:
        _failures[key] = recent + [time.time()]
        raise HTTPException(401, "نام کاربری یا رمز درست نیست.")
    _failures.pop(key, None)
    token = accounts.create_session(user.id)
    response.set_cookie(accounts.SESSION_COOKIE, token, max_age=accounts.SESSION_DAYS * 86400, httponly=True,
                        samesite="lax", secure=request.url.scheme == "https", path="/")
    return accounts.user_dict(user)


@router.post("/api/auth/logout")
def logout(request: Request, response: Response):
    token = request.cookies.get(accounts.SESSION_COOKIE)
    if token:
        accounts.end_session(token)
    response.delete_cookie(accounts.SESSION_COOKIE, path="/")
    return {"ok": True}


@router.get("/api/me")
def me():
    p = current()
    with db.get_session() as s:
        teams = [{"id": t.id, "name": t.name, "role": tm.role} for tm, t in
                 s.query(db.TeamMember, db.Team).join(db.Team, db.Team.id == db.TeamMember.team_id)
                 .filter(db.TeamMember.user_id == p.id).order_by(db.Team.name)]
    return {**accounts.user_dict(p.user), "teams": teams, "via": p.via,
            "series_memberships": sorted(accounts.series_names(p.id)),
            "email_enabled": integrations.email_enabled()}


class ProfileBody(BaseModel):
    display_name: str | None = None
    email: str | None = None


@router.patch("/api/me")
def update_me(body: ProfileBody):
    _no_token()
    with db.get_session() as s:
        u = s.get(db.User, current().id)
        if body.display_name is not None:
            u.display_name = body.display_name.strip()[:200]
        if body.email is not None:
            if body.email.strip() and not EMAIL_RE.match(body.email.strip()):
                raise HTTPException(422, "ایمیل معتبر نیست.")
            u.email = body.email.strip()
        s.commit()
        return accounts.user_dict(u)


class PasswordBody(BaseModel):
    current: str
    new: str


@router.post("/api/me/password")
def change_password(body: PasswordBody, request: Request, response: Response):
    _no_token()
    accounts.validate_password(body.new)
    with db.get_session() as s:
        u = s.get(db.User, current().id)
        if not accounts.check_password(body.current, u.password_hash):
            raise HTTPException(403, "رمز فعلی درست نیست.")
        u.password_hash = accounts.hash_password(body.new)
        s.commit()
    accounts.end_all_sessions(u.id)
    token = accounts.create_session(u.id)
    response.set_cookie(accounts.SESSION_COOKIE, token, max_age=accounts.SESSION_DAYS * 86400, httponly=True,
                        samesite="lax", secure=request.url.scheme == "https", path="/")
    return {"ok": True}


# ---------- users (system admin) ----------
class NewUser(BaseModel):
    username: str
    password: str
    display_name: str = ""
    email: str = ""
    role: str = "member"


class UserPatch(BaseModel):
    username: str | None = None
    display_name: str | None = None
    email: str | None = None
    role: str | None = None
    active: bool | None = None
    password: str | None = None


@router.get("/api/admin/users")
def list_users():
    _need_admin(); _no_token()
    with db.get_session() as s:
        return [accounts.user_dict(u) for u in s.query(db.User).order_by(db.User.username)]


@router.post("/api/admin/users")
def create_user(body: NewUser):
    _need_admin(); _no_token()
    name = body.username.strip().lower()
    if not USERNAME_RE.match(name):
        raise HTTPException(422, "نام کاربری ۳ تا ۴۰ نویسهٔ لاتین کوچک، رقم، نقطه، خط تیره یا زیرخط باشد.")
    if body.role not in ("admin", "member"):
        raise HTTPException(422, "نقش نامعتبر است.")
    accounts.validate_password(body.password)
    with db.get_session() as s:
        if s.query(db.User).filter(db.User.username == name).first():
            raise HTTPException(409, "این نام کاربری وجود دارد.")
        u = db.User(username=name, display_name=body.display_name.strip(), email=body.email.strip(),
                    password_hash=accounts.hash_password(body.password), role=body.role)
        s.add(u)
        s.commit()
        return accounts.user_dict(u)


@router.patch("/api/admin/users/{user_id}")
def update_user(user_id: int, body: UserPatch):
    _need_admin(); _no_token()
    with db.get_session() as s:
        u = s.get(db.User, user_id)
        if u is None:
            raise HTTPException(404, "کاربر پیدا نشد.")
        demoting = (body.role == "member" or body.active is False) and u.role == "admin"
        if demoting and s.query(db.User).filter(db.User.role == "admin", db.User.active == 1).count() <= 1:
            raise HTTPException(409, "دست‌کم یک مدیر فعال باید بماند.")
        renamed = False
        if body.username is not None:
            name = body.username.strip().lower()
            if not USERNAME_RE.match(name):
                raise HTTPException(422, "نام کاربری ۳ تا ۴۰ نویسهٔ لاتین کوچک، رقم، نقطه، خط تیره یا زیرخط باشد.")
            if name != u.username:
                if s.query(db.User).filter(db.User.username == name, db.User.id != u.id).first():
                    raise HTTPException(409, "این نام کاربری وجود دارد.")
                u.username = name
                renamed = True
        if body.role is not None:
            if body.role not in ("admin", "member"):
                raise HTTPException(422, "نقش نامعتبر است.")
            u.role = body.role
        if body.display_name is not None:
            u.display_name = body.display_name.strip()
        if body.email is not None:
            u.email = body.email.strip()
        if body.active is not None:
            u.active = int(body.active)
        if body.password:
            accounts.validate_password(body.password)
            u.password_hash = accounts.hash_password(body.password)
        s.commit()
        if body.active is False or body.password or renamed:
            accounts.end_all_sessions(u.id)
        return accounts.user_dict(u)


@router.get("/api/admin/usage")
def usage():
    """Audio minutes processed per person: this month and in total."""
    _need_admin(); _no_token()
    start = _now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    with db.get_session() as s:
        users = {u.id: u for u in s.query(db.User)}
        total = dict(s.query(db.Meeting.owner_id, func.sum(db.Meeting.duration)).group_by(db.Meeting.owner_id))
        month = dict(s.query(db.Meeting.owner_id, func.sum(db.Meeting.duration))
                     .filter(db.Meeting.created_at >= start).group_by(db.Meeting.owner_id))
        count = dict(s.query(db.Meeting.owner_id, func.count(db.Meeting.id)).group_by(db.Meeting.owner_id))
    return [{"user_id": uid, "username": u.username, "display_name": u.display_name,
             "minutes_month": round((month.get(uid) or 0) / 60), "minutes_total": round((total.get(uid) or 0) / 60),
             "recordings": count.get(uid, 0)} for uid, u in users.items()]


# ---------- teams ----------
class TeamBody(BaseModel):
    name: str


class MemberBody(BaseModel):
    username: str
    role: str = "member"


class GlossaryBody(BaseModel):
    glossary: str


class TextBody(BaseModel):
    text: str


def _team(s, team_id: int, admin: bool = False) -> db.Team:
    t = s.get(db.Team, team_id)
    p = current()
    if t is None or not (p.is_admin or accounts.is_team_member(p.id, team_id)):
        raise HTTPException(404, "تیم پیدا نشد.")
    if admin and not (p.is_admin or accounts.is_team_admin(p.id, team_id)):
        raise HTTPException(403, "فقط ادمین تیم.")
    return t


@router.get("/api/teams")
def list_teams():
    _no_token()
    p = current()
    with db.get_session() as s:
        q = s.query(db.Team)
        if not p.is_admin:
            q = q.filter(db.Team.id.in_(accounts.team_ids(p.id) or {-1}))
        return [{"id": t.id, "name": t.name, "my_role": "admin" if accounts.is_team_admin(p.id, t.id) else
                 ("member" if accounts.is_team_member(p.id, t.id) else None)} for t in q.order_by(db.Team.name)]


@router.post("/api/teams")
def create_team(body: TeamBody):
    _no_token()
    name = body.name.strip()[:200]
    if not name:
        raise HTTPException(422, "نام تیم خالی است.")
    with db.get_session() as s:
        t = db.Team(name=name)
        s.add(t)
        s.flush()
        s.add(db.TeamMember(team_id=t.id, user_id=current().id, role="admin"))
        s.commit()
        return {"id": t.id, "name": t.name}


@router.get("/api/teams/{team_id}")
def get_team(team_id: int):
    _no_token()
    with db.get_session() as s:
        t = _team(s, team_id)
        start = _now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        used = dict(s.query(db.Meeting.owner_id, func.sum(db.Meeting.duration))
                    .filter(db.Meeting.team_id == team_id, db.Meeting.created_at >= start).group_by(db.Meeting.owner_id))
        members = [{"user_id": u.id, "username": u.username, "display_name": u.display_name, "role": tm.role,
                    "minutes_month": round((used.get(u.id) or 0) / 60)}
                   for tm, u in s.query(db.TeamMember, db.User).join(db.User, db.User.id == db.TeamMember.user_id)
                   .filter(db.TeamMember.team_id == team_id).order_by(db.User.username)]
        memory = [{"id": r.id, "text": r.text} for r in s.query(db.Memory).filter(db.Memory.team_id == team_id).order_by(db.Memory.id.desc())]
        p = current()
        return {"id": t.id, "name": t.name, "glossary": t.glossary, "members": members, "memory": memory,
                "is_admin": p.is_admin or accounts.is_team_admin(p.id, team_id)}


@router.patch("/api/teams/{team_id}")
def rename_team(team_id: int, body: TeamBody):
    _no_token()
    with db.get_session() as s:
        t = _team(s, team_id, admin=True)
        t.name = body.name.strip()[:200] or t.name
        s.commit()
    return {"ok": True}


@router.delete("/api/teams/{team_id}")
def delete_team(team_id: int):
    """Recordings stay with their owners; only the team, its members, vocabulary and memory go."""
    _no_token()
    with db.get_session() as s:
        t = _team(s, team_id, admin=True)
        s.query(db.TeamMember).filter(db.TeamMember.team_id == team_id).delete()
        s.query(db.Memory).filter(db.Memory.team_id == team_id).delete()
        s.query(db.Meeting).filter(db.Meeting.team_id == team_id).update({"team_id": None})
        s.query(db.ApiToken).filter(db.ApiToken.team_id == team_id).update({"revoked": 1})
        s.delete(t)
        s.commit()
    return {"ok": True}


@router.post("/api/teams/{team_id}/members")
def add_member(team_id: int, body: MemberBody):
    _no_token()
    if body.role not in ("admin", "member"):
        raise HTTPException(422, "نقش نامعتبر است.")
    with db.get_session() as s:
        _team(s, team_id, admin=True)
        u = s.query(db.User).filter(db.User.username == body.username.strip().lower(), db.User.active == 1).first()
        if u is None:
            raise HTTPException(404, "کاربری با این نام نیست.")
        s.merge(db.TeamMember(team_id=team_id, user_id=u.id, role=body.role))
        s.commit()
    return {"ok": True}


@router.delete("/api/teams/{team_id}/members/{user_id}")
def remove_member(team_id: int, user_id: int):
    """A team admin removes anyone; a member may leave. Leaving ends access to the team's recordings."""
    _no_token()
    p = current()
    with db.get_session() as s:
        _team(s, team_id, admin=user_id != p.id)
        admins = s.query(db.TeamMember).filter(db.TeamMember.team_id == team_id, db.TeamMember.role == "admin").count()
        row = s.get(db.TeamMember, (team_id, user_id))
        if row is not None and row.role == "admin" and admins <= 1:
            raise HTTPException(409, "تیم دست‌کم یک ادمین لازم دارد.")
        s.query(db.TeamMember).filter(db.TeamMember.team_id == team_id, db.TeamMember.user_id == user_id).delete()
        s.query(db.ApiToken).filter(db.ApiToken.team_id == team_id, db.ApiToken.user_id == user_id).update({"revoked": 1})
        s.commit()
    return {"ok": True}


@router.put("/api/teams/{team_id}/glossary")
def team_glossary(team_id: int, body: GlossaryBody):
    _no_token()
    with db.get_session() as s:
        t = _team(s, team_id, admin=True)
        t.glossary = body.glossary.strip()[:8000]
        s.commit()
    return {"ok": True}


@router.post("/api/teams/{team_id}/memory")
def team_memory_add(team_id: int, body: TextBody):
    _no_token()
    with db.get_session() as s:
        _team(s, team_id, admin=True)
        if body.text.strip():
            s.add(db.Memory(text=body.text.strip()[:500], team_id=team_id))
            s.commit()
    return {"ok": True}


@router.delete("/api/teams/{team_id}/memory/{mem_id}")
def team_memory_delete(team_id: int, mem_id: int):
    _no_token()
    with db.get_session() as s:
        _team(s, team_id, admin=True)
        s.query(db.Memory).filter(db.Memory.id == mem_id, db.Memory.team_id == team_id).delete()
        s.commit()
    return {"ok": True}


class MeetingTeamBody(BaseModel):
    team_id: int | None


@router.patch("/api/meetings/{meeting_id}/team")
def set_meeting_team(meeting_id: int, body: MeetingTeamBody):
    _no_token()
    p = current()
    with db.get_session() as s:
        m = s.get(db.Meeting, meeting_id)
        if m is None or (m.owner_id != p.id and not p.is_admin):
            raise HTTPException(404, "Meeting not found")
        if body.team_id is not None and not (p.is_admin or accounts.is_team_member(p.id, body.team_id)):
            raise HTTPException(403, "عضو این تیم نیستید.")
        m.team_id = body.team_id
        s.commit()
    return {"ok": True}


# ---------- series sharing ----------
def _own_series(s, name: str) -> db.Series:
    ser = s.get(db.Series, name)
    p = current()
    if ser is None or not (p.is_admin or ser.owner_id == p.id):
        raise HTTPException(404, "سری پیدا نشد یا صاحب آن نیستید.")
    return ser


@router.get("/api/series/{name}/members")
def series_members(name: str):
    with db.get_session() as s:
        ser = _own_series(s, name)
        rows = s.query(db.SeriesMember, db.User).join(db.User, db.User.id == db.SeriesMember.user_id).filter(db.SeriesMember.series == name)
        return {"invite_token": ser.invite_token,
                "members": [{"user_id": u.id, "username": u.username, "display_name": u.display_name,
                             "joined_at": sm.joined_at.isoformat()} for sm, u in rows]}


@router.post("/api/series/{name}/invite")
def series_invite(name: str):
    with db.get_session() as s:
        ser = _own_series(s, name)
        ser.invite_token = ser.invite_token or secrets.token_urlsafe(18)
        s.commit()
        return {"invite_token": ser.invite_token}


@router.delete("/api/series/{name}/invite")
def series_invite_revoke(name: str):
    _no_token()
    with db.get_session() as s:
        ser = _own_series(s, name)
        ser.invite_token = None
        s.commit()
    return {"ok": True}


@router.post("/api/series/join/{token}")
def series_join(token: str):
    _no_token()
    with db.get_session() as s:
        ser = s.query(db.Series).filter(db.Series.invite_token == token).first() if len(token) >= 16 else None
        if ser is None:
            raise HTTPException(404, "لینک دعوت معتبر نیست یا باطل شده.")
        s.merge(db.SeriesMember(series=ser.name, user_id=current().id))
        s.commit()
        return {"series": ser.name}


@router.delete("/api/series/{name}/members/{user_id}")
def series_remove(name: str, user_id: int):
    _no_token()
    with db.get_session() as s:
        if user_id != current().id:
            _own_series(s, name)
        s.query(db.SeriesMember).filter(db.SeriesMember.series == name, db.SeriesMember.user_id == user_id).delete()
        s.commit()
    return {"ok": True}


# ---------- API tokens ----------
class TokenBody(BaseModel):
    name: str
    scopes: list[str]
    expires_days: int = 90  # 30 | 90 | 365 | 0 (never)
    daily_limit: int = 0
    team_id: int | None = None


def _token_dict(t: db.ApiToken) -> dict:
    exp = _aware(t.expires_at)
    return {"id": t.id, "name": t.name, "prefix": t.prefix, "scopes": [x for x in t.scopes.split(",") if x],
            "team_id": t.team_id, "daily_limit": t.daily_limit, "used_today": t.used_count if t.used_day == _now().strftime("%Y-%m-%d") else 0,
            "expires_at": exp.isoformat() if exp else None, "revoked": bool(t.revoked),
            "expired": bool(exp and exp < _now()), "created_at": t.created_at.isoformat(),
            "last_used_at": t.last_used_at.isoformat() if t.last_used_at else None}


@router.get("/api/tokens")
def list_tokens():
    _no_token()
    with db.get_session() as s:
        return {"scopes": accounts.SCOPES,
                "tokens": [_token_dict(t) for t in s.query(db.ApiToken).filter(db.ApiToken.user_id == current().id).order_by(db.ApiToken.id.desc())]}


@router.post("/api/tokens")
def create_token(body: TokenBody):
    _no_token()
    p = current()
    scopes = sorted(set(body.scopes))
    if not scopes or any(x not in accounts.SCOPES for x in scopes):
        raise HTTPException(422, "دست‌کم یک دسترسی معتبر انتخاب کنید.")
    if body.expires_days not in (30, 90, 365, 0):
        raise HTTPException(422, "انقضا باید ۳۰، ۹۰، ۳۶۵ روز یا بدون انقضا باشد.")
    if not 0 <= body.daily_limit <= 100000:
        raise HTTPException(422, "سقف روزانه نامعتبر است.")
    if body.team_id is not None and not (p.is_admin or accounts.is_team_admin(p.id, body.team_id)):
        raise HTTPException(403, "فقط ادمین تیم توکن تیمی می‌سازد.")
    with db.get_session() as s:
        active = s.query(db.ApiToken).filter(db.ApiToken.user_id == p.id, db.ApiToken.revoked == 0).all()
        if sum(1 for t in active if not (t.expires_at and _aware(t.expires_at) < _now())) >= accounts.MAX_TOKENS:
            raise HTTPException(409, f"حداکثر {accounts.MAX_TOKENS} توکن فعال. یکی را باطل کنید.")
        raw = accounts.new_token_value()
        t = db.ApiToken(user_id=p.id, team_id=body.team_id, name=body.name.strip()[:100] or "توکن", prefix=raw[:10],
                        token_hash=accounts._sha(raw), scopes=",".join(scopes), daily_limit=body.daily_limit,
                        expires_at=_now() + timedelta(days=body.expires_days) if body.expires_days else None)
        s.add(t)
        s.commit()
        return {**_token_dict(t), "token": raw}


@router.delete("/api/tokens/{token_id}")
def revoke_token(token_id: int):
    _no_token()
    with db.get_session() as s:
        t = s.get(db.ApiToken, token_id)
        if t is None or t.user_id != current().id:
            raise HTTPException(404, "توکن پیدا نشد.")
        t.revoked = 1
        s.commit()
    return {"ok": True}


# ---------- guest recording links ----------
class GuestBody(BaseModel):
    title: str = ""
    kind: str = "meeting"
    series: str = ""
    team_id: int | None = None
    hours: int = 72
    max_uses: int = 1


@router.get("/api/guest-links")
def list_guest_links():
    _no_token()
    with db.get_session() as s:
        return [{"token": g.token, "title": g.title, "kind": g.kind, "series": g.series, "uses": g.uses, "max_uses": g.max_uses,
                 "expires_at": _aware(g.expires_at).isoformat(), "active": not g.revoked and _aware(g.expires_at) > _now() and g.uses < g.max_uses}
                for g in s.query(db.GuestLink).filter(db.GuestLink.user_id == current().id).order_by(db.GuestLink.created_at.desc())]


@router.post("/api/guest-links")
def create_guest_link(body: GuestBody):
    _no_token()
    p = current()
    if body.kind not in docs.KIND_LABEL or not 1 <= body.hours <= 24 * 30 or not 1 <= body.max_uses <= 50:
        raise HTTPException(422, "مقادیر لینک مهمان نامعتبر است.")
    if body.team_id is not None and not (p.is_admin or accounts.is_team_member(p.id, body.team_id)):
        raise HTTPException(403, "عضو این تیم نیستید.")
    with db.get_session() as s:
        g = db.GuestLink(token=secrets.token_urlsafe(18), user_id=p.id, title=body.title.strip()[:300], kind=body.kind,
                         series=body.series.strip()[:200], team_id=body.team_id, max_uses=body.max_uses,
                         expires_at=_now() + timedelta(hours=body.hours))
        s.add(g)
        s.commit()
        return {"token": g.token}


@router.delete("/api/guest-links/{token}")
def revoke_guest_link(token: str):
    _no_token()
    with db.get_session() as s:
        g = s.get(db.GuestLink, token)
        if g is None or g.user_id != current().id:
            raise HTTPException(404, "لینک پیدا نشد.")
        g.revoked = 1
        s.commit()
    return {"ok": True}


def _guest(s, token: str) -> db.GuestLink:
    g = s.get(db.GuestLink, token) if len(token) >= 16 else None
    if g is None or g.revoked or _aware(g.expires_at) < _now() or g.uses >= g.max_uses:
        raise HTTPException(404, "این لینک ضبط معتبر نیست، منقضی شده یا استفاده شده است.")
    return g


@router.get("/api/guest/{token}")
def guest_info(token: str):
    from .config import settings
    with db.get_session() as s:
        g = _guest(s, token)
        owner = s.get(db.User, g.user_id)
        return {"title": g.title, "kind": g.kind, "owner": owner.display_name or owner.username if owner else "",
                "max_upload_mb": settings.max_upload_mb, "max_audio_seconds": settings.max_audio_seconds}


@router.post("/api/guest/{token}/upload")
def guest_upload(token: str, request: Request, file: UploadFile = File(...), consent: bool = Form(False),
                 title: str = Form("")):
    """The guest records with the owner's link; the recording lands in the owner's account."""
    from . import main
    if not consent:
        raise HTTPException(422, "تأیید رضایت شرکت‌کنندگان لازم است.")
    with db.get_session() as s:
        g = _guest(s, token)
        owner = s.get(db.User, g.user_id)
        if owner is None or not owner.active:
            raise HTTPException(404, "این لینک ضبط معتبر نیست.")
        # Claim one use first, so two parallel uploads cannot both pass a one-time link
        claimed = s.query(db.GuestLink).filter(
            db.GuestLink.token == token,
            db.GuestLink.revoked == 0,
            db.GuestLink.expires_at >= _now(),
            db.GuestLink.uses < db.GuestLink.max_uses,
        ).update({"uses": db.GuestLink.uses + 1}, synchronize_session=False)
        s.commit()
        if not claimed:
            raise HTTPException(409, "این لینک همین حالا استفاده شد.")
        info = (g.title, g.kind, g.series, g.team_id)
    tok = accounts._current.set(accounts.Principal(user=owner, via="session"))
    try:
        result = main.create_meeting(file=file, quality_mode="standard", audio_review=False,
                                     title=title.strip() or info[0] or "ضبط مهمان", language="", output_language="",
                                     agenda="", attendees=0, num_speakers=0, hourly_cost=-1, series=info[2],
                                     mattermost_channel=None, kind=info[1], criteria="", attachment=None,
                                     team_id=info[3], request=None)
    except HTTPException:
        with db.get_session() as s:  # give the use back when the upload itself was rejected
            s.query(db.GuestLink).filter(db.GuestLink.token == token).update({"uses": db.GuestLink.uses - 1})
            s.commit()
        raise
    finally:
        accounts._current.reset(tok)
    with db.get_session() as s:
        s.query(db.Meeting).filter(db.Meeting.id == result["id"]).update({"source": "guest"})
        s.commit()
    return {"ok": True}


# ---------- webhooks ----------
class WebhookBody(BaseModel):
    url: str
    events: list[str] = ["meeting.done"]


@router.get("/api/webhooks")
def list_webhooks():
    _no_token()
    with db.get_session() as s:
        return [{"id": h.id, "url": h.url, "events": h.events.split(","), "active": bool(h.active), "last_status": h.last_status}
                for h in s.query(db.Webhook).filter(db.Webhook.user_id == current().id)]


@router.post("/api/webhooks")
def create_webhook(body: WebhookBody):
    _no_token()
    events = [e for e in body.events if e in integrations.EVENTS]
    if not events:
        raise HTTPException(422, "دست‌کم یک رویداد انتخاب کنید.")
    try:
        integrations.check_webhook_url(body.url.strip())
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    with db.get_session() as s:
        h = db.Webhook(user_id=current().id, url=body.url.strip()[:500], secret=secrets.token_urlsafe(24), events=",".join(events))
        s.add(h)
        s.commit()
        return {"id": h.id, "secret": h.secret}


@router.delete("/api/webhooks/{hook_id}")
def delete_webhook(hook_id: int):
    _no_token()
    with db.get_session() as s:
        s.query(db.Webhook).filter(db.Webhook.id == hook_id, db.Webhook.user_id == current().id).delete()
        s.commit()
    return {"ok": True}


# ---------- events feed ----------
@router.get("/api/events")
def events(after: int = 0, limit: int = 100):
    """Changes since an event id, for clients that poll instead of using webhooks."""
    with db.get_session() as s:
        visible = accounts.visible_filter(s.query(db.Meeting.id), current())
        rows = (s.query(db.Event).filter(db.Event.id > after, db.Event.meeting_id.in_(visible.scalar_subquery()))
                .order_by(db.Event.id).limit(min(max(limit, 1), 500)).all())
        return [{"id": e.id, "meeting_id": e.meeting_id, "type": e.type, "created_at": e.created_at.isoformat()} for e in rows]


# ---------- email ----------
class EmailBody(BaseModel):
    recipients: list[str]
    subject: str
    body: str
    attach_docx: bool = False
    approval: str | None = None


def _email_meeting(s, meeting_id: int) -> db.Meeting:
    _no_token()
    m = s.get(db.Meeting, meeting_id)
    if m is None:
        raise HTTPException(404, "Meeting not found")
    accounts.require(m, "edit")
    if m.status != "done":
        raise HTTPException(409, "خروجی هنوز آماده نیست.")
    return m


def _clean(body: EmailBody) -> list[str]:
    rec = sorted({r.strip().lower() for r in body.recipients if r.strip()})
    if not rec or len(rec) > 30 or any(not EMAIL_RE.match(r) for r in rec):
        raise HTTPException(422, "بین ۱ تا ۳۰ ایمیل معتبر وارد کنید.")
    if not body.subject.strip() or len(body.subject) > 300 or len(body.body) > 50000:
        raise HTTPException(422, "موضوع یا متن نامعتبر است.")
    return rec


@router.get("/api/meetings/{meeting_id}/email")
def email_draft(meeting_id: int):
    with db.get_session() as s:
        m = _email_meeting(s, meeting_id)
        sent = [{"recipients": e.recipients, "subject": e.subject, "status": e.status, "created_at": e.created_at.isoformat()}
                for e in s.query(db.EmailLog).filter(db.EmailLog.meeting_id == meeting_id).order_by(db.EmailLog.id.desc())]
        return {"enabled": integrations.email_enabled(), **integrations.draft(m), "history": sent}


@router.post("/api/meetings/{meeting_id}/email/approve")
def email_approve(meeting_id: int, body: EmailBody):
    """Step 1: the person reviews the exact email and gets an approval code bound to that content."""
    with db.get_session() as s:
        _email_meeting(s, meeting_id)
    rec = _clean(body)
    return {"approval": integrations.digest(meeting_id, rec, body.subject.strip(), body.body, body.attach_docx), "recipients": rec}


@router.post("/api/meetings/{meeting_id}/email/send")
def email_send(meeting_id: int, body: EmailBody):
    """Step 2: send only if the content still matches the approval. Sending the same approval twice sends once."""
    if not integrations.email_enabled():
        raise HTTPException(503, "ارسال ایمیل هنوز تنظیم نشده است (SMTP).")
    with db.get_session() as s:
        m = _email_meeting(s, meeting_id)
        rec = _clean(body)
        dg = integrations.digest(meeting_id, rec, body.subject.strip(), body.body, body.attach_docx)
        if not body.approval or body.approval != dg:
            raise HTTPException(409, "متن یا گیرنده‌ها بعد از تأیید تغییر کرده‌اند. دوباره تأیید کنید.")
        prior = s.query(db.EmailLog).filter(db.EmailLog.digest == dg).first()
        if prior is not None and prior.status in ("sent", "sending"):
            return {"status": prior.status, "duplicate": True}
        log_row = prior or db.EmailLog(meeting_id=meeting_id, user_id=current().id, digest=dg,
                                       recipients=", ".join(rec), subject=body.subject.strip())
        log_row.status, log_row.error = "sending", ""
        s.add(log_row)
        s.commit()
        attachment = (f"meeting-{meeting_id}.docx", docs.to_docx(m, False)) if body.attach_docx else None
    try:
        integrations.send(rec, body.subject.strip(), body.body, attachment)
        status, error = "sent", ""
    except Exception as e:  # noqa: BLE001
        status, error = "failed", f"{type(e).__name__}: {e}"[:500]
    with db.get_session() as s:
        row = s.query(db.EmailLog).filter(db.EmailLog.digest == dg).first()
        row.status, row.error = status, error
        s.commit()
    if status == "failed":
        raise HTTPException(502, "ارسال نشد: " + error)
    return {"status": "sent"}


class MeetingSeriesBody(BaseModel):
    series: str


@router.patch("/api/meetings/{meeting_id}/series")
def set_meeting_series(meeting_id: int, body: MeetingSeriesBody):
    from . import main
    with db.get_session() as s:
        m = s.get(db.Meeting, meeting_id)
        if m is None:
            raise HTTPException(404, "Meeting not found")
        accounts.require(m, "edit")
        main._set_series(s, m, body.series[:200])
        s.commit()
        return {"series": m.series}
