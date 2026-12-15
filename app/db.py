"""SQLite storage via SQLAlchemy. One table is enough for the MVP."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import DateTime, Float, Integer, String, Text, create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from .config import settings

settings.data_dir.mkdir(parents=True, exist_ok=True)
settings.uploads_dir.mkdir(parents=True, exist_ok=True)

engine = create_engine(
    f"sqlite:///{settings.db_path}",
    connect_args={"check_same_thread": False},
)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Meeting(Base):
    __tablename__ = "meetings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    quality_mode: Mapped[str] = mapped_column(String(12), default="fast")
    audio_review: Mapped[int] = mapped_column(Integer, default=0)
    audio_profile: Mapped[str] = mapped_column(String(16), default="original")
    title: Mapped[str] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    # queued | transcribing | diarizing | summarizing | done | failed
    status: Mapped[str] = mapped_column(String(20), default="queued")
    progress: Mapped[float] = mapped_column(Float, default=0.0)  # 0..1 within current stage
    error: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Recording kind: meeting | class | interview | call | note
    kind: Mapped[str] = mapped_column(String(16), default="meeting")
    # Text of an attached document (slides, CV, agenda notes) used as context for the output
    context_doc: Mapped[str] = mapped_column(Text, default="")
    # Interview criteria, one per line
    criteria: Mapped[str] = mapped_column(Text, default="")
    # Public read-only link
    share_token: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    share_views: Mapped[int] = mapped_column(Integer, default=0)
    share_last_view: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    audio_deleted: Mapped[int] = mapped_column(Integer, default=0)
    # Ownership: the uploader, and optionally the team the recording belongs to
    owner_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    team_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(100), nullable=True, index=True)
    source: Mapped[str] = mapped_column(String(20), default="web")  # web | api | guest | extension

    # Inputs
    language: Mapped[str] = mapped_column(String(10), default="fa")  # fa | en | auto
    output_language: Mapped[str] = mapped_column(String(10), default="fa")
    agenda: Mapped[str] = mapped_column(Text, default="")
    attendees: Mapped[int] = mapped_column(Integer, default=0)
    num_speakers: Mapped[int] = mapped_column(Integer, default=0)  # 0 = unknown
    hourly_cost: Mapped[float] = mapped_column(Float, default=0.0)
    audio_path: Mapped[str] = mapped_column(String(500))
    original_filename: Mapped[str] = mapped_column(String(300), default="")

    # Outputs (JSON stored as text)
    duration: Mapped[float] = mapped_column(Float, default=0.0)
    detected_language: Mapped[str | None] = mapped_column(String(10), nullable=True)
    transcript_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    speaker_names_json: Mapped[str] = mapped_column(Text, default="{}")
    minutes_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    analytics_json: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Recurring meeting this belongs to (e.g. "Weekly product sync"); "" = standalone
    series: Mapped[str] = mapped_column(String(200), default="", index=True)
    # Result of checking previous meetings' open action items (list of dicts)
    followups_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Mattermost
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    post_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    # --- JSON helpers ---
    def _get(self, attr: str, default: Any) -> Any:
        raw = getattr(self, attr)
        return json.loads(raw) if raw else default

    @property
    def transcript(self) -> list[dict]:
        return self._get("transcript_json", [])

    @property
    def speaker_names(self) -> dict[str, str]:
        return self._get("speaker_names_json", {})

    @property
    def minutes(self) -> dict | None:
        return self._get("minutes_json", None)

    @property
    def analytics(self) -> dict | None:
        return self._get("analytics_json", None)

    @property
    def followups(self) -> list[dict]:
        return self._get("followups_json", [])


class Series(Base):
    """A recurring meeting. Holds per-series settings such as the Mattermost channel."""

    __tablename__ = "series"

    name: Mapped[str] = mapped_column(String(200), primary_key=True)
    mattermost_channel: Mapped[str] = mapped_column(String(200), default="")
    owner_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    invite_token: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)


class ActionItem(Base):
    """An action item extracted from a meeting, tracked until it is done or dropped."""

    __tablename__ = "action_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    meeting_id: Mapped[int] = mapped_column(Integer, index=True)
    series: Mapped[str] = mapped_column(String(200), default="", index=True)
    task: Mapped[str] = mapped_column(Text)
    owner: Mapped[str | None] = mapped_column(String(200), nullable=True)
    due: Mapped[str | None] = mapped_column(String(200), nullable=True)
    time: Mapped[str | None] = mapped_column(String(20), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="open")  # open | done | dropped
    status_note: Mapped[str] = mapped_column(Text, default="")
    closed_meeting_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    times_carried: Mapped[int] = mapped_column(Integer, default=0)  # meetings where it wasn't discussed
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class AppSetting(Base):
    """Workspace settings edited in the panel (glossary, retention, memory switch)."""

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")


class Memory(Base):
    """Facts the assistant keeps about people, projects and terms, shown and editable in the panel."""

    __tablename__ = "memory"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    text: Mapped[str] = mapped_column(Text)
    source_meeting_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    team_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(80), unique=True)
    display_name: Mapped[str] = mapped_column(String(200), default="")
    email: Mapped[str] = mapped_column(String(200), default="")
    password_hash: Mapped[str] = mapped_column(String(300))
    role: Mapped[str] = mapped_column(String(10), default="member")  # admin | member
    active: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class LoginSession(Base):
    __tablename__ = "login_sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Team(Base):
    __tablename__ = "teams"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    glossary: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class TeamMember(Base):
    __tablename__ = "team_members"

    team_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    role: Mapped[str] = mapped_column(String(10), default="member")  # admin | member


class SeriesMember(Base):
    __tablename__ = "series_members"

    series: Mapped[str] = mapped_column(String(200), primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ApiToken(Base):
    __tablename__ = "api_tokens"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    team_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # team token, made by a team admin
    name: Mapped[str] = mapped_column(String(100))
    prefix: Mapped[str] = mapped_column(String(16))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    scopes: Mapped[str] = mapped_column(Text, default="")
    daily_limit: Mapped[int] = mapped_column(Integer, default=0)  # 0 = no limit on consuming calls
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    used_day: Mapped[str] = mapped_column(String(10), default="")
    used_count: Mapped[int] = mapped_column(Integer, default=0)


class GuestLink(Base):
    __tablename__ = "guest_links"

    token: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    title: Mapped[str] = mapped_column(String(300), default="")
    kind: Mapped[str] = mapped_column(String(16), default="meeting")
    series: Mapped[str] = mapped_column(String(200), default="")
    team_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_uses: Mapped[int] = mapped_column(Integer, default=1)
    uses: Mapped[int] = mapped_column(Integer, default=0)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Webhook(Base):
    __tablename__ = "webhooks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    url: Mapped[str] = mapped_column(String(500))
    secret: Mapped[str] = mapped_column(String(80))
    events: Mapped[str] = mapped_column(String(200), default="meeting.done")
    active: Mapped[int] = mapped_column(Integer, default=1)
    last_status: Mapped[str] = mapped_column(String(200), default="")


class Event(Base):
    """Append-only feed of meeting state changes, for API polling and webhooks."""

    __tablename__ = "events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    meeting_id: Mapped[int] = mapped_column(Integer, index=True)
    type: Mapped[str] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class EmailLog(Base):
    __tablename__ = "email_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    meeting_id: Mapped[int] = mapped_column(Integer, index=True)
    user_id: Mapped[int] = mapped_column(Integer)
    digest: Mapped[str] = mapped_column(String(64), unique=True)  # one send per exact approved content
    recipients: Mapped[str] = mapped_column(Text)
    subject: Mapped[str] = mapped_column(String(300))
    status: Mapped[str] = mapped_column(String(20), default="sending")  # sending | sent | failed
    error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


SETTING_DEFAULTS = {
    "glossary": "",
    "memory_enabled": "1",
    "delete_audio_after_processing": "0",
    "retention_hours": "0",
}


def get_setting(key: str, default: str | None = None) -> str:
    with get_session() as s:
        row = s.get(AppSetting, key)
        if row is not None:
            return row.value
        return default if default is not None else SETTING_DEFAULTS.get(key, "")


def user_setting(key: str, user_id: int | None) -> str:
    """Per-user value (e.g. glossary:u3), falling back to the default."""
    if user_id is None:
        return SETTING_DEFAULTS.get(key, "")
    return get_setting(f"{key}:u{user_id}", SETTING_DEFAULTS.get(key, ""))


def set_setting(key: str, value: str) -> None:
    with get_session() as s:
        row = s.get(AppSetting, key) or AppSetting(key=key)
        row.value = value
        s.add(row)
        s.commit()


def memory_lines(limit: int = 60, user_id: int | None = None, team_id: int | None = None) -> list[str]:
    """Personal memory of the user plus the team's shared memory (both when given)."""
    from sqlalchemy import or_
    with get_session() as s:
        conds = []
        if user_id is not None:
            conds.append(Memory.user_id == user_id)
        if team_id is not None:
            conds.append(Memory.team_id == team_id)
        q = s.query(Memory)
        if conds:
            q = q.filter(or_(*conds))
        rows = q.order_by(Memory.id.desc()).limit(limit).all()
        return [r.text for r in rows]


def add_event(meeting_id: int, type_: str) -> None:
    with get_session() as s:
        s.add(Event(meeting_id=meeting_id, type=type_))
        s.commit()


def init_db() -> None:
    Base.metadata.create_all(engine)
    _migrate(engine)


def _migrate(engine) -> None:
    """Add columns introduced after a database was created (SQLite: ALTER TABLE ADD COLUMN).
    Keeps existing meetings when the app is upgraded."""
    insp = inspect(engine)
    for table in Base.metadata.sorted_tables:
        if not insp.has_table(table.name):
            continue
        existing = {c["name"] for c in insp.get_columns(table.name)}
        for col in table.columns:
            if col.name in existing:
                continue
            ddl_type = col.type.compile(engine.dialect)
            default = ""
            if col.default is not None and getattr(col.default, "is_scalar", False):
                val = col.default.arg
                default = f" DEFAULT {val!r}" if isinstance(val, str) else f" DEFAULT {val}"
            with engine.begin() as conn:
                conn.execute(text(f'ALTER TABLE "{table.name}" ADD COLUMN "{col.name}" {ddl_type}{default}'))


def get_session() -> Session:
    return SessionLocal()
