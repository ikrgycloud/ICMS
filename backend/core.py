# -*- coding: utf-8 -*-
"""
Shared runtime helpers used by both the authority API (main.py) and the domain
API (domain_api.py): DB session dependency, auth dependency, id generation,
hash-chained audit writer, notifications, and delegation lookup.

Kept in one place so both routers behave identically and the audit chain stays
single-writer-consistent.
"""
import uuid
import re
from datetime import datetime
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import desc, text

from database import SessionLocal, TENANT, SUPER_ADMIN_ROLE
from models import AuditLog, Notification, NotificationDelivery, Delegation, User
from authority import decode_token, audit_hash

# A named bearer scheme makes FastAPI expose one global "Authorize" control in
# Swagger UI.  The UI stores the token for every protected ICMS endpoint.
bearer_scheme = HTTPBearer(scheme_name="BearerAuth", auto_error=False)


def db():
    s = SessionLocal()
    try:
        yield s
    finally:
        s.close()


def auth(credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme)) -> dict:
    if not credentials or credentials.scheme.lower() != "bearer":
        raise HTTPException(401, "Missing token")
    try:
        ctx = decode_token(credentials.credentials)
        # A platform Super Admin may open one institute at a time. Their
        # identity remains in the management database, while the request data
        # session is routed to the selected institute database.
        from tenancy_context import database_id
        platform_workspace = bool(database_id.get() and ctx.get("office_n") == 28 and ctx.get("role") == SUPER_ADMIN_ROLE)
        if platform_workspace:
            from institutes import ControlSession
            session = ControlSession()
        else:
            session = SessionLocal()
        try:
            user = session.get(User, ctx.get("sub"))
            if (not user or user.tenant_id != ctx.get("tenant_id") or user.status != "active"
                    or (ctx.get("role") == SUPER_ADMIN_ROLE and user.role != SUPER_ADMIN_ROLE)):
                raise HTTPException(401, "Inactive or invalid user")
            # Role switching stays within the same office and scope. A transfer
            # or HOD replacement must invalidate previously issued authority.
            if user.office_n != ctx.get('office_n'):
                raise HTTPException(401, 'Authority changed; sign in again')
            # Selected-institute platform sessions use institute scope while
            # their identity remains global in the management database.
            if not platform_workspace and (
                    user.scope_level != ctx.get('scope_level')
                    or (user.scope_ref or '') != (ctx.get('scope_ref') or '')):
                raise HTTPException(401, 'Authority changed; sign in again')
        finally:
            session.close()
        return ctx
    except Exception:
        raise HTTPException(401, "Invalid or expired token")


def uid() -> str:
    return uuid.uuid4().hex[:12]


def write_audit(s, actor, actor_name, office_n, action, entity,
                prev_state="", new_state="", reason="", auth_level="mfa", commit=True):
    # All writers in a physical database share one chain. Lock before reading
    # its head, including when the table is empty. Row locks alone cannot lock
    # an absent first row or prevent two sessions reading the same head.
    connection = s.connection()
    if connection.dialect.name == 'postgresql':
        s.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': 1229147475})
    elif connection.dialect.name == 'sqlite':
        driver = connection.connection.driver_connection
        if not driver.in_transaction:
            connection.exec_driver_sql('BEGIN IMMEDIATE')
    last = s.query(AuditLog).order_by(desc(AuditLog.id)).first()
    prev = last.hash if last else "0" * 64
    rec = {"actor": actor, "action": action, "entity": entity, "new_state": new_state}
    h = audit_hash(prev, rec)
    row = AuditLog(tenant_id=TENANT, actor=actor, actor_name=actor_name, office_n=office_n,
                   action=action, entity=entity, prev_state=prev_state, new_state=new_state,
                   reason=reason, auth_level=auth_level, prev_hash=prev, hash=h)
    s.add(row)
    if commit:
        s.commit()
    else:
        s.flush()
    return row


def notify(s, user_id, title, body, severity="info"):
    from tenancy_context import database_id
    recipients = [user_id]
    # Legacy workflows address offices as user_4, user_7, etc. New institute
    # accounts have generated IDs, so resolve those office addresses locally.
    match = re.fullmatch(r"user_(\d+)", user_id or "")
    if database_id.get() and match and not s.get(User, user_id):
        recipients = [user.id for user in s.query(User).filter(
            User.tenant_id == TENANT, User.office_n == int(match.group(1)), User.status == "active").all()]
    for recipient in recipients:
        notification=Notification(id=uid(), tenant_id=TENANT, user_id=recipient, severity=severity,
                           title=title, body=body)
        s.add(notification)
        s.flush()
        s.add(NotificationDelivery(id=uid(), tenant_id=TENANT, notification_id=notification.id,
                                   channel="in_app", status="delivered", delivered_at=datetime.utcnow()))
    s.commit()


def active_delegation_for(s, user_id):
    now = datetime.utcnow()
    d = (s.query(Delegation)
         .filter(Delegation.to_user == user_id, Delegation.status == "active",
                 Delegation.start <= now, Delegation.end >= now)
         .order_by(desc(Delegation.created_at)).first())
    if not d:
        return None
    return {"status": d.status, "authority": d.authority, "limit": d.limit,
            "start": d.start.isoformat(), "end": d.end.isoformat()}
