"""Users, login sessions, API tokens with scopes, and who may see which recording."""
from __future__ import annotations

import base64
import contextvars
import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, Request
from sqlalchemy import or_

from . import db
from .config import settings

SESSION_COOKIE = "falgoosh_session"
SESSION_DAYS = 14
TOKEN_PREFIX = "fgk_"
MAX_TOKENS = 10

# Eight scopes. Deleting recordings, buying, and admin work are never possible with a token.
SCOPES = {
    "meetings:read": "خواندن ضبط‌ها، متن، خروجی و جست‌وجو",
    "meetings:create": "ثبت ضبط تازه",
    "meetings:ask": "پرسش از ضبط‌ها",
    "meetings:share": "ساختن و باطل کردن لینک اشتراک",
    "series:read": "دیدن سری‌ها",
    "series:write": "ساختن سری و تغییر سری ضبط",
    "account:read": "خواندن تنظیمات، واژگان و حافظه",
    "account:write": "تغییر واژگان و حافظه",
}
CONSUMING = {"meetings:create", "meetings:ask"}  # count toward a token's daily limit


@dataclass
class Principal:
    user: db.User
    via: str  # session | token | basic
    scopes: set[str] | None = None  # None = everything the user may do (browser session)
    token_id: int | None = None
    token_team_id: int | None = None

    @property
    def id(self) -> int:
        return self.user.id

    @property
    def is_admin(self) -> bool:
        return self.user.role == "admin"


_current: contextvars.ContextVar[Principal | None] = contextvars.ContextVar("principal", default=None)


def current() -> Principal:
    p = _current.get()
    if p is None:
        raise HTTPException(401, "ابتدا وارد شوید.")
    return p


def current_or_none() -> Principal | None:
    return _current.get()


# ---------- passwords ----------
def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 240_000)
    return "pbkdf2$240000$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(dk).decode()


def check_password(password: str, stored: str) -> bool:
    try:
        _, rounds, salt, dk = stored.split("$")
        got = hashlib.pbkdf2_hmac("sha256", password.encode(), base64.b64decode(salt), int(rounds))
        return hmac.compare_digest(got, base64.b64decode(dk))
    except (ValueError, TypeError):
        return False


def validate_password(password: str) -> None:
    if len(password) < 10:
        raise HTTPException(422, "رمز باید دست‌کم ۱۰ نویسه باشد.")


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: datetime | None) -> datetime | None:
    return dt.replace(tzinfo=timezone.utc) if dt is not None and dt.tzinfo is None else dt


# ---------- bootstrap ----------
def bootstrap() -> None:
    """First start with accounts: make the admin from APP_USERNAME/APP_PASSWORD and give it the old recordings."""
    with db.get_session() as s:
        if s.query(db.User).count():
            return
        password = settings.app_password or secrets.token_urlsafe(15)
        admin = db.User(username=(settings.app_username or "admin").strip().lower(), display_name="مدیر سیستم",
                        password_hash=hash_password(password), role="admin")
        s.add(admin)
        s.flush()
        s.query(db.Meeting).filter(db.Meeting.owner_id.is_(None)).update({"owner_id": admin.id})
        s.query(db.Series).filter(db.Series.owner_id.is_(None)).update({"owner_id": admin.id})
        s.query(db.Memory).filter(db.Memory.user_id.is_(None), db.Memory.team_id.is_(None)).update({"user_id": admin.id})
        for key in ("glossary", "memory_enabled"):
            row = s.get(db.AppSetting, key)
            if row is not None:
                s.merge(db.AppSetting(key=f"{key}:u{admin.id}", value=row.value))
        s.commit()
        if not settings.app_password:
            # Nowhere else to put it: write it next to the database, readable by the service account only.
            path = settings.data_dir / "initial-admin-password.txt"
            path.write_text(f"{admin.username}\n{password}\n", encoding="utf-8")
            path.chmod(0o600)


# ---------- sessions ----------
def create_session(user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    with db.get_session() as s:
        s.query(db.LoginSession).filter(db.LoginSession.expires_at < _now()).delete()
        s.add(db.LoginSession(token_hash=_sha(token), user_id=user_id, expires_at=_now() + timedelta(days=SESSION_DAYS)))
        s.commit()
    return token


def end_session(token: str) -> None:
    with db.get_session() as s:
        s.query(db.LoginSession).filter(db.LoginSession.token_hash == _sha(token)).delete()
        s.commit()


def end_all_sessions(user_id: int) -> None:
    with db.get_session() as s:
        s.query(db.LoginSession).filter(db.LoginSession.user_id == user_id).delete()
        s.commit()


def _from_session(token: str) -> Principal | None:
    with db.get_session() as s:
        row = s.get(db.LoginSession, _sha(token))
        if row is None or _aware(row.expires_at) < _now():
            return None
        user = s.get(db.User, row.user_id)
        if user is None or not user.active:
            return None
        return Principal(user=user, via="session")


# ---------- API tokens ----------
def new_token_value() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def _from_token(raw: str) -> Principal | None:
    with db.get_session() as s:
        t = s.query(db.ApiToken).filter(db.ApiToken.token_hash == _sha(raw)).first()
        if t is None or t.revoked or (t.expires_at and _aware(t.expires_at) < _now()):
            return None
        user = s.get(db.User, t.user_id)
        if user is None or not user.active:
            return None
        if t.team_id is not None and not is_team_member(user.id, t.team_id):
            return None
        t.last_used_at = _now()
        s.commit()
        return Principal(user=user, via="token", scopes=set(filter(None, t.scopes.split(","))), token_id=t.id,
                         token_team_id=t.team_id)


def _from_basic(header: str) -> Principal | None:
    """Kept for scripts written against the old Basic Auth setup."""
    try:
        name, _, password = base64.b64decode(header).decode().partition(":")
    except (ValueError, UnicodeDecodeError):
        return None
    with db.get_session() as s:
        user = s.query(db.User).filter(db.User.username == name.strip().lower()).first()
        if user is None or not user.active or not check_password(password, user.password_hash):
            return None
        return Principal(user=user, via="basic")


# Which scope each API route needs when called with a token. None = never allowed with a token.
_RULES: list[tuple[str, str, str | None]] = [
    ("GET", r"^/api/(config|me)$", "account:read"),
    ("GET", r"^/api/settings$", "account:read"),
    ("PUT", r"^/api/settings$", "account:write"),
    ("GET", r"^/api/memory$", "account:read"),
    ("POST|PATCH|DELETE", r"^/api/memory(/\d+)?$", "account:write"),
    ("GET", r"^/api/meetings(/\d+(/(audio|export\.md|export\.docx|corrections\.jsonl))?)?$", "meetings:read"),
    ("GET", r"^/api/(search|action-items|events)$", "meetings:read"),
    ("POST", r"^/api/meetings$", "meetings:create"),
    ("POST", r"^/api/(meetings/\d+/)?ask$", "meetings:ask"),
    ("POST|DELETE", r"^/api/meetings/\d+/share$", "meetings:share"),
    ("GET", r"^/api/series(/.*)?$", "series:read"),
    ("PATCH", r"^/api/meetings/\d+/series$", "series:write"),
    ("POST|PATCH", r"^/api/series(/.*)?$", "series:write"),
]


def required_scope(method: str, path: str) -> str | None:
    for methods, pattern, scope in _RULES:
        if method in methods.split("|") and re.match(pattern, path):
            return scope
    return None


def _charge(token_id: int) -> None:
    with db.get_session() as s:
        t = s.get(db.ApiToken, token_id)
        if t is None or not t.daily_limit:
            return
        today = _now().strftime("%Y-%m-%d")
        if t.used_day != today:
            t.used_day, t.used_count = today, 0
        if t.used_count >= t.daily_limit:
            raise HTTPException(429, "سقف روزانهٔ این توکن پر شده است.")
        t.used_count += 1
        s.commit()


PUBLIC_PREFIXES = ("/api/public/", "/api/auth/login", "/api/guest/")


async def authenticate(request: Request) -> None:
    """FastAPI dependency for every route: works out who is calling and enforces token scopes."""
    _current.set(None)
    path = request.url.path
    principal = None
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        principal = _from_token(header[7:].strip())
        if principal is None:
            raise HTTPException(401, "توکن نامعتبر، باطل‌شده یا منقضی است.")
    elif header.lower().startswith("basic "):
        principal = _from_basic(header[6:].strip())
    elif request.cookies.get(SESSION_COOKIE):
        principal = _from_session(request.cookies[SESSION_COOKIE])
        if principal and request.method not in ("GET", "HEAD") and not _same_origin(request):
            raise HTTPException(403, "درخواست از مبدأ دیگری آمده است.")
    if principal is None:
        if path.startswith(PUBLIC_PREFIXES):
            return
        raise HTTPException(401, "ابتدا وارد شوید.")
    if principal.via == "token":
        scope = required_scope(request.method, path)
        if scope is None or scope not in (principal.scopes or set()):
            raise HTTPException(403, "این توکن اجازهٔ این کار را ندارد." if scope else "این کار با توکن ممکن نیست.")
        if scope in CONSUMING and principal.token_id:
            _charge(principal.token_id)
    _current.set(principal)


def _same_origin(request: Request) -> bool:
    """CSRF guard for cookie sessions: the browser's Origin (or Referer) must be this server."""
    origin = request.headers.get("origin") or request.headers.get("referer") or ""
    if not origin:
        return True  # non-browser clients and same-origin navigations without Origin
    host = request.headers.get("host", "")
    return re.match(r"^https?://([^/]+)", origin) is not None and re.match(r"^https?://([^/]+)", origin).group(1) == host


# ---------- teams & access ----------
def team_ids(user_id: int) -> set[int]:
    with db.get_session() as s:
        return {r.team_id for r in s.query(db.TeamMember).filter(db.TeamMember.user_id == user_id)}


def is_team_member(user_id: int, team_id: int) -> bool:
    with db.get_session() as s:
        return s.get(db.TeamMember, (team_id, user_id)) is not None


def is_team_admin(user_id: int, team_id: int) -> bool:
    with db.get_session() as s:
        row = s.get(db.TeamMember, (team_id, user_id))
        return row is not None and row.role == "admin"


def series_names(user_id: int) -> set[str]:
    with db.get_session() as s:
        return {r.series for r in s.query(db.SeriesMember).filter(db.SeriesMember.user_id == user_id)}


def access(p: Principal, m: db.Meeting) -> str | None:
    """'full' = owner/team/admin (edit, audio). 'series' = invited series member (minutes and text only)."""
    if p.token_team_id is not None:
        return "full" if m.team_id == p.token_team_id else None
    if p.is_admin or m.owner_id == p.id:
        return "full"
    if m.team_id is not None and m.team_id in team_ids(p.id):
        return "full"
    if m.series and m.status == "done" and m.series in series_names(p.id):
        return "series"
    return None


def visible_filter(q, p: Principal):
    """Restrict a Meeting query to what the caller may see."""
    if p.token_team_id is not None:
        return q.filter(db.Meeting.team_id == p.token_team_id)
    if p.is_admin:
        return q
    conds = [db.Meeting.owner_id == p.id]
    teams = team_ids(p.id)
    if teams:
        conds.append(db.Meeting.team_id.in_(teams))
    series = series_names(p.id)
    if series:
        conds.append((db.Meeting.series.in_(series)) & (db.Meeting.status == "done"))
    return q.filter(or_(*conds))


def require(m: db.Meeting, level: str = "view") -> str:
    """Raise 404 (not 403, so ids do not leak) unless the caller may see the meeting; 'edit' needs full access."""
    a = access(current(), m)
    if a is None or (level == "edit" and a != "full"):
        raise HTTPException(404, "Meeting not found")
    return a


def user_dict(u: db.User) -> dict:
    return {"id": u.id, "username": u.username, "display_name": u.display_name, "email": u.email,
            "role": u.role, "active": bool(u.active), "created_at": u.created_at.isoformat()}
