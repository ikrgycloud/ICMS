"""One SMTP sender and a durable, database-local queue for transactional emails.

API transactions only enqueue mail. The worker claims and sends it after commit.
SMTP settings are server configuration; credentials never enter queue payloads.
"""
import logging
import os
import smtplib
import ssl
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from email.message import EmailMessage
from email.utils import parseaddr

from sqlalchemy import and_, or_, event, select, update
from sqlalchemy.orm import Session

from models import Notification, OutboundEmail, Person, User
from tenancy_context import institute_name

logger = logging.getLogger("icms.email")


def protect_email_body(body):
    """Protect initial credentials while durable delivery is pending."""
    import base64
    import hashlib
    from cryptography.fernet import Fernet
    from authority import _SECRET
    key = base64.urlsafe_b64encode(hashlib.sha256(_SECRET + b'/icms/onboarding-email/v1').digest())
    return 'encrypted-onboarding-v1:' + Fernet(key).encrypt(body.encode()).decode()


def readable_email_body(body):
    if not body.startswith('encrypted-onboarding-v1:'):
        return body
    import base64
    import hashlib
    from cryptography.fernet import Fernet
    from authority import _SECRET
    key = base64.urlsafe_b64encode(hashlib.sha256(_SECRET + b'/icms/onboarding-email/v1').digest())
    return Fernet(key).decrypt(body.split(':', 1)[1].encode()).decode()


def flag(name, default=False):
    return os.environ.get(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


def valid_address(address):
    address = (address or "").strip()
    if not address or any(char in address for char in "\r\n,;"):
        return False
    parsed = parseaddr(address)[1]
    return parsed == address and "@" in parsed and all(parsed.split("@", 1))


@dataclass(frozen=True)
class SMTPSettings:
    host: str
    port: int
    sender: str
    username: str
    password: str
    tls: bool
    implicit_ssl: bool
    enabled: bool

    @classmethod
    def current(cls):
        implicit_ssl = flag("SMTP_SSL")
        try:
            port = int(os.environ.get("SMTP_PORT") or ("465" if implicit_ssl else "587"))
        except ValueError:
            port = 0
        return cls(os.environ.get("SMTP_HOST", "").strip(), port,
                   (os.environ.get("SMTP_FROM") or os.environ.get("SMTP_USERNAME", "")).strip(),
                   os.environ.get("SMTP_USERNAME", ""), os.environ.get("SMTP_PASSWORD", ""),
                   flag("SMTP_TLS", True), implicit_ssl, flag("SMTP_ENABLED", True))

    @property
    def configured(self):
        return bool(self.host and 0 < self.port < 65536 and valid_address(parseaddr(self.sender)[1])
                    and (not self.username or self.password))


def workspace_url():
    return (os.environ.get("APP_PUBLIC_URL") or "").strip().rstrip("/")


def queue_email(session, *, tenant_id, recipient, subject, body, event_key, notification_id=None):
    """Enqueue in the caller's transaction; returning None means no valid address."""
    if not valid_address(recipient):
        return None
    pending = next((row for row in session.new if isinstance(row, OutboundEmail) and row.event_key == event_key), None)
    if pending:
        return pending
    with session.no_autoflush:
        existing = session.query(OutboundEmail).filter_by(event_key=event_key).first()
    if existing:
        return existing
    row = OutboundEmail(id=uuid.uuid4().hex, tenant_id=tenant_id, recipient=recipient.strip(),
                        subject=str(subject).replace("\r", " ").replace("\n", " ")[:250],
                        body=body, event_key=event_key, notification_id=notification_id)
    session.add(row)
    return row


@event.listens_for(Session, "before_flush")
def email_for_new_notifications(session, flush_context, instances):
    """Include existing workflow notifications, even callers that add ORM rows directly."""
    notifications = [row for row in session.new if isinstance(row, Notification)]
    if not notifications:
        return
    ids = {row.user_id for row in notifications}
    with session.no_autoflush:
        people = {user.id: (user, person) for user, person in session.query(User, Person).join(
            Person, Person.id == User.person_id).filter(User.id.in_(ids), User.status == "active").all()}
    for notification in notifications:
        if any(isinstance(row, OutboundEmail) and row.notification_id == notification.id for row in session.new):
            continue
        with session.no_autoflush:
            if session.query(OutboundEmail.id).filter_by(notification_id=notification.id).first():
                continue
        pair = people.get(notification.user_id)
        if not pair:
            continue
        user, person = pair
        if user.tenant_id != notification.tenant_id or person.tenant_id != notification.tenant_id:
            continue
        name = institute_name.get() or "ICMS"
        link = f"\n\nOpen your workspace: {workspace_url()}" if workspace_url() else ""
        queue_email(session, tenant_id=notification.tenant_id, recipient=person.email,
                    subject=f"{name}: {notification.title}",
                    body=f"Hello {person.name or user.username},\n\n{notification.body or notification.title}{link}\n\n{name}",
                    event_key=f"notification:{notification.id}", notification_id=notification.id)


def send_message(message, settings=None):
    """Shared sender for queued notifications and existing admissions/pass emails."""
    settings = settings or SMTPSettings.current()
    if not settings.enabled or not settings.configured:
        return False
    if "From" in message:
        message.replace_header("From", settings.sender)
    else:
        message["From"] = settings.sender
    context = ssl.create_default_context()
    if settings.implicit_ssl:
        connection = smtplib.SMTP_SSL(settings.host, settings.port, timeout=10, context=context)
    else:
        connection = smtplib.SMTP(settings.host, settings.port, timeout=10)
    with connection as smtp:
        if settings.tls and not settings.implicit_ssl:
            smtp.starttls(context=context)
        if settings.username:
            smtp.login(settings.username, settings.password)
        refused = smtp.send_message(message)
        if refused:
            raise smtplib.SMTPRecipientsRefused(refused)
    return True


def process_email_outbox(session, now=None, limit=20):
    settings = SMTPSettings.current()
    if not settings.enabled or not settings.configured:
        return {"sent": 0, "failed": 0, "configured": settings.configured, "enabled": settings.enabled}
    now = now or datetime.utcnow()
    maximum = 5
    session.execute(update(OutboundEmail).where(OutboundEmail.status == "sending",
                    OutboundEmail.locked_until <= now, OutboundEmail.attempts >= maximum)
                    .values(status="failed", lease_token=None, locked_until=None,
                            last_error="Delivery interrupted after the maximum attempts"))
    session.commit()
    eligible = or_(and_(OutboundEmail.status.in_(("queued", "retrying")), OutboundEmail.available_at <= now),
                   and_(OutboundEmail.status == "sending", OutboundEmail.locked_until <= now, OutboundEmail.attempts < maximum))
    identifiers = list(session.scalars(select(OutboundEmail.id).where(eligible)
                                      .order_by(OutboundEmail.created_at).limit(limit)))
    session.commit()
    sent = failed = 0
    for identifier in identifiers:
        lease = uuid.uuid4().hex
        changed = session.execute(update(OutboundEmail).where(OutboundEmail.id == identifier, eligible)
                                  .values(status="sending", lease_token=lease, locked_until=now + timedelta(minutes=2),
                                          attempts=OutboundEmail.attempts + 1)).rowcount
        session.commit()
        if not changed:
            continue
        row = session.get(OutboundEmail, identifier)
        message = EmailMessage()
        message["To"] = row.recipient
        message["Subject"] = row.subject
        message["Message-ID"] = f"<{row.id}@icms.local>"
        attempts = row.attempts
        session.commit()  # No database locks are held during SMTP communication.
        try:
            message.set_content(readable_email_body(row.body))
            if row.event_key.startswith('faculty-onboarding:'):
                import domain_models as D
                staff_id = row.event_key.split(':', 1)[1]
                document = session.query(D.FacultyDocument).filter_by(tenant_id=row.tenant_id, staff_id=staff_id, kind='generated_offer').one()
                message.add_attachment(document.content, maintype='application', subtype='pdf', filename=document.filename)
                session.commit()
            send_message(message, settings)
            values = {"status": "sent", "sent_at": datetime.utcnow(), "last_error": ""}
            if row.body.startswith('encrypted-onboarding-v1:'):
                values['body'] = 'Onboarding credentials delivered; confidential delivery payload removed.'
            sent += 1
        except Exception as exc:
            # SMTP errors can contain server/authentication details. Store only
            # the error type/code, never credentials, payloads or SMTP responses.
            code = getattr(exc, "smtp_code", None)
            error = f"{type(exc).__name__}" + (f" ({code})" if code else "")
            values = {"status": "failed" if attempts >= maximum else "retrying", "last_error": error,
                      "available_at": now + timedelta(seconds=min(3600, 60 * 2 ** (attempts - 1)))}
            logger.warning("email_delivery_failed email_id=%s error=%s", identifier, error)
            failed += 1
        session.execute(update(OutboundEmail).where(OutboundEmail.id == identifier, OutboundEmail.lease_token == lease)
                        .values(**values, lease_token=None, locked_until=None))
        session.commit()
    return {"sent": sent, "failed": failed, "configured": True, "enabled": True}
