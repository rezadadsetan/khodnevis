"""Webhooks (n8n and other tools) and approved email delivery."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import smtplib
import ssl
import threading
import time
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from urllib.parse import urlparse

import httpx

from . import db, docs
from .config import settings

log = logging.getLogger(__name__)

EVENTS = ("meeting.done", "meeting.failed")


# ---------- webhooks ----------
def check_webhook_url(url: str) -> None:
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname or u.username is not None or u.password is not None:
        raise ValueError("آدرس باید با http یا https شروع شود.")
    allowed = [h.strip().lower() for h in settings.webhook_allowed_hosts.split(",") if h.strip()]
    if not allowed or u.hostname.lower() not in allowed:
        raise ValueError("این میزبان در فهرست مجاز webhook نیست (WEBHOOK_ALLOWED_HOSTS).")


def payload(meeting_id: int, event: str) -> dict:
    with db.get_session() as s:
        m = s.get(db.Meeting, meeting_id)
        if m is None:
            return {"event": event, "meeting_id": meeting_id}
        return {
            "event": event, "meeting_id": m.id, "title": m.title, "kind": m.kind, "series": m.series,
            "status": m.status, "error": m.error, "created_at": m.created_at.isoformat(), "duration": m.duration,
            "url": f"{settings.app_base_url}/#/meeting/{m.id}",
            "minutes": m.minutes if event == "meeting.done" else None,
        }


def sign(secret: str, body: bytes, ts: str) -> str:
    return hmac.new(secret.encode(), ts.encode() + b"." + body, hashlib.sha256).hexdigest()


def _deliver(hook_id: int, url: str, secret: str, body: bytes) -> None:
    status = ""
    try:
        check_webhook_url(url)
    except ValueError:
        log.warning("Webhook %s blocked by destination policy", hook_id)
        return
    for attempt in range(3):
        ts = str(int(time.time()))
        try:
            r = httpx.post(url, content=body, timeout=10, headers={
                "Content-Type": "application/json", "X-Falgoosh-Timestamp": ts,
                "X-Falgoosh-Signature": "sha256=" + sign(secret, body, ts)})
            status = f"{r.status_code}"
            if r.status_code < 500:
                break
        except httpx.HTTPError as e:
            status = f"error: {type(e).__name__}"
        time.sleep(2 ** attempt)
    with db.get_session() as s:
        h = s.get(db.Webhook, hook_id)
        if h is not None:
            h.last_status = status[:200]
            s.commit()


def fire_webhooks(meeting_id: int, event: str) -> None:
    with db.get_session() as s:
        m = s.get(db.Meeting, meeting_id)
        if m is None or m.owner_id is None:
            return
        hooks = [(h.id, h.url, h.secret) for h in s.query(db.Webhook).filter(
            db.Webhook.user_id == m.owner_id, db.Webhook.active == 1) if event in h.events.split(",")]
    if not hooks:
        return
    body = json.dumps(payload(meeting_id, event), ensure_ascii=False).encode()
    for hook in hooks:
        threading.Thread(target=_deliver, args=(*hook, body), daemon=True).start()


# ---------- email ----------
def email_enabled() -> bool:
    return bool(settings.smtp_host and settings.smtp_from)


def draft(m: db.Meeting, include_transcript: bool = False) -> dict:
    """Default: summary and actions only. The person edits recipients, subject and text before approving."""
    paras = docs.meeting_paragraphs(m, include_transcript)
    lines = []
    for style, text in paras[1:]:
        if style == "h":
            lines += ["", text]
        elif style == "li":
            lines.append("• " + text)
        else:
            lines.append(text)
    return {"subject": f"خلاصهٔ {docs.KIND_LABEL.get(m.kind or 'meeting', 'جلسه')}: {m.title}",
            "body": "\n".join(lines).strip() + f"\n\n— فال‌گوش\n{settings.app_base_url}/#/meeting/{m.id}"}


def digest(meeting_id: int, recipients: list[str], subject: str, body: str, attach_docx: bool) -> str:
    """Approval is bound to this exact content: any change gives a different digest."""
    data = json.dumps([meeting_id, sorted(r.lower() for r in recipients), subject, body, attach_docx], ensure_ascii=False)
    return hashlib.sha256(data.encode()).hexdigest()


def send(recipients: list[str], subject: str, body: str, attachment: tuple[str, bytes] | None = None) -> None:
    msg = EmailMessage()
    msg["From"] = formataddr(("فال‌گوش", settings.smtp_from))
    msg["To"] = ", ".join(recipients)
    msg["Subject"] = subject
    msg["Message-ID"] = make_msgid(domain=settings.smtp_from.split("@")[-1] or None)
    msg.set_content(body)
    if attachment:
        msg.add_attachment(attachment[1], maintype="application",
                           subtype="vnd.openxmlformats-officedocument.wordprocessingml.document", filename=attachment[0])
    ctx = ssl.create_default_context()
    if settings.smtp_security not in {"ssl", "starttls", "none"}:
        raise ValueError("Invalid SMTP_SECURITY setting")
    if settings.smtp_security == "none" and settings.smtp_user:
        raise ValueError("SMTP credentials require TLS")
    if settings.smtp_security == "ssl":
        server = smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, context=ctx, timeout=30)
    else:
        server = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=30)
        if settings.smtp_security == "starttls":
            server.starttls(context=ctx)
    with server:
        if settings.smtp_user:
            server.login(settings.smtp_user, settings.smtp_password)
        server.send_message(msg)
