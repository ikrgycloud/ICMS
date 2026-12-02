# -*- coding: utf-8 -*-
"""
ICMS API — Integrated College/University Management System.
Single consolidated service exposing the Identity & Authority plane and every
office/domain as a thin consumer of the same authorize() gate (Document §5, §7, §12).

Runs as a modular monolith with clean domain seams (Document §5 recommendation).
Every mutating endpoint calls authorize(actor, action, resource, context) then
emits one hash-chained audit event.
"""
import os
import sys
import uuid
import time
import re
import json
import logging
from dotenv import load_dotenv
load_dotenv()
from datetime import datetime, timedelta, timezone

from fastapi import FastAPI, HTTPException, Depends, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel
from sqlalchemy import desc, func, or_

import authority as A
from authority import (issue_token, decode_token, pwhash, audit_hash, authorize,
                       Decision, ALLOW, DENY, ESCALATE, RECOMMEND_OUT, VERBS,
                       NOT_ALLOWED)
import matrices as M
from matrices import (APPROVAL_MATRIX, WF_VALID, WF_STATES, approval_limit_for,
                      APPROVAL_LIMITS, rbac_for, scope_for)
from database import (SessionLocal, seed, CATALOG, OFFICES, LEVELS, office,
                      DEMO_USERNAMES, TENANT, slug, ensure_versioned_migrations,
                      demo_data_enabled, ensure_super_admin_identity, SUPER_ADMIN_ROLE)
from models import (User, Person, Role, RolePermission, Delegation, WorkflowInstance,
                    WorkflowProfile, Approval, Notification, AuditLog, ApprovalLimit,
                    DelegationPolicy, DelegationProfile, DelegationOption,
                    DelegationContext, UserRole)

from domain_api import router as domain_router
from student_sections_api import router as student_sections_router
from governance_api import router as governance_router
from faculty_api import router as faculty_router, decide_attendance_correction_request
from faculty_portal_api import router as faculty_portal_router
from admissions_api import router as admissions_router
from portal_api import router as portal_router
from integrations_api import router as integrations_router
from sms_api import router as sms_router
from frontdesk_api import router as frontdesk_router, seed_frontdesk
from administration_api import router as administration_router
from campus_facilities_api import router as campus_facilities_router
from excel_import_api import router as excel_import_router
from staff_attendance_api import router as staff_attendance_router
from monthly_timetable_api import router as monthly_timetable_router
from admin_marks_api import router as admin_marks_router
from admin_reports_api import router as admin_reports_router
from specialist_api import router as specialist_router
from domain_seed import seed_domain
import frontdesk_models  # register Front Office tables before create_all
from institutes import router as institutes_router, ensure_registry, ControlSession, institute_engine
from campus_api import router as campus_router
from institute_models import Institute
from institute_middleware import InstituteDatabaseMiddleware
from tenancy_context import database_id, institute_name
from authority import verify_password

import domain_models as D

# Use the same named security scheme as modular routers. Swagger UI now has a
# single Authorize action which applies the bearer token to protected APIs.
bearer_scheme = HTTPBearer(scheme_name="BearerAuth", auto_error=False)

app = FastAPI(title="ICMS — Integrated College/University Management System",
              version="1.0")
_environment = os.environ.get("ICMS_ENVIRONMENT", "development").lower()
request_logger = logging.getLogger("icms.request")
slow_request_ms = int(os.environ.get("SLOW_REQUEST_MS", "1000"))
_cors_origins = [origin.strip() for origin in os.environ.get("CORS_ALLOW_ORIGINS", "").split(",") if origin.strip()]
if _environment in {"production", "prod"} and not _cors_origins:
    raise RuntimeError("CORS_ALLOW_ORIGINS must be configured in production")
app.add_middleware(CORSMiddleware, allow_origins=_cors_origins or ["http://localhost:5173", "http://localhost:8080"], allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
                   allow_headers=["Authorization", "Content-Type"])

@app.middleware("http")
async def security_headers(request: Request, call_next):
    started_at = time.perf_counter()
    request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex
    response = await call_next(request)
    elapsed_ms = round((time.perf_counter() - started_at) * 1000, 1)
    response.headers.setdefault("X-Request-ID", request_id)
    response.headers.setdefault("Server-Timing", f"app;dur={elapsed_ms}")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    if _environment in {"production", "prod"}:
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    log = request_logger.warning if elapsed_ms >= slow_request_ms else request_logger.info
    log("request_complete request_id=%s method=%s path=%s status=%s duration_ms=%s",
        request_id, request.method, request.url.path, response.status_code, elapsed_ms)
    return response

# Defense-in-depth for routes that expose Dean academic governance.  This is
# intentionally server-side so hidden frontend routes cannot be replayed.
GOVERNANCE_PATHS = ("/api/academics/timetable/readiness", "/api/academics/quality/",
                    "/api/academics/committees", "/api/academics/outcomes",
                    "/api/academics/plans", "/api/academics/allocation/proposals",
                    "/api/programs/proposals", "/api/curriculum/proposals",
                    "/api/academic-calendar/proposals", "/api/academic-governance")
# These are the only offices allowed to access academic governance.
# Keep this transport-level guard aligned with domain_api's authorization
# policy; otherwise an authorized source office can see a form but every
# mutation is rejected before its endpoint executes.
GOVERNANCE_ROUTE_OFFICES = {6, 10, 17, 41}


@app.middleware("http")
async def governance_route_guard(request: Request, call_next):
    if request.url.path.startswith(GOVERNANCE_PATHS):
        auth_header = request.headers.get("authorization", "")
        try:
            token = auth_header.split(" ", 1)[1]
            actor = decode_token(token)
            is_scoped_superadmin = (actor.get("office_n") == 28 and actor.get("role") == SUPER_ADMIN_ROLE
                                    and bool(actor.get("database_id")))
            if actor.get("office_n") not in GOVERNANCE_ROUTE_OFFICES and not is_scoped_superadmin:
                return JSONResponse({"detail": "Academic governance access denied"}, status_code=403)
        except Exception:
            return JSONResponse({"detail": "Missing or invalid token"}, status_code=401)
    return await call_next(request)
app.include_router(domain_router)
app.include_router(student_sections_router)
app.include_router(governance_router)
app.include_router(faculty_router)
app.include_router(faculty_portal_router)
app.include_router(admissions_router)
app.include_router(portal_router)
app.include_router(integrations_router)
app.include_router(sms_router)
app.include_router(frontdesk_router)
app.include_router(administration_router)
app.include_router(campus_facilities_router)
app.include_router(excel_import_router)
app.include_router(staff_attendance_router)
app.include_router(monthly_timetable_router)
app.include_router(admin_marks_router)
app.include_router(admin_reports_router)
app.include_router(specialist_router)
app.include_router(institutes_router)
app.include_router(campus_router)
# Added last so routing wraps all existing middleware and dependency execution.
app.add_middleware(InstituteDatabaseMiddleware)


@app.on_event("startup")
def _startup():
    for _ in range(30):
        try:
            ensure_registry()
            _ensure_payment_status_columns()
            # The identity seed is small and required by authentication, so it
            # remains part of startup.  The domain seed can update thousands of
            # development rows and previously kept Uvicorn in its startup state
            # for several minutes.  During that time nginx had no usable
            # upstream and returned 502 for every /api request.
            if demo_data_enabled():
                # Apply ordered schema migrations before seed calls
                # Base.metadata.create_all(). In particular, student_sections
                # references campus_building_rooms created by v0076.
                ensure_versioned_migrations()
                print("seed:", seed(), flush=True)
                _seed_domain_after_startup()
            else:
                # Production tenants are provisioned through controlled admin
                # workflows/migrations.  Never create identities or academic
                # operational records as a side effect of starting the API.
                ensure_versioned_migrations()
                print("production startup: demo operational seeding disabled", flush=True)
            ensure_super_admin_identity()
            # Existing institutes receive the same schema upgrades at restart.
            from migrations.runner import upgrade
            with ControlSession() as registry:
                for institute in registry.query(Institute).filter_by(status="active").all():
                    from models import Base
                    try:
                        Base.metadata.create_all(institute_engine(institute))
                        upgrade(institute_engine(institute))
                    except Exception:
                        logging.getLogger("icms.institutes").exception("Institute schema upgrade failed: %s", institute.id)
                        institute.status = "failed"
                        registry.commit()
            return
        except Exception as e:
            print("waiting for db...", e, flush=True)
            time.sleep(2)


def _seed_domain_after_startup():
    """Finish idempotent development-data setup without blocking API readiness."""
    try:
        print("domain:", seed_domain(), flush=True)
        frontdesk_session = SessionLocal()
        try:
            seed_frontdesk(frontdesk_session)
        finally:
            frontdesk_session.close()
        _reconcile_fee_structure_approvals()
    except Exception as exc:
        # Keep the API available when optional demo data cannot be refreshed;
        # the concrete failure still remains visible in container logs.
        print("domain seed failed:", exc, flush=True)


def _academic_sla_worker():
    """Mark overdue academic work and notify escalation authority."""
    while True:
        session = SessionLocal()
        try:
            now = datetime.utcnow()
            proposals = session.query(D.AcademicProposal).filter(D.AcademicProposal.due_at != None, D.AcademicProposal.due_at < now, D.AcademicProposal.state.in_(("SUBMITTED", "RESUBMITTED", "UNDER_REVIEW")), D.AcademicProposal.escalated_to_office_n == None).all()
            for row in proposals:
                row.escalated_to_office_n = 5
                session.add(Notification(id=uuid.uuid4().hex[:12], tenant_id=TENANT, user_id="user_5", severity="critical", title="Academic proposal overdue", body=row.title))
            reviews = session.query(D.AcademicQualityReview).filter(D.AcademicQualityReview.due_at != None, D.AcademicQualityReview.due_at < now, D.AcademicQualityReview.state.in_(("OPEN", "ACTION_ASSIGNED"))).all()
            for row in reviews: row.state = "OVERDUE"; row.updated_at = now
            actions = session.query(D.CorrectiveAction).filter(D.CorrectiveAction.deadline != None, D.CorrectiveAction.deadline < now, D.CorrectiveAction.state == "OPEN").all()
            for row in actions:
                row.state = "OVERDUE"
                session.add(Notification(id=uuid.uuid4().hex[:12], tenant_id=TENANT, user_id=row.owner_id, severity="critical", title="Corrective action overdue", body=row.title))
            if proposals or reviews or actions: session.commit()
        except Exception as exc:
            session.rollback(); print("academic SLA worker failed:", exc, flush=True)
        finally: session.close()
        time.sleep(60)


def _reconcile_fee_structure_approvals():
    """Complete requests approved by the Principal under the former 3-step chain."""
    # FeeStructure belongs to the optional domain model set. Older databases
    # can start normally without the reconciliation step.
    if not hasattr(D, "FeeStructure"):
        return
    s = SessionLocal()
    try:
        rows = (s.query(D.FeeStructure, WorkflowInstance)
                .join(WorkflowInstance, D.FeeStructure.workflow_id == WorkflowInstance.id)
                .filter(WorkflowInstance.process_key == "fee_structure",
                        WorkflowInstance.state.in_(("under_review", "reviewed")),
                        WorkflowInstance.current_stage >= 2)
                .all())
        for structure, workflow in rows:
            workflow.state = "approved"
            structure.status = "APPROVED"
            workflow.updated_at = structure.updated_at = datetime.utcnow()
            notify(s, workflow.initiator_id, "Fee structure approved",
                   f"{workflow.title} is approved and ready to publish.", severity="info")
        if rows:
            s.commit()
            print(f"reconciled {len(rows)} fee structure approval(s)")
    finally:
        s.close()

def _ensure_payment_status_columns():
    """Small forward-compatible migration for offline instrument clearance."""
    from sqlalchemy import inspect, text
    s = SessionLocal()
    try:
        inspector = inspect(s.bind)
        if not inspector.has_table("payments"):
            return
        columns = {c["name"] for c in inspect(s.bind).get_columns("payments")}
        for name, ddl in (("status", "VARCHAR DEFAULT 'success'"), ("cleared_at", "TIMESTAMP"), ("cleared_by", "VARCHAR DEFAULT ''")):
            if name not in columns:
                s.execute(text(f"ALTER TABLE payments ADD COLUMN {name} {ddl}"))
        existing = {column["name"] for column in inspector.get_columns("payments")}
        additions = {
            "status": "VARCHAR DEFAULT 'success'",
            "cleared_at": "TIMESTAMP",
            "cleared_by": "VARCHAR DEFAULT ''",
        }
        for column_name, ddl in additions.items():
            if column_name not in existing:
                s.execute(text(f"ALTER TABLE payments ADD COLUMN {column_name} {ddl}"))
        s.execute(text("UPDATE payments SET status = 'success' WHERE status IS NULL"))
        s.commit()
    finally:
        s.close()


def db():
    s = SessionLocal()
    try:
        yield s
    finally:
        s.close()


def auth(credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme)) -> dict:
    from core import auth as checked_auth
    return checked_auth(credentials)


def non_front_office(ctx=Depends(auth)) -> dict:
    """Protect shared legacy screens removed only from Front Office (office 35)."""
    if ctx["office_n"] == 35:
        raise HTTPException(403, "This generic module is not available to Front Office")
    return ctx


FRONT_OFFICE_REMOVED_RESOURCES = {
    "students", "calendar", "academic_calendar", "academic-calendar",
    "workflows", "delegation", "delegations", "matrices", "directory",
    "audit", "dashboard", "overview",
}


def uid() -> str:
    return uuid.uuid4().hex[:12]


# --------------------------------------------------------------------------- #
#  Audit (hash-chained, append-only)                                          #
# --------------------------------------------------------------------------- #
def write_audit(s, actor, actor_name, office_n, action, entity,
                prev_state="", new_state="", reason="", auth_level="mfa"):
    from core import write_audit as append_audit
    return append_audit(s, actor, actor_name, office_n, action, entity,
                        prev_state, new_state, reason, auth_level)


def notify(s, user_id, title, body, severity="info"):
    from core import notify as deliver_notification
    return deliver_notification(s, user_id, title, body, severity)


def rbac_authority(s, office_n, level, verb) -> str:
    return rbac_for(office_n, level, verb)


def _utc_now():
    return datetime.now(timezone.utc)


def _ensure_utc(dt_value):
    if dt_value is None:
        return None
    return dt_value if getattr(dt_value, "tzinfo", None) else dt_value.replace(tzinfo=timezone.utc)


def _format_date_short(dt_value):
    stamp = _ensure_utc(dt_value)
    return stamp.strftime("%d %b %Y") if stamp else ""


def _delegation_profile_policy(s, d):
    profile = s.query(DelegationProfile).filter(DelegationProfile.delegation_id == d.id).first()
    policy = None
    if profile and profile.policy_key:
        policy = (s.query(DelegationPolicy)
                  .filter(DelegationPolicy.policy_key == profile.policy_key)
                  .first())
    return profile, policy


def _delegation_context_for(s, delegation_id: str):
    return (s.query(DelegationContext)
            .filter(DelegationContext.delegation_id == delegation_id)
            .first())


def _delegation_options(s, group_key: str):
    return (s.query(DelegationOption)
            .filter(DelegationOption.group_key == group_key,
                    DelegationOption.active == True)
            .order_by(DelegationOption.sort_order, DelegationOption.label).all())


def _delegation_option_payload(row):
    return {
        "key": row.option_key,
        "label": row.label,
        "description": row.description or "",
    }


def _delegation_option_map(s, group_key: str):
    return {row.option_key: row for row in _delegation_options(s, group_key)}


def _delegation_option_by_description(s, group_key: str, description: str):
    clean = (description or "").strip()
    if not clean:
        return None
    rows = _delegation_options(s, group_key)
    for row in rows:
        if (row.description or "").strip() == clean:
            return row
    return None


def _ensure_delegation_option(s, group_key: str, label: str, description: str = "",
                              sort_order: int | None = None):
    clean_label = (label or "").strip()
    if not clean_label:
        return None
    option_key = slug(clean_label)
    next_sort = (s.query(func.max(DelegationOption.sort_order))
                 .filter(DelegationOption.group_key == group_key)
                 .scalar() or 0) + 1
    row = (s.query(DelegationOption)
           .filter(DelegationOption.group_key == group_key,
                   DelegationOption.option_key == option_key)
           .first())
    if not row:
        row = DelegationOption(
            id=uid(),
            tenant_id=TENANT,
            group_key=group_key,
            option_key=option_key,
            label=clean_label,
        )
        s.add(row)
    row.tenant_id = TENANT
    row.group_key = group_key
    row.option_key = option_key
    row.label = clean_label
    row.description = (description or "").strip()
    row.active = True
    row.sort_order = sort_order if sort_order is not None else (row.sort_order or next_sort)
    row.updated_at = datetime.utcnow()
    s.flush()
    return row


def _delegation_policy_key(s, policy_type: str, subject: str):
    base = slug(f"{policy_type}_{subject}") or "delegation"
    policy_key = base
    suffix = 2
    while (s.query(DelegationPolicy)
           .filter(DelegationPolicy.policy_key == policy_key).first()):
        policy_key = f"{base}_{suffix}"
        suffix += 1
    return policy_key


def _delegation_action_for_access(access_key: str):
    raw = (access_key or "").strip().lower()
    if not raw or raw == "*":
        return "*"
    return raw.split(":", 1)[0]


def _delegation_icon_for_type(policy_type: str):
    key = slug(policy_type or "")
    if any(token in key for token in ("finance", "budget", "fund", "scholar")):
        return "finance"
    if any(token in key for token in ("academic", "curriculum", "exam", "faculty")):
        return "academy"
    if any(token in key for token in ("research", "grant")):
        return "science"
    if any(token in key for token in ("human", "people", "hr", "recruit")):
        return "people"
    if any(token in key for token in ("admin", "operation", "infrastructure")):
        return "operations"
    return "shield"


def _resolve_delegation_policy_type(s, option_key: str, new_label: str = ""):
    if option_key and option_key != "__new__":
        row = (s.query(DelegationOption)
               .filter(DelegationOption.group_key == "policy_type",
                       DelegationOption.option_key == option_key,
                       DelegationOption.active == True).first())
        if row:
            return row
    if (new_label or "").strip():
        existing = (s.query(DelegationOption)
                    .filter(DelegationOption.group_key == "policy_type",
                            func.lower(DelegationOption.label) == (new_label or "").strip().lower())
                    .first())
        if existing:
            return existing
        return _ensure_delegation_option(s, "policy_type", new_label)
    return None


def _delegation_status_key(d, now=None):
    now = now or _utc_now()
    start = _ensure_utc(d.start)
    end = _ensure_utc(d.end)
    raw = str(d.status or "active").lower()
    if raw == "revoked":
        return "revoked"
    if end and end < now:
        return "expired"
    if start and start > now:
        return "scheduled"
    if end and end <= now + timedelta(days=30):
        return "expiring_soon"
    return "active"


def _delegation_status_meta(status_key: str):
    mapping = {
        "active": {"key": "active", "label": "Active", "tone": "green"},
        "expiring_soon": {"key": "expiring_soon", "label": "Expiring Soon", "tone": "amber"},
        "expired": {"key": "expired", "label": "Expired", "tone": "slate"},
        "revoked": {"key": "revoked", "label": "Revoked", "tone": "red"},
        "scheduled": {"key": "scheduled", "label": "Scheduled", "tone": "blue"},
    }
    return mapping.get(status_key, {"key": status_key, "label": status_key.replace("_", " ").title(), "tone": "slate"})


def _delegation_reference_code(s, policy_type: str):
    clean = "".join(ch for ch in (policy_type or "DEL").upper() if ch.isalpha())[:3] or "DEL"
    year = datetime.utcnow().year
    prefix = f"{clean}-POL-{year}-"
    count = (s.query(DelegationProfile)
             .filter(DelegationProfile.reference_code.like(f"{prefix}%"))
             .count()) + 1
    return f"{prefix}{count:02d}"


def _delegation_payload(s, d):
    profile, policy = _delegation_profile_policy(s, d)
    context = _delegation_context_for(s, d.id)
    grantor = s.query(User).get(d.from_user)
    recipient = s.query(User).get(d.to_user)
    grantor_person = s.query(Person).get(grantor.person_id) if grantor else None
    recipient_person = s.query(Person).get(recipient.person_id) if recipient else None
    recipient_office = office(recipient.office_n) if recipient else {}
    status_key = _delegation_status_key(d)
    status_meta = _delegation_status_meta(status_key)
    start = _ensure_utc(d.start)
    end = _ensure_utc(d.end)
    expiring_in_days = max((end.date() - _utc_now().date()).days, 0) if end and status_key == "expiring_soon" else None
    access_label = ""
    if context and context.access_label:
        access_label = context.access_label
    elif policy and policy.authority:
        access_opt = (s.query(DelegationOption)
                      .filter(DelegationOption.group_key == "delegation_access",
                              DelegationOption.option_key == policy.authority,
                              DelegationOption.active == True).first())
        access_label = access_opt.label if access_opt else policy.authority
    scope_label = ""
    if context and context.scope_label:
        scope_label = context.scope_label
    elif policy and policy.resource_scope:
        scope_opt = _delegation_option_by_description(s, "delegation_scope", policy.resource_scope)
        scope_label = scope_opt.label if scope_opt else policy.resource_scope
    review_frequency_label = ""
    if context and context.review_frequency_label:
        review_frequency_label = context.review_frequency_label
    description = context.policy_description if context and context.policy_description else ""
    notes = context.notes if context and context.notes else (d.reason or "")
    attachment = None
    if context and context.attachment_name:
        attachment = {
            "name": context.attachment_name,
            "mime_type": context.attachment_mime_type or "",
            "size": context.attachment_size,
            "data_b64": context.attachment_data or "",
        }

    return {
        "id": d.id,
        "from_user_id": d.from_user,
        "from": grantor.username if grantor else d.from_user,
        "from_name": grantor_person.name if grantor_person else (grantor.role if grantor else d.from_user),
        "to_user_id": d.to_user,
        "to": recipient.username if recipient else d.to_user,
        "to_name": recipient_person.name if recipient_person else (recipient.role if recipient else d.to_user),
        "to_role": recipient.role if recipient else "",
        "to_office_n": recipient.office_n if recipient else None,
        "to_office": recipient_office.get("name", ""),
        "authority": d.authority,
        "authority_label": access_label or (policy.authority if policy and policy.authority else (d.authority or "*")),
        "action": policy.action if policy and policy.action else (d.authority or "approve"),
        "resource_scope": policy.resource_scope if policy and policy.resource_scope else "*",
        "resource_scope_label": scope_label or (policy.resource_scope if policy and policy.resource_scope else "*"),
        "policy_key": profile.policy_key if profile else "",
        "policy_type": profile.policy_type if profile else (policy.policy_type if policy else "General"),
        "subject": profile.subject if profile else (policy.subject if policy else "Delegated authority"),
        "reference_code": profile.reference_code if profile else "",
        "delegated_to_type": profile.delegated_to_type if profile else (policy.delegated_to_type_default if policy else "Individual"),
        "icon": policy.icon if policy and policy.icon else "shield",
        "limit": d.limit,
        "status": d.status,
        "status_meta": status_meta,
        "start": start.isoformat() if start else "",
        "end": end.isoformat() if end else "",
        "window_label": f"{_format_date_short(start)} to {_format_date_short(end)}",
        "reason": d.reason,
        "description": description,
        "notes": notes,
        "scope_key": context.scope_key if context else "",
        "review_frequency_key": context.review_frequency_key if context else "",
        "review_frequency_label": review_frequency_label,
        "access_key": context.access_key if context and context.access_key else (policy.authority if policy else d.authority),
        "attachment": attachment,
        "active": status_key in ("active", "expiring_soon"),
        "expiring_in_days": expiring_in_days,
    }


def active_delegations_for(s, user_id):
    rows = (s.query(Delegation)
            .filter(Delegation.to_user == user_id)
            .order_by(desc(Delegation.created_at)).all())
    return [payload for payload in (_delegation_payload(s, row) for row in rows)
            if payload["status_meta"]["key"] in ("active", "expiring_soon")]


def active_delegation_for(s, user_id):
    active = active_delegations_for(s, user_id)
    return active[0] if active else None


def _delegation_matches_action(action: str, resource: str, amount: float | None,
                               payloads: list[dict], scope_level: str = "individual"):
    decision = authorize(
        ctx={"sub": "delegated", "scope_level": scope_level},
        action=action,
        resource=resource,
        rbac_authority=A.NOT_ALLOWED,
        amount=amount,
        active_delegation=payloads,
        target_scope_level=scope_level,
    )
    return decision.outcome in (ALLOW, ESCALATE, RECOMMEND_OUT)


def _delegation_matches_workflow(payloads: list[dict], wf, scope_level: str = "individual"):
    resource = f"workflow:{wf.process_key}"
    for action in ("approve", "review", "reject", "escalate"):
        if _delegation_matches_action(action, resource, wf.amount, payloads, scope_level):
            return True
    return False


def _delegation_targets_for_workflow(s, wf):
    targets = []
    active_rows = (s.query(Delegation)
                   .filter(Delegation.status == "active")
                   .order_by(desc(Delegation.created_at)).all())
    for row in active_rows:
        payload = _delegation_payload(s, row)
        if not payload["active"]:
            continue
        recipient = s.query(User).get(row.to_user)
        if recipient and _delegation_matches_workflow([payload], wf, recipient.scope_level):
            targets.append(recipient)
    return targets


def _delegation_recipient_options(s):
    rows = (s.query(User)
            .filter(User.username.in_(list(DEMO_USERNAMES.values())))
            .order_by(User.office_n).all())
    options = []
    for row in rows:
        if row.office_n == 1:
            continue
        person = s.query(Person).get(row.person_id)
        office_meta = office(row.office_n)
        options.append({
            "id": row.id,
            "username": row.username,
            "label": person.name if person and person.name else row.role,
            "description": f"{office_meta.get('name', 'Office')} · {row.username}",
            "office_n": row.office_n,
            "office": office_meta.get("name", ""),
            "role": row.role,
            "delegated_to_type": "Office" if row.office_n <= 10 else "Individual",
        })
    return options


# --------------------------------------------------------------------------- #
#  Auth pipeline (Document §7 steps 1-6)                                       #
# --------------------------------------------------------------------------- #
class LoginIn(BaseModel):
    username: str
    password: str
    demo_context: str | None = None
    institute_code: str | None = None


def _ensure_roll_number_student_login(s, requested_username, student):
    """Recover and bind a roll-number student alias when older databases missed it."""
    if not student:
        return None

    # An alias must never rename or reactivate a real institute account.
    if database_id.get() is not None or not demo_data_enabled():
        return s.get(User, student.user_id) if student.user_id else None

    user = s.query(User).filter(func.lower(User.username) == requested_username).first()
    if not user and student.user_id:
        user = s.get(User, student.user_id)
        if user and user.username and user.username.lower() == "student":
            user = None

    if not user:
        person_id = f"person_student_{requested_username}"
        person = s.get(Person, person_id)
        if not person:
            person = Person(
                id=person_id,
                tenant_id=student.tenant_id or TENANT,
                name=student.name or requested_username,
                email=student.email or f"{requested_username}@icms.edu",
                contact="",
            )
            s.add(person)
            s.flush()

        user = User(
            id=f"user_student_{requested_username}",
            tenant_id=student.tenant_id or TENANT,
            person_id=person_id,
            username=requested_username,
            password_hash=pwhash("demo123"),
            status="active",
            mfa_enabled=False,
            office_n=36,
            role="Student",
            scope_level="individual",
            scope_ref=student.id,
        )
        s.add(user)
        s.flush()

    user.username = requested_username
    user.office_n = 36
    user.role = "Student"
    user.scope_level = "individual"
    user.scope_ref = student.id
    user.status = "active"
    if user.password_hash == "seed":
        user.password_hash = pwhash("demo123")

    for bound in s.query(D.Student).filter(D.Student.user_id == user.id).all():
        if bound.id != student.id:
            bound.user_id = None

    student.user_id = user.id

    student_role = s.get(Role, "role_36_0")
    if student_role:
        link_id = f"ur_student_{student.id}"
        if not s.get(UserRole, link_id):
            s.add(UserRole(
                id=link_id,
                user_id=user.id,
                role_id=student_role.id,
                org_scope_id=student.id,
            ))

    s.flush()
    return user


@app.post("/api/auth/login")
def login(body: LoginIn, s=Depends(db)):
    # IDs and email-style usernames should be convenient to type.
    # Preserve the typed username, but allow aliases such as
    # "professor" -> "aarav_kulkarni".

    requested_username = (body.username or "").strip().lower()

    # Login alias
    login_username = (
        "aarav_kulkarni"
        if requested_username == "professor" and database_id.get() is None and demo_data_enabled()
        else requested_username
    )

    normalized_username = login_username

    if normalized_username:
        normalized_username = normalized_username.replace("-", "_").replace(" ", "_")
        normalized_username = re.sub(r"[^a-z0-9_]", "_", normalized_username)
        normalized_username = re.sub(r"_+", "_", normalized_username).strip("_")

    # Search using actual database username
    u = s.query(User).filter(
        func.lower(User.username) == login_username
    ).first()

    if not u and normalized_username and normalized_username != login_username:
        u = s.query(User).filter(
            func.lower(User.username) == normalized_username
        ).first()

    if not u and normalized_username:
        compact_username = normalized_username.replace("_", "")
        u = s.query(User).filter(
            func.replace(func.lower(User.username), "_", "") == compact_username
        ).first()

    # Student demo fallback
    if not u and requested_username == "student":
        u = s.query(User).filter(
            func.lower(User.username) == "25ece072"
        ).first()

    # Roll-number student login
    if not u and requested_username != "student":
        student = s.query(D.Student).filter(
            func.lower(D.Student.roll_no) == requested_username
        ).first()

        u = _ensure_roll_number_student_login(
            s,
            requested_username,
            student
        )

    # Password verification
    if not u or u.status != "active" or not verify_password(body.password, u.password_hash):
        raise HTTPException(401, "Invalid credentials")

    # Repair older admission accounts that were created without their student scope.
    if u.office_n == 36 and not u.scope_ref:
        linked_student = s.query(D.Student).filter_by(user_id=u.id, tenant_id=u.tenant_id).first()
        if linked_student:
            u.scope_ref = linked_student.id

    # Professor demo account verification
    if requested_username == "professor" and database_id.get() is None and demo_data_enabled():
        professor = s.query(User).filter(
            func.lower(User.username) == "aarav_kulkarni",
            User.status == "active"
        ).first()

        if not professor:
            raise HTTPException(
                503,
                "Professor demo account is unavailable"
            )

        u = professor

    elif body.demo_context:
        raise HTTPException(
            422,
            "Invalid demo login context"
        )

    o = office(u.office_n)

    tok = issue_token(
        u.id,
        u.tenant_id,
        u.office_n,
        u.role,
        u.scope_level,
        u.scope_ref,
        "mfa" if u.mfa_enabled else "password"
    )

    p = s.query(Person).get(u.person_id)

    active_delegations = active_delegations_for(s, u.id)

    write_audit(
        s,
        u.id,
        p.name if p else u.username,
        u.office_n,
        "auth.login",
        "session",
        "",
        "active",
        "login ok"
    )

    return {
        "token": tok,
        "user": _user_payload(
            u,
            p,
            o,
            active_delegations=active_delegations
        ),
        "active_delegation":
            active_delegations[0] if active_delegations else None,
        "active_delegations": active_delegations,
    }


def _persona_for(office_n, role=""):
    """Coarse persona that decides which home dashboard the frontend renders."""
    if role == "Applicant":
        return "applicant"
    if office_n == 36:
        return "student"
    if office_n == 37:
        return "parent"
    if office_n in (11, 12, 13, 14):
        return "faculty"
    if office_n in (1, 2, 40):
        return "governance"
    if office_n in (3, 4, 5, 6, 7, 8, 9, 10):
        return "leadership"
    if office_n == 38:
        return "alumni"
    if office_n == 39:
        return "auditor"
    return "staff"


def _user_payload(u, p, o, active_role=None, active_delegations=None):
    active_delegations = active_delegations or []
    roles = [SUPER_ADMIN_ROLE] if u.role == SUPER_ADMIN_ROLE else o["internal_roles"]
    return {
        "id": u.id, "username": u.username, "name": p.name if p else u.username,
        "institute_id": database_id.get(), "institute_name": institute_name.get(),
        "office_n": u.office_n, "office": o["name"], "level": o["level"],
        "level_name": LEVELS[str(o["level"])]["name"],
        "level_color": LEVELS[str(o["level"])]["color"],
        "role": u.role, "active_role": active_role or u.role,
        "persona": _persona_for(u.office_n, active_role or u.role),
        "scope_level": u.scope_level, "mfa": u.mfa_enabled,
            "scope_ref": u.scope_ref,
        "modules": o["modules"], "functionalities": o["functionalities"],
        "workflows": o["workflows"], "purpose": o["purpose"],
        "reports_to": o["reports_to"], "internal_roles": roles,
        "scope": o["scope"],
        "active_delegation_count": len(active_delegations),
        "active_delegation": active_delegations[0] if active_delegations else None,
        "active_delegations": active_delegations,
    }


@app.get("/api/me")
def me(ctx=Depends(auth), s=Depends(db)):
    if database_id.get() and ctx.get("office_n") == 28 and ctx.get("role") == SUPER_ADMIN_ROLE:
        # The selected institute has its own users table; the platform identity
        # itself remains in the management database.
        with ControlSession() as control:
            u = control.query(User).get(ctx["sub"])
            p = control.query(Person).get(u.person_id) if u else None
        active_delegations = []
    else:
        u = s.query(User).get(ctx["sub"])
        p = s.query(Person).get(u.person_id) if u else None
        active_delegations = active_delegations_for(s, u.id) if u else []
    if not u:
        raise HTTPException(401, "Inactive or invalid user")
    o = office(u.office_n)
    return {
        "user": _user_payload(u, p, o, ctx.get("role"), active_delegations=active_delegations),
        "auth_context": ctx,
        "active_delegation": active_delegations[0] if active_delegations else None,
        "active_delegations": active_delegations,
    }


class SwitchRoleIn(BaseModel):
    role: str


@app.post("/api/auth/switch-role")
def switch_role(body: SwitchRoleIn, ctx=Depends(auth), s=Depends(db)):
    """Re-issue a token bound to a different internal role of the same office.
    The office's scope is preserved; the active role changes which internal-role
    lens the workspace presents. Authority per verb is the office's RBAC row."""
    u = s.query(User).get(ctx["sub"])
    o = office(u.office_n)
    available_roles = [SUPER_ADMIN_ROLE] if u.role == SUPER_ADMIN_ROLE else o["internal_roles"]
    if body.role not in available_roles:
        raise HTTPException(400, "Role not available for this office")
    p = s.query(Person).get(u.person_id)
    active_delegations = active_delegations_for(s, u.id)
    tok = issue_token(u.id, u.tenant_id, u.office_n, body.role, u.scope_level,
                      u.scope_ref, "mfa" if u.mfa_enabled else "password")
    write_audit(s, u.id, p.name if p else u.username, u.office_n, "auth.switch_role",
                "session", u.role, body.role, f"Assumed role: {body.role}")
    return {
        "token": tok,
        "user": _user_payload(u, p, o, body.role, active_delegations=active_delegations),
        "active_delegation": active_delegations[0] if active_delegations else None,
        "active_delegations": active_delegations,
    }


# --------------------------------------------------------------------------- #
#  Directory / catalog (Document §3, §8)                                       #
# --------------------------------------------------------------------------- #
@app.get("/api/catalog")
def catalog():
    return CATALOG


@app.get("/api/directory/offices")
def offices(ctx=Depends(non_front_office)):
    return [{"n": o["n"], "name": o["name"], "level": o["level"],
             "level_name": LEVELS[str(o["level"])]["name"],
             "color": LEVELS[str(o["level"])]["color"],
             "purpose": o.get("purpose", ""),
             "roles": len(o["internal_roles"]), "modules": o["modules"],
             "scope": o["scope"], "reports_to": o["reports_to"]}
            for o in OFFICES]


@app.get("/api/directory/office/{n}")
def office_detail(n: int, ctx=Depends(non_front_office), s=Depends(db)):
    o = office(n)
    if not o:
        raise HTTPException(404, "Office not found")
    # RBAC row for this office (representative verbs).
    rbac = {v: rbac_for(n, o["level"], v) for v in
            ["view", "create", "edit", "delete", "approve", "reject", "verify",
             "publish", "export", "configure", "delegate", "audit"]}
    return {"n": o["n"], "name": o["name"], "level": o["level"],
            "level_name": LEVELS[str(o["level"])]["name"],
            "color": LEVELS[str(o["level"])]["color"],
            "purpose": o.get("purpose", ""),
            "internal_roles": o["internal_roles"],
            "functionalities": o.get("functionalities", []),
            "workflows": o.get("workflows", []),
            "modules": o.get("modules", []),
            "scope": o.get("scope", ""),
            "reports_to": o.get("reports_to", ""),
            "rbac": rbac, "scope_level": scope_for(n)}


@app.get("/api/directory/roles")
def all_roles(ctx=Depends(non_front_office), s=Depends(db)):
    rows = s.query(Role).all()
    return [{"office_n": r.office_n, "name": r.name, "category": r.category}
            for r in rows]


@app.get("/api/stats")
def stats(s=Depends(db)):
    return {
        "offices": len(OFFICES), "levels": len(LEVELS),
        "roles": s.query(Role).count(),
        "users": s.query(User).count(),
        "workflows": s.query(WorkflowInstance).count(),
        "audit_events": s.query(AuditLog).count(),
        "approval_processes": len(APPROVAL_MATRIX),
    }


# --------------------------------------------------------------------------- #
#  Matrices (Document §9, §10, §11)                                            #
# --------------------------------------------------------------------------- #
@app.get("/api/matrices/rbac")
def rbac_matrix(ctx=Depends(non_front_office)):
    verbs = ["view", "create", "edit", "delete", "approve", "reject", "verify",
             "publish", "export", "configure", "delegate", "audit"]
    rows = []
    for o in OFFICES:
        rows.append({"n": o["n"], "office": o["name"], "level": o["level"],
                     "cells": {v: rbac_for(o["n"], o["level"], v) for v in verbs}})
    return {"verbs": verbs, "rows": rows}


@app.get("/api/matrices/approval")
def approval_matrix(ctx=Depends(non_front_office)):
    return {"processes": APPROVAL_MATRIX}


@app.get("/api/matrices/scope")
def scope_matrix(ctx=Depends(non_front_office)):
    return {"levels": A.SCOPE_LEVELS,
            "offices": [{"n": o["n"], "office": o["name"], "scope": scope_for(o["n"])}
                        for o in OFFICES]}


# --------------------------------------------------------------------------- #
#  Workflows & approvals (Document §7, §10) — the end-to-end engine            #
# --------------------------------------------------------------------------- #
# Principal workflows are decision and monitoring records.  Source-owned
# requests (procurement, facilities, admissions, HR, and student services)
# must originate in their accountable module so the workflow carries a real
# source record which can be reconciled and executed after approval.  A generic
# Principal-started request would be an orphan and must fail closed.
PRINCIPAL_INITIATABLE_WORKFLOWS: set[str] = set()
# These workflows always change a record owned by another domain.  A legacy
# row without that source is view-only diagnostic data, never an approvable
# task: otherwise the UI can show a decision that cannot be completed safely.
SOURCE_REQUIRED_WORKFLOWS = {
    "attendance_condonation", "disciplinary_action", "purchase_request",
    "recruitment", "infrastructure_capex", "fee_waiver",
    "campus_escalation",
}


def _initiable_workflow_processes(ctx):
    if ctx.get("office_n") == 4:
        return [proc for proc in APPROVAL_MATRIX if proc["key"] in PRINCIPAL_INITIATABLE_WORKFLOWS]
    return APPROVAL_MATRIX


@app.get("/api/workflows/processes")
def workflow_processes(ctx=Depends(non_front_office)):
    """Return only workflow types that the calling office may initiate."""
    return {"processes": _initiable_workflow_processes(ctx)}


PROCESS_CATEGORY_MAP = {
    "branch_creation": "Administrative",
    "purchase_request": "Finance",
    "payroll_approval": "Finance",
    "infrastructure_capex": "Infrastructure",
    "fee_waiver": "Finance",
    "refund": "Finance",
    "recruitment": "Human Resources",
    "disciplinary_action": "Governance",
    "student_grievance": "Student Affairs",
    "question_paper": "Academic Operations",
    "result_publication": "Academic Operations",
    "marks_submission": "Academic Operations",
    "certificate": "Academic Records",
    "hostel_allocation": "Campus Life",
    "transport_allocation": "Campus Life",
    "placement": "Career Services",
    "student_admission": "Admissions",
    "course_registration": "Academics",
    "attendance_correction": "Academics",
    "faculty_leave": "Human Resources",
    "revaluation": "Academic Records",
    "it_access": "Technology",
}

PROCESS_REF_PREFIX = {
    "branch_creation": "PRU",
    "purchase_request": "FIN",
    "payroll_approval": "PAY",
    "infrastructure_capex": "CAP",
    "fee_waiver": "FEE",
    "refund": "REF",
    "recruitment": "HR",
    "disciplinary_action": "GOV",
    "student_grievance": "STU",
    "question_paper": "EXM",
    "result_publication": "EXM",
    "marks_submission": "EXM",
    "certificate": "REG",
    "hostel_allocation": "HOS",
    "transport_allocation": "TRN",
    "placement": "PLC",
    "student_admission": "ADM",
    "course_registration": "ACA",
    "attendance_correction": "ACA",
    "faculty_leave": "HR",
    "revaluation": "EXM",
    "it_access": "IT",
}

STATE_FILTER_META = {
    "submitted": {"label": "Pending", "tone": "pending"},
    "under_review": {"label": "Under Review", "tone": "review"},
    "reviewed": {"label": "Reviewed", "tone": "reviewed"},
    "approved": {"label": "Approved", "tone": "approved"},
    "executed": {"label": "Approved", "tone": "approved"},
    "rejected": {"label": "Rejected", "tone": "rejected"},
    "escalated": {"label": "Escalated", "tone": "escalated"},
}

STAGE_META = {
    "submission": {"label": "Submission", "tone": "submission"},
    "review": {"label": "Review", "tone": "review"},
    "approval": {"label": "Approval", "tone": "approval"},
    "final_approval": {"label": "Final Approval", "tone": "final"},
}


def _workflow_process(process_key: str):
    return next((p for p in APPROVAL_MATRIX if p["key"] == process_key), None)


def _approval_limit_from_db(s, ctx, process_key):
    """Approval thresholds are policy data, not a runtime constant."""
    row = (s.query(ApprovalLimit)
           .filter(ApprovalLimit.tenant_id == ctx.get("tenant_id", TENANT),
                   ApprovalLimit.scope_level == ctx.get("scope_level", "campus"),
                   ApprovalLimit.process == process_key)
           .first())
    return row.threshold if row else None


def _workflow_stage_offices(proc, stage):
    """Resolve named legacy matrix stages to offices; unknown labels fail closed."""
    if not proc or stage < 0 or stage >= len(proc.get("chain", [])):
        return set()
    label = proc["chain"][stage].lower()
    mapping = (("campus head", {3}), ("vice chairman", {2}), ("vice principal", {5}), ("principal", {4}),
               ("dean", {6, 7, 8, 9}), ("finance", {22}), ("accounts", {23}),
               ("hr", {24, 25}), ("purchase", {32}), ("procurement", {32}),
               ("maintenance", {29}), ("system admin", {28}), ("security admin", {28}),
               ("store", {33}), ("warden", {30}), ("transport", {31}),
               ("admissions", {15}), ("exam", {16}), ("hod", {10}),
               ("academic coordinator", {17}), ("chairman", {1}))
    stage_offices = set()
    for alternative in label.split("/"):
        for token, offices in mapping:
            if token in alternative:
                stage_offices.update(offices)
                break
    return stage_offices


def _workflow_escalation_offices(proc, wf=None):
    """Resolve an active persisted escalation target, then the policy fallback."""
    routed_to = getattr(wf, "escalation_to_office_n", None) if wf is not None else None
    if routed_to:
        return {int(routed_to)}
    target = ((proc or {}).get("escalation") or "").strip().lower()
    mapping = (
        (("vice chairman", "vice-chairman", "vc"), {2}),
        (("campus head",), {3}),
        (("vice principal",), {5}),
        (("principal",), {4}),
        (("chairman",), {1}),
        (("cfo", "finance manager"), {22}),
        (("audit admin", "system admin"), {28}),
    )
    for names, offices in mapping:
        if any(name in target for name in names):
            return offices
    return set()


def _next_executive_escalation_office(ctx, proc):
    """PDF executive ladder: Principal -> Campus Head -> Vice Chairman."""
    # A Campus Head-originated item is already at the campus executive level.
    # Returning it to its initiator would be a circular escalation; policy
    # routes a Principal exception directly to the Vice Chairman instead.
    if (proc or {}).get("key") == "campus_escalation":
        return 2
    office_n = int(ctx.get("office_n") or 0)
    if office_n == 4:
        return 3
    if office_n == 3:
        return 2
    targets = _workflow_escalation_offices(proc)
    return next(iter(targets), None)


def _office_name(office_n):
    return office(int(office_n)).get("name", f"Office {office_n}") if office_n else ""


def _workflow_current_offices(wf, proc):
    """Return the only offices permitted to act at this point in the flow."""
    if wf.state == "escalated":
        return _workflow_escalation_offices(proc, wf)
    return _workflow_stage_offices(proc, wf.current_stage)


def _workflow_current_owner(wf, proc):
    if wf.state in {"approved", "executed", "rejected", "returned"}:
        return "Decision complete"
    if wf.state == "escalated":
        target = _office_name(getattr(wf, "escalation_to_office_n", None)) or ((proc or {}).get("escalation") or "")
        return f"Escalated to {target}" if target else "Escalation configuration required"
    if proc and 0 <= wf.current_stage < len(proc["chain"]):
        return proc["chain"][wf.current_stage]
    return ""


def _workflow_visible_to(s, wf, proc, ctx, approved_workflow_ids=None):
    if wf.tenant_id != ctx.get("tenant_id", TENANT):
        return False
    if ctx.get("office_n") in {3, 4} and ctx.get("scope_level") == "campus":
        # New workflows carry the source campus explicitly. Legacy rows can
        # only be treated as campus records when their scope level is campus.
        if wf.scope_level != "campus":
            return False
        if wf.scope_ref and wf.scope_ref != ctx.get("scope_ref"):
            return False
    if wf.initiator_id == ctx["sub"] or wf.office_n == ctx["office_n"]:
        return True
    # An executive escalation remains visible to the office that received it
    # after its final decision. Visibility is historical only; actionability
    # still fails closed for terminal states in _workflow_actionable_by.
    if getattr(wf, "escalation_to_office_n", None) == ctx.get("office_n"):
        return True
    # Recorded approvers retain read-only access to the record they helped
    # decide. Terminal actionability still fails closed below.
    if approved_workflow_ids is not None:
        if wf.id in approved_workflow_ids:
            return True
    elif s.query(Approval.id).filter(Approval.workflow_id == wf.id, Approval.actor_id == ctx.get("sub")).first():
        return True
    # A Campus Head retains read-only access to the audit/history of a
    # campus-scoped workflow after acting.  It does not grant a later action:
    # _workflow_actionable_by still requires current-stage ownership.
    if ctx.get("office_n") == 3 and any(3 in _workflow_stage_offices(proc, index) for index in range(len((proc or {}).get("chain", [])))):
        return True
    return ctx["office_n"] in _workflow_current_offices(wf, proc)


def _workflow_actionable_by(s, wf, proc, ctx, approved_workflow_ids=None):
    """True only when this actor owns the current, non-terminal review stage.

    Visibility is intentionally broader so users can read their own requests
    and approval history.  The inbox must not use that broader rule: doing so
    surfaces old records from the office that started a workflow and invites a
    decision that the server must reject.
    """
    if not _workflow_visible_to(s, wf, proc, ctx, approved_workflow_ids):
        return False
    if wf.initiator_id == ctx["sub"]:
        return False
    if wf.process_key in SOURCE_REQUIRED_WORKFLOWS and (not wf.source_type or not wf.source_id):
        return False
    if wf.state not in {"submitted", "under_review", "reviewed", "escalated"}:
        return False
    return ctx["office_n"] in _workflow_current_offices(wf, proc)


def _workflow_available_actions(s, wf, proc, ctx, approved_workflow_ids=None):
    """Server-calculated decision controls for an approval card or modal."""
    if not ctx or not _workflow_actionable_by(s, wf, proc, ctx, approved_workflow_ids):
        return []
    if wf.process_key == BOP_PROCESS_KEY:
        if ctx.get("office_n") != 2:
            return []
        return ["review", "return"] if wf.current_stage == 1 and wf.state == "submitted" else (
            ["approve", "return"] if wf.current_stage == 2 and wf.state == "reviewed" else []
        )
    if wf.process_key == "campus_escalation":
        # This is a single Principal decision, not a multi-stage review.
        return [action for action in ("approve", "return", "reject", "escalate")
                if wf.state in WF_VALID.get(action, [])]
    candidates = ("review", "approve", "return", "reject", "escalate")
    return [action for action in candidates if wf.state in WF_VALID.get(action, [])]


def _semester_meta_for_date(dt_value: datetime | None):
    current = dt_value or datetime.utcnow()
    year = current.year
    if current.month >= 7:
        start_year = year
        end_year = year + 1
        semester_name = "Odd"
        semester_key = "odd"
    else:
        start_year = year - 1
        end_year = year
        semester_name = "Even"
        semester_key = "even"
    return {
        "key": f"{semester_key}_{start_year}_{end_year}",
        "label": f"{semester_name} Semester {start_year}-{str(end_year)[-2:]}",
    }


def _semester_meta_from_key(semester_key: str, fallback_at: datetime | None = None):
    raw = (semester_key or "").strip().lower()
    parts = raw.split("_")
    if len(parts) == 3 and parts[0] in ("odd", "even") and parts[1].isdigit() and parts[2].isdigit():
        start_year = int(parts[1])
        end_year = int(parts[2])
        semester_name = "Odd" if parts[0] == "odd" else "Even"
        return {
            "key": raw,
            "label": f"{semester_name} Semester {start_year}-{str(end_year)[-2:]}",
        }
    return _semester_meta_for_date(fallback_at)


def _approval_category(process_key: str, label: str = ""):
    if process_key in PROCESS_CATEGORY_MAP:
        return PROCESS_CATEGORY_MAP[process_key]
    lower = label.lower()
    if "budget" in lower or "payroll" in lower or "fee" in lower or "refund" in lower:
        return "Finance"
    if "exam" in lower or "result" in lower:
        return "Academic Operations"
    if "recruit" in lower or "leave" in lower:
        return "Human Resources"
    return "Operations"


def _reference_prefix(process_key: str, label: str = ""):
    if process_key in PROCESS_REF_PREFIX:
        return PROCESS_REF_PREFIX[process_key]
    parts = [part[:3].upper() for part in process_key.split("_") if part]
    if parts:
        return "".join(parts)[:4]
    clean = "".join(ch for ch in label.upper() if ch.isalpha())
    return (clean[:4] or "REQ").ljust(3, "Q")


def _generate_reference_code(s, process_key: str, label: str = "", created_at: datetime | None = None):
    stamp = created_at or datetime.utcnow()
    prefix = _reference_prefix(process_key, label)
    year = stamp.year
    count = (s.query(WorkflowProfile)
             .filter(WorkflowProfile.reference_code.like(f"{prefix}-{year}-%"))
             .count()) + 1
    return f"{prefix}-{year}-{count:03d}"


def _ensure_workflow_profile(
    s,
    wf,
    semester_key: str = "",
    semester_label: str = "",
    category: str = "",
    notes: str = "",
    reference_code: str = "",
):
    profile = s.query(WorkflowProfile).filter(WorkflowProfile.workflow_id == wf.id).first()
    if profile is None:
        profile = WorkflowProfile(id=f"profile_{wf.id}", tenant_id=wf.tenant_id, workflow_id=wf.id)
        s.add(profile)
    fallback = _semester_meta_for_date(wf.created_at)
    semester_meta = _semester_meta_from_key(semester_key, wf.created_at) if semester_key else fallback
    profile.semester_key = semester_key or profile.semester_key or semester_meta["key"]
    profile.semester_label = semester_label or profile.semester_label or semester_meta["label"]
    profile.category = category or profile.category or _approval_category(wf.process_key, wf.label)
    profile.reference_code = profile.reference_code or reference_code or _generate_reference_code(s, wf.process_key, wf.label, wf.created_at)
    if notes:
        profile.notes = notes
    profile.updated_at = datetime.utcnow()
    s.commit()
    return profile


def _start_workflow_record(
    s,
    ctx,
    process_key: str,
    title: str,
    amount: float | None = None,
    semester_key: str = "",
    semester_label: str = "",
    notes: str = "",
    source_type: str = "",
    source_id: str = "",
):
    proc = _workflow_process(process_key)
    if not proc:
        raise HTTPException(404, "Unknown process")
    if not any(candidate["key"] == process_key for candidate in _initiable_workflow_processes(ctx)):
        raise HTTPException(403, "Your role cannot initiate this workflow; submit it through the responsible office")
    clean_title = (title or "").strip()
    if not clean_title:
        raise HTTPException(400, "Describe the request")
    u = s.query(User).get(ctx["sub"])
    p = s.query(Person).get(u.person_id)
    verdict = rbac_for(ctx["office_n"], office(ctx["office_n"])["level"], "create")
    if verdict == A.NOT_ALLOWED:
        # Students can still initiate their own requests (create=Limited).
        pass
    wf = WorkflowInstance(
        id=uid(), tenant_id=ctx.get("tenant_id", TENANT), process_key=proc["key"], label=proc["label"],
        office_n=proc["office_n"], title=clean_title, state="submitted",
        amount=amount, initiator_id=u.id, initiator_name=p.name if p else u.username,
        current_stage=1, scope_level=ctx.get("scope_level", "campus"),
        scope_ref=ctx.get("scope_ref", ""), version_no=1,
        source_type=source_type.strip(), source_id=source_id.strip())
    s.add(wf)
    s.commit()
    _ensure_workflow_profile(s, wf, semester_key=semester_key, semester_label=semester_label, notes=notes)
    write_audit(s, u.id, p.name if p else u.username, ctx["office_n"],
                f"workflow.start:{proc['key']}", f"wf:{wf.id}", "draft", "submitted",
                f"Initiated {proc['label']}")
    _notify_stage(s, wf, proc)
    return wf, proc


# --------------------------------------------------------------------------- #
#  Branch Operational Plans                                                    #
# --------------------------------------------------------------------------- #
# BOP records deliberately reuse the governed workflow store.  The profile's
# JSON notes are private structured metadata; workflow ownership, stage and
# scope remain first-class columns and can never be supplied by the browser.
BOP_PROCESS_KEY = "branch_operational_plan"
BOP_LIST_FIELDS = ("initiatives", "activities", "responsible_areas", "resources", "kpi_references", "risks")


class BopPayload(BaseModel):
    title: str = ""
    planning_period: str = ""
    strategic_alignment: str = ""
    initiatives: list[str] = []
    activities: list[str] = []
    responsible_areas: list[str] = []
    resources: list[str] = []
    timeline: str = ""
    kpi_references: list[str] = []
    risks: list[str] = []
    notes: str = ""
    expected_version: int | None = None


def _require_bop_owner(ctx):
    if ctx.get("office_n") != 3 or ctx.get("scope_level") != "campus":
        raise HTTPException(403, "Branch Operational Plans are available only to Campus Head offices")
    campus = (ctx.get("scope_ref") or "").strip()
    if not campus:
        raise HTTPException(403, "Your Campus Head account has no assigned campus scope")
    return campus


def _bop_data(profile):
    try:
        data = json.loads(profile.notes or "{}") if profile else {}
        return data if isinstance(data, dict) else {}
    except (TypeError, ValueError):
        return {}


def _clean_bop_body(body: BopPayload):
    title = (body.title or "").strip()
    if not title:
        raise HTTPException(422, "Plan title is required")
    data = {
        "title": title,
        "planning_period": (body.planning_period or "").strip(),
        "strategic_alignment": (body.strategic_alignment or "").strip(),
        "timeline": (body.timeline or "").strip(),
        "notes": (body.notes or "").strip(),
    }
    for field in BOP_LIST_FIELDS:
        values = getattr(body, field, [])
        if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
            raise HTTPException(422, f"{field} must be a list of text items")
        data[field] = [value.strip() for value in values if value and value.strip()]
    return data


def _bop_payload(s, wf):
    profile = s.query(WorkflowProfile).filter(WorkflowProfile.workflow_id == wf.id).first()
    data = _bop_data(profile)
    submission = data.get("submission") if isinstance(data.get("submission"), dict) else None
    review = data.get("vc_review") if isinstance(data.get("vc_review"), dict) else None
    return {
        "id": wf.id, "campus": wf.scope_ref, "campus_scope_id": wf.scope_ref,
        "title": data.get("title") or wf.title, "planning_period": data.get("planning_period", ""),
        "strategic_alignment": data.get("strategic_alignment", ""),
        "initiatives": data.get("initiatives", []), "activities": data.get("activities", []),
        "responsible_areas": data.get("responsible_areas", []), "resources": data.get("resources", []),
        "timeline": data.get("timeline", ""), "kpi_references": data.get("kpi_references", []),
        "risks": data.get("risks", []), "notes": data.get("notes", ""),
        "status": wf.state, "created_by": wf.initiator_id,
        "created_at": wf.created_at.isoformat() if wf.created_at else None,
        "updated_at": wf.updated_at.isoformat() if wf.updated_at else None,
        "version": wf.version_no or 1, "submission": submission, "vc_review": review,
    }


def _bop_owned_workflow_or_404(s, ctx, plan_id, editable_only=False):
    campus = _require_bop_owner(ctx)
    wf = (s.query(WorkflowInstance).filter(WorkflowInstance.id == plan_id).with_for_update().first())
    if not wf or wf.tenant_id != ctx.get("tenant_id", TENANT) or wf.process_key != BOP_PROCESS_KEY:
        raise HTTPException(404, "Branch Operational Plan not found")
    if wf.scope_level != "campus" or wf.scope_ref != campus or wf.initiator_id != ctx.get("sub"):
        raise HTTPException(403, "This Branch Operational Plan is outside your campus authority")
    if editable_only and wf.state not in {"draft", "returned"}:
        raise HTTPException(409, "Submitted or approved plans cannot be edited")
    return wf


def _save_bop_profile(s, wf, data):
    profile = s.query(WorkflowProfile).filter(WorkflowProfile.workflow_id == wf.id).first()
    if not profile:
        profile = WorkflowProfile(id=uid(), tenant_id=wf.tenant_id, workflow_id=wf.id,
                                  category="Planning", reference_code=_generate_reference_code(s, BOP_PROCESS_KEY, wf.label, wf.created_at))
        s.add(profile)
    profile.notes = json.dumps(data, separators=(",", ":"), ensure_ascii=False)
    profile.updated_at = datetime.utcnow()
    return profile


@app.get("/api/bop")
def list_bops(ctx=Depends(non_front_office), s=Depends(db)):
    campus = _require_bop_owner(ctx)
    rows = (s.query(WorkflowInstance)
            .filter(WorkflowInstance.tenant_id == ctx.get("tenant_id", TENANT),
                    WorkflowInstance.process_key == BOP_PROCESS_KEY,
                    WorkflowInstance.scope_level == "campus", WorkflowInstance.scope_ref == campus,
                    WorkflowInstance.initiator_id == ctx["sub"])
            .order_by(desc(WorkflowInstance.updated_at)).all())
    plans = [_bop_payload(s, row) for row in rows]
    return {"plans": plans, "total": len(plans)}


@app.post("/api/bop")
def create_bop(body: BopPayload, ctx=Depends(non_front_office), s=Depends(db)):
    campus = _require_bop_owner(ctx)
    data = _clean_bop_body(body)
    user = s.query(User).get(ctx["sub"])
    person = s.query(Person).get(user.person_id) if user else None
    now = datetime.utcnow()
    wf = WorkflowInstance(id=uid(), tenant_id=ctx.get("tenant_id", TENANT), process_key=BOP_PROCESS_KEY,
        label="Branch Operational Plan", office_n=3, title=data["title"], state="draft", initiator_id=ctx["sub"],
        initiator_name=person.name if person else (user.username if user else "Campus Head"), current_stage=0,
        scope_level="campus", scope_ref=campus, version_no=1, created_at=now, updated_at=now)
    s.add(wf)
    _save_bop_profile(s, wf, data)
    s.commit()
    write_audit(s, wf.initiator_id, wf.initiator_name, 3, "bop.create", f"bop:{wf.id}", "", "draft", "Created Branch Operational Plan", ctx.get("auth_level", "mfa"))
    return {"plan": _bop_payload(s, wf)}


@app.put("/api/bop/{plan_id}")
def update_bop(plan_id: str, body: BopPayload, ctx=Depends(non_front_office), s=Depends(db)):
    wf = _bop_owned_workflow_or_404(s, ctx, plan_id, editable_only=True)
    if body.expected_version is not None and body.expected_version != (wf.version_no or 1):
        raise HTTPException(409, "Plan changed; reload before saving")
    data = _clean_bop_body(body)
    previous = wf.state
    # Submission/review metadata is server-owned and survives an edit/resubmission.
    prior = _bop_data(s.query(WorkflowProfile).filter(WorkflowProfile.workflow_id == wf.id).first())
    for key in ("submission", "vc_review"):
        if key in prior:
            data[key] = prior[key]
    wf.title, wf.updated_at, wf.version_no = data["title"], datetime.utcnow(), (wf.version_no or 1) + 1
    _save_bop_profile(s, wf, data)
    s.commit()
    write_audit(s, wf.initiator_id, wf.initiator_name, 3, "bop.edit", f"bop:{wf.id}", previous, wf.state, "Edited Branch Operational Plan", ctx.get("auth_level", "mfa"))
    return {"plan": _bop_payload(s, wf)}


def _submit_bop(s, ctx, plan_id, expected_state, action):
    wf = _bop_owned_workflow_or_404(s, ctx, plan_id)
    if wf.state != expected_state:
        raise HTTPException(409, f"Only a {expected_state} plan can be {action}")
    data = _bop_data(s.query(WorkflowProfile).filter(WorkflowProfile.workflow_id == wf.id).first())
    now = datetime.utcnow()
    data["submission"] = {"submitted_by": ctx["sub"], "submitted_at": now.isoformat()}
    wf.state, wf.current_stage, wf.updated_at, wf.version_no = "submitted", 1, now, (wf.version_no or 1) + 1
    _save_bop_profile(s, wf, data)
    s.commit()
    write_audit(s, wf.initiator_id, wf.initiator_name, 3, f"bop.{action}", f"bop:{wf.id}", expected_state, "submitted", "Submitted to Vice Chairman", ctx.get("auth_level", "mfa"))
    _notify_stage(s, wf, _workflow_process(BOP_PROCESS_KEY))
    return {"plan": _bop_payload(s, wf)}


@app.post("/api/bop/{plan_id}/submit")
def submit_bop(plan_id: str, ctx=Depends(non_front_office), s=Depends(db)):
    return _submit_bop(s, ctx, plan_id, "draft", "submit")


@app.post("/api/bop/{plan_id}/resubmit")
def resubmit_bop(plan_id: str, ctx=Depends(non_front_office), s=Depends(db)):
    return _submit_bop(s, ctx, plan_id, "returned", "resubmit")


class StartWF(BaseModel):
    process_key: str
    title: str
    amount: float | None = None
    source_type: str = ""
    source_id: str = ""


@app.post("/api/workflows/start")
def start_workflow(body: StartWF, ctx=Depends(non_front_office), s=Depends(db)):
    wf, proc = _start_workflow_record(s, ctx, body.process_key, body.title, body.amount,
                                      source_type=body.source_type, source_id=body.source_id)
    return _wf_payload(s, wf, proc)
    proc = next((p for p in APPROVAL_MATRIX if p["key"] == body.process_key), None)
    if not proc:
        raise HTTPException(404, "Unknown process")
    u = s.query(User).get(ctx["sub"])
    p = s.query(Person).get(u.person_id)
    # Permission: can this office 'submit'/'create'?
    verdict = rbac_for(ctx["office_n"], office(ctx["office_n"])["level"], "create")
    if verdict == A.NOT_ALLOWED:
        # students can still initiate their own requests (create=Limited)
        pass
    wf = WorkflowInstance(
        id=uid(), tenant_id=TENANT, process_key=proc["key"], label=proc["label"],
        office_n=proc["office_n"], title=body.title, state="submitted",
        amount=body.amount, initiator_id=u.id, initiator_name=p.name if p else u.username,
        current_stage=1, scope_level=ctx.get("scope_level", "campus"))
    s.add(wf)
    s.commit()
    write_audit(s, u.id, p.name if p else u.username, ctx["office_n"],
                f"workflow.start:{proc['key']}", f"wf:{wf.id}", "draft", "submitted",
                f"Initiated {proc['label']}")
    # notify next approver stage (best-effort: notify all users whose office head
    # matches the stage — simplified to the process-owning office).
    _notify_stage(s, wf, proc)
    return _wf_payload(s, wf, proc)


def _notify_stage(s, wf, proc):
    stage = wf.current_stage
    if stage >= len(proc["chain"]) and wf.state != "escalated":
        return
    label = _workflow_current_owner(wf, proc)
    recipients = []
    # The notification must follow the active approval stage, not the office
    # that originally created the process.  The latter caused Finance-stage
    # condonation work to be sent back to the HOD.
    stage_offices = _workflow_current_offices(wf, proc)
    if stage_offices:
        recipients.extend(s.query(User).filter(
            User.tenant_id == wf.tenant_id,
            User.status == "active",
            User.office_n.in_(stage_offices),
        ).all())
    # Fee structures are prepared by Finance and begin at the Principal/Campus
    # Head review stage.  Surface the request in the actual decision-makers'
    # notification inboxes as well as in their workflow inbox.
    if wf.process_key == "fee_structure" and stage == 1:
        recipients.extend(s.query(User).filter(User.office_n.in_((3, 4))).all())
    recipients.extend(_delegation_targets_for_workflow(s, wf))

    seen = set()
    for recipient in recipients:
        if not recipient or recipient.id in seen:
            continue
        seen.add(recipient.id)
        title = f"Action needed: {proc['label']}"
        body = f"{wf.title}; workflow {wf.id}; source {wf.source_type}:{wf.source_id} - awaiting {label}"
        # A retry, reload, or repeated escalation must not fill an approver's
        # inbox with identical open tasks.  The workflow card is the source of
        # truth; retain a single unread notification until that task is read or
        # moves to another stage.
        already_notified = (s.query(Notification.id)
                            .filter(Notification.tenant_id == wf.tenant_id,
                                    Notification.user_id == recipient.id,
                                    Notification.title == title,
                                    Notification.body == body,
                                    Notification.read == False)
                            .first())
        if not already_notified:
            notify(s, recipient.id, title, body, severity="action")
    return
    # Notify the owning office head as a representative approver.
    owner = s.query(User).filter(User.office_n == proc["office_n"]).first()
    if owner:
        notify(s, owner.id, f"Action needed: {proc['label']}",
               f"{wf.title} — awaiting {label}", severity="action")


class DecideWF(BaseModel):
    workflow_id: str
    action: str          # approve / reject / review / escalate / execute
    reason: str = ""
    expected_version: int | None = None


@app.post("/api/workflows/decide")
def decide_workflow(body: DecideWF, ctx=Depends(non_front_office), s=Depends(db)):
    # A negative or exceptional governance decision is not meaningful without
    # a durable rationale.  Validate before loading/mutating the record so a
    # direct API caller cannot bypass the in-app decision modal.
    if body.action in {"return", "reject", "escalate"} and not (body.reason or "").strip():
        raise HTTPException(422, f"A reason is required to {body.action} this workflow")
    wf = s.query(WorkflowInstance).filter(WorkflowInstance.id == body.workflow_id).with_for_update().first()
    if not wf or wf.tenant_id != ctx.get("tenant_id", TENANT):
        raise HTTPException(404, "Workflow not found")
    if body.expected_version is not None and body.expected_version != (wf.version_no or 1):
        raise HTTPException(409, "Workflow changed; reload before deciding")
    proc = next((p for p in APPROVAL_MATRIX if p["key"] == wf.process_key), None)
    if wf.process_key == BOP_PROCESS_KEY:
        # BOP is a deliberately narrow VC review flow.  Do not let the generic
        # workflow endpoint add reject/escalate shortcuts to this planning
        # governance process.
        if ctx.get("office_n") != 2:
            raise HTTPException(403, "Only the Vice Chairman may review a Branch Operational Plan")
        allowed = {"review", "return"} if wf.current_stage == 1 else {"approve", "return"}
        if body.action not in allowed:
            raise HTTPException(403, "This action is not available at the current Branch Operational Plan stage")
    # Attendance corrections have an exact participant resolver (Coordinator,
    # HOD, then VP) and their final decision updates the original attendance
    # record.  Do not run this process through office 5's generic delegated
    # approval profile: the configured reviewer acts in their own authority.
    if wf.process_key == "attendance_correction":
        correction = (s.query(D.AttendanceCorrectionRequest)
                      .filter(D.AttendanceCorrectionRequest.workflow_instance_id == wf.id).first())
        if not correction:
            raise HTTPException(409, "Attendance correction workflow is missing its correction request")
        row = decide_attendance_correction_request(s, correction.id, body.action, body.reason, ctx)
        refreshed = s.query(WorkflowInstance).get(wf.id)
        return {"decision": {"outcome": "ALLOW", "reason": "Attendance correction decision recorded", "authority": "Full", "escalate_to": None},
                "workflow": _wf_payload(s, refreshed, proc, ctx)}
    stage_offices = _workflow_current_offices(wf, proc)
    if ctx["office_n"] not in stage_offices:
        raise HTTPException(403, "Only the current workflow stage owner may act")
    u = s.query(User).get(ctx["sub"])
    p = s.query(Person).get(u.person_id)
    o = office(ctx["office_n"])

    # Resolve RBAC authority for this action.
    verb = "approve" if body.action in ("approve", "execute", "return") else body.action
    if body.action == "reject":
        verb = "reject"
    rbac = rbac_for(ctx["office_n"], o["level"], verb if verb in VERBS else "approve")

    # Approval limit for this process & the actor's scope.
    limit = _approval_limit_from_db(s, ctx, wf.process_key) if proc and proc.get("amount") else None

    # Run the authority gate (Document §7 steps 8-13).
    dec = authorize(
        ctx=ctx, action=body.action if body.action in VERBS or body.action == "return" else "approve",
        resource=f"workflow:{wf.process_key}",
        rbac_authority=rbac,
        workflow_state=wf.state,
        workflow_valid_states=WF_VALID.get(body.action),
        amount=wf.amount, approval_limit=limit,
        requester_id=wf.initiator_id,
        active_delegation=active_delegations_for(s, u.id),
        # Fee setup is reviewed by the Principal for the structure's campus.
        # Retaining the Finance Manager's university scope here would deny the
        # campus-scoped Principal, including for records submitted before the
        # workflow scope was corrected.
        target_scope_level="campus" if wf.process_key in {"fee_structure", "attendance_condonation", "fee_waiver"} else wf.scope_level,
        escalate_to=_office_name(_next_executive_escalation_office(ctx, proc)) if proc else None,
    )
    # A rejected authorization is not a workflow decision.  Fail before any
    # Approval/audit/outbox row is written, so callers receive an explicit
    # authorization error and failed attempts cannot masquerade as history.
    if dec.outcome == DENY:
        raise HTTPException(403, dec.reason)

    # Preserve the reviewer's supplied rationale.  The authority engine's
    # reason explains its verdict (for example, "Authorized"), but it must
    # never replace the business reason captured in the decision modal.
    decision_reason = (body.reason or "").strip() or dec.reason

    # Record the approval decision.
    stage_label = _workflow_current_owner(wf, proc) if proc else body.action
    recorded_decision = ESCALATE if body.action == "escalate" else dec.outcome
    s.add(Approval(id=uid(), tenant_id=TENANT, workflow_id=wf.id, actor_id=u.id,
                   actor_name=p.name if p else u.username, stage=wf.current_stage,
                   stage_label=stage_label, decision=recorded_decision, authority=dec.authority,
                   reason=decision_reason))

    # Apply the decision to workflow state.
    prev_state = wf.state
    was_escalated = wf.state == "escalated"
    escalation_requested = body.action == "escalate" or dec.outcome == ESCALATE
    if escalation_requested:
        escalation_target = _next_executive_escalation_office(ctx, proc)
        if not escalation_target:
            raise HTTPException(409, "No escalation authority is configured for this workflow")
        wf.state = "escalated"
        wf.escalated = True
        wf.escalation_from_office_n = ctx["office_n"]
        wf.escalation_to_office_n = escalation_target
    elif dec.outcome == ALLOW:
        if body.action == "reject":
            wf.state = "rejected"
        elif body.action == "return":
            wf.state = "returned"
        elif body.action == "execute":
            wf.state = "executed"
        elif body.action == "review":
            wf.state = "reviewed"
            wf.current_stage = min(wf.current_stage + 1, len(proc["chain"]) if proc else 4)
        else:  # approve
            if was_escalated:
                # The escalation target is the final authority for this route;
                # never return the request to the original stage chain.
                wf.state = "approved"
                wf.escalated = False
            else:
                wf.current_stage += 1
                if proc and wf.current_stage >= len(proc["chain"]):
                    wf.state = "approved"
                else:
                    wf.state = "under_review"
    elif dec.outcome == RECOMMEND_OUT:
        wf.state = "under_review"
        wf.current_stage += 1
    else:  # DENY
        pass  # state unchanged; decision recorded

    if dec.outcome == ALLOW and body.action in {"approve", "reject", "return"}:
        from workflow_dispatcher import apply_decision
        apply_decision(s, wf, body.action, u.id, p.name if p else u.username)

    if wf.process_key == BOP_PROCESS_KEY:
        profile = s.query(WorkflowProfile).filter(WorkflowProfile.workflow_id == wf.id).first()
        plan_data = _bop_data(profile)
        plan_data["vc_review"] = {
            "reviewer": p.name if p else u.username,
            "reviewed_at": datetime.utcnow().isoformat(),
            "feedback": (body.reason or "").strip(),
        }
        _save_bop_profile(s, wf, plan_data)

    wf.version_no = (wf.version_no or 1) + 1
    wf.updated_at = datetime.utcnow()
    s.commit()

    write_audit(s, u.id, p.name if p else u.username, ctx["office_n"],
                f"workflow.{body.action}:{wf.process_key}", f"wf:{wf.id}",
                prev_state, wf.state, decision_reason, ctx.get("auth_level", "mfa"))
    if wf.process_key == BOP_PROCESS_KEY:
        write_audit(s, u.id, p.name if p else u.username, ctx["office_n"],
                    f"bop.{body.action}", f"bop:{wf.id}", prev_state, wf.state,
                    decision_reason, ctx.get("auth_level", "mfa"))

    # Notify initiator of outcome.
    if dec.outcome in (ALLOW, ESCALATE, RECOMMEND_OUT) and wf.state in ("approved", "executed", "escalated", "rejected", "returned"):
        sev = "critical" if wf.state == "escalated" else "info"
        notify(s, wf.initiator_id, f"{wf.label}: {wf.state}",
               f"{wf.title} — {decision_reason}", severity=sev)
    if proc:
        _notify_stage(s, wf, proc)

    return {"decision": dec.as_dict(), "workflow": _wf_payload(s, wf, proc, ctx)}


def _wf_payload(s, wf, proc, ctx=None, prefetched=None, list_view=False):
    approvals = (prefetched.get("approvals", {}).get(wf.id, []) if prefetched else
                 s.query(Approval).filter(Approval.workflow_id == wf.id).order_by(Approval.created_at).all())
    profile = (prefetched.get("profiles", {}).get(wf.id) if prefetched else
               s.query(WorkflowProfile).filter(WorkflowProfile.workflow_id == wf.id).first())
    request_student = ""
    correction_id = ""
    if wf.process_key == 'attendance_correction' and prefetched is not None:
        correction = prefetched.get('corrections', {}).get(wf.id)
        if correction:
            request_student = correction['student']
            correction_id = correction['id']
    elif not list_view and wf.process_key == "attendance_correction":
        correction = (s.query(D.AttendanceCorrectionRequest)
                      .filter(D.AttendanceCorrectionRequest.workflow_instance_id == wf.id).first())
        if correction:
            student = s.query(D.Student).get(correction.student_id)
            request_student = student.name if student else correction.student_id
            correction_id = correction.id
    approval_context = None
    if not list_view and wf.process_key == "fee_structure":
        structure = s.query(D.FeeStructure).filter(D.FeeStructure.workflow_id == wf.id).first()
        if structure:
            heads = {head.id: head for head in s.query(D.FeeHead).all()}
            year, semester, campus = s.get(D.AcademicYear, structure.academic_year_id), s.get(D.Semester, structure.semester_id), s.get(D.Campus, structure.campus_id)
            program, batch, student_type = s.get(D.Program, structure.program_id), s.get(D.Batch, structure.batch_id), s.get(D.StudentType, structure.student_type_id)
            lines = s.query(D.FeeStructureLine).filter(D.FeeStructureLine.fee_structure_id == structure.id).order_by(D.FeeStructureLine.installment_no, D.FeeStructureLine.fee_head_id).all()
            approval_context = {"kind":"fee_structure", "structure_id":structure.id, "code":structure.code, "name":structure.name, "version":structure.version, "status":structure.status,
                "academic_year":year.name if year else "", "semester":semester.name if semester else "", "campus":campus.name if campus else wf.scope_ref,
                "program":program.name if program else "", "batch":batch.name if batch else "", "student_type":student_type.name if student_type else "",
                "description":structure.description or "", "notes":structure.notes or "", "gross_total":float(sum((line.amount or 0 for line in lines), 0)),
                "lines":[{"fee_head":heads.get(line.fee_head_id).name if heads.get(line.fee_head_id) else line.fee_head_id, "amount":float(line.amount or 0),
                          "installment_no":line.installment_no, "installment_name":line.installment_name or "", "due_date":line.due_date.isoformat() if line.due_date else None,
                          "mandatory":line.is_mandatory} for line in lines]}
    elif not list_view and wf.source_type == "campus_escalation":
        escalation = (s.query(D.EscalationRecord).filter(
            D.EscalationRecord.id == wf.source_id,
            D.EscalationRecord.tenant_id == wf.tenant_id,
        ).first())
        if escalation:
            risk = s.get(D.RiskRecord, escalation.source_ref) if escalation.source_type == "risk" and escalation.source_ref else None
            approval_context = {
                "kind": "campus_escalation", "escalation_id": escalation.id,
                "category": risk.category if risk else escalation.source_type,
                "priority": risk.severity if risk else escalation.priority,
                "risk_id": risk.id if risk else "", "risk_status": risk.status if risk else "",
                "reason": escalation.reason, "record_status": escalation.status,
                "campus": escalation.campus,
            }
    return {
        "id": wf.id, "process_key": wf.process_key, "label": wf.label,
        "office_n": wf.office_n, "title": wf.title, "state": wf.state,
        "amount": wf.amount, "initiator_id": wf.initiator_id, "initiator": wf.initiator_name,
        "current_stage": wf.current_stage, "escalated": wf.escalated,
        "scope_level": wf.scope_level,
        "scope_ref": getattr(wf, "scope_ref", "") or "",
        "version_no": getattr(wf, "version_no", 1) or 1,
        "available_actions": _workflow_available_actions(
            s, wf, proc, ctx, prefetched.get("approved_ids") if prefetched else None),
        "current_owner": _workflow_current_owner(wf, proc),
        "campus": wf.scope_ref if wf.scope_level == "campus" else "",
        "updated_at": wf.updated_at.isoformat() if wf.updated_at else None,
        "source_type": getattr(wf, "source_type", "") or "",
        "source_id": getattr(wf, "source_id", "") or "",
        "approval_context": approval_context,
        "request_student": request_student, "correction_id": correction_id,
        "chain": proc["chain"] if proc else [],
        "escalation": "" if wf.process_key == "attendance_correction" else (
            _office_name(getattr(wf, "escalation_to_office_n", None)) if wf.state == "escalated" else (proc["escalation"] if proc else "")),
        "escalation_to_office_n": getattr(wf, "escalation_to_office_n", None),
        "escalation_from_office_n": getattr(wf, "escalation_from_office_n", None),
        "created_at": wf.created_at.isoformat(),
        "profile": {
            "semester_key": profile.semester_key if profile else "",
            "semester_label": profile.semester_label if profile else "",
            "category": profile.category if profile else _approval_category(wf.process_key, wf.label),
            # List rendering must not count matching profiles once per legacy
            # workflow.  A stable fallback is sufficient until the record is
            # opened or receives a persisted workflow profile.
            "reference_code": profile.reference_code if profile else f"{_reference_prefix(wf.process_key, wf.label)}-{wf.created_at.year}-{wf.id[:6].upper()}",
            "notes": profile.notes if profile else "",
        },
        "history": [{"stage": a.stage, "stage_label": a.stage_label, "actor": a.actor_name,
                     "decision": a.decision, "authority": a.authority, "reason": a.reason,
                     "at": a.created_at.isoformat()} for a in approvals],
    }


def _workflow_stage_meta(wf, proc):
    total = max(len(proc["chain"]) if proc else 4, 1)
    step = min(max(wf.current_stage or 1, 1), total)
    if wf.state in ("approved", "executed", "rejected") or step >= total:
        key = "final_approval"
    elif step == 1:
        key = "submission"
    elif step == 2:
        key = "review"
    else:
        key = "approval"
    return {
        "key": key,
        "label": STAGE_META[key]["label"],
        "tone": STAGE_META[key]["tone"],
        "step": step,
        "total": total,
    }


def _workflow_state_meta(state: str):
    meta = STATE_FILTER_META.get(state, {"label": state.replace("_", " ").title(), "tone": "neutral"})
    return {"key": state, **meta}


def _chairman_can_review(proc, wf):
    if wf.state not in ("submitted", "under_review", "reviewed", "escalated"):
        return False
    if wf.office_n == 1:
        return True
    if wf.escalated:
        return True
    if not proc:
        return False
    return proc.get("escalation") == "Chairman" or any("Chairman" in stage for stage in proc.get("chain", []))


def _chairman_request_row(s, wf):
    proc = _workflow_process(wf.process_key)
    payload = _wf_payload(s, wf, proc)
    stage = _workflow_stage_meta(wf, proc)
    state = _workflow_state_meta(wf.state)
    profile = payload.get("profile", {})
    return {
        "id": wf.id,
        "process_key": wf.process_key,
        "process_label": wf.label,
        "category": profile.get("category") or _approval_category(wf.process_key, wf.label),
        "title": wf.title,
        "reference_code": profile.get("reference_code") or "",
        "initiator_id": wf.initiator_id,
        "initiator": wf.initiator_name,
        "amount": wf.amount,
        "stage": stage,
        "state": state,
        "received_on": wf.created_at.isoformat(),
        "updated_at": wf.updated_at.isoformat() if wf.updated_at else wf.created_at.isoformat(),
        "semester_key": profile.get("semester_key") or "",
        "semester_label": profile.get("semester_label") or "",
        "notes": profile.get("notes") or "",
        "workflow": payload,
    }


def _chairman_process_options():
    return [{
        "key": proc["key"],
        "label": proc["label"],
        "amount": proc.get("amount", False),
        "chain": proc.get("chain", []),
        "escalation": proc.get("escalation", ""),
        "category": _approval_category(proc["key"], proc["label"]),
    } for proc in APPROVAL_MATRIX]


def _visible_page_numbers(page: int, total_pages: int):
    start = max(1, page - 2)
    end = min(total_pages, start + 4)
    start = max(1, end - 4)
    return list(range(start, end + 1))


@app.get("/api/workflows")
def list_workflows(scope: str = "all", ctx=Depends(non_front_office), s=Depends(db)):
    q = s.query(WorkflowInstance).filter(WorkflowInstance.tenant_id == ctx.get("tenant_id", TENANT))
    candidate_limit = 250
    if scope == "mine":
        q = q.filter(WorkflowInstance.initiator_id == ctx["sub"])
        rows = q.order_by(desc(WorkflowInstance.updated_at)).limit(100).all()
    elif scope == "inbox":
        candidates = q.order_by(desc(WorkflowInstance.updated_at)).limit(candidate_limit).all()
        candidate_ids = [row.id for row in candidates]
        approved_ids = {row[0] for row in s.query(Approval.workflow_id).filter(
            Approval.actor_id == ctx["sub"], Approval.workflow_id.in_(candidate_ids)).all()} if candidate_ids else set()
        rows = [row for row in candidates if _workflow_actionable_by(
            s, row, _workflow_process(row.process_key), ctx, approved_ids)]
        delegated = active_delegations_for(s, ctx["sub"])
        if delegated:
            seen = {row.id for row in rows}
            for wf in candidates:
                if wf.id in seen:
                    continue
                if _delegation_matches_workflow(delegated, wf, ctx.get("scope_level", "individual")):
                    rows.append(wf)
                    seen.add(wf.id)
        rows = sorted(rows, key=lambda item: item.updated_at or item.created_at, reverse=True)[:100]
    else:
        # Campus executives can have a large tenant workflow history.  Scope
        # in SQL before applying the remaining policy visibility checks.
        if ctx.get("office_n") in {3, 4} and ctx.get("scope_level") == "campus":
            q = q.filter(WorkflowInstance.scope_level == "campus",
                         or_(WorkflowInstance.scope_ref == ctx.get("scope_ref"),
                             WorkflowInstance.scope_ref == ""))
        candidates = q.order_by(desc(WorkflowInstance.updated_at)).limit(candidate_limit).all()
        candidate_ids = [row.id for row in candidates]
        approved_ids = {row[0] for row in s.query(Approval.workflow_id).filter(
            Approval.actor_id == ctx["sub"], Approval.workflow_id.in_(candidate_ids)).all()} if candidate_ids else set()
        rows = [row for row in candidates if _workflow_visible_to(
            s, row, _workflow_process(row.process_key), ctx, approved_ids)][:100]
    workflow_ids = [wf.id for wf in rows]
    approvals_by_workflow = {}
    profiles_by_workflow = {}
    corrections_by_workflow = {}
    if workflow_ids:
        for approval in (s.query(Approval).filter(Approval.workflow_id.in_(workflow_ids))
                         .order_by(Approval.workflow_id, Approval.created_at).all()):
            approvals_by_workflow.setdefault(approval.workflow_id, []).append(approval)
        profiles_by_workflow = {profile.workflow_id: profile for profile in s.query(WorkflowProfile).filter(
                                WorkflowProfile.workflow_id.in_(workflow_ids)).all()}
        corrections = (s.query(D.AttendanceCorrectionRequest, D.Student.name)
                       .outerjoin(D.Student, (D.Student.id == D.AttendanceCorrectionRequest.student_id)
                                  & (D.Student.tenant_id == D.AttendanceCorrectionRequest.tenant_id))
                       .filter(D.AttendanceCorrectionRequest.workflow_instance_id.in_(workflow_ids),
                               D.AttendanceCorrectionRequest.tenant_id == ctx.get('tenant_id', TENANT)).all())
        corrections_by_workflow = {row.workflow_instance_id: {'id': row.id, 'student': name or row.student_id}
                                   for row, name in corrections}
    prefetched = {"approvals": approvals_by_workflow, "profiles": profiles_by_workflow,
                  "corrections": corrections_by_workflow,
                  "approved_ids": approved_ids if "approved_ids" in locals() else set()}
    out = []
    for wf in rows:
        proc = next((p for p in APPROVAL_MATRIX if p["key"] == wf.process_key), None)
        out.append(_wf_payload(s, wf, proc, ctx, prefetched, list_view=True))
    return {"workflows": out}


@app.get("/api/workflows/{wid}")
def get_workflow(wid: str, ctx=Depends(non_front_office), s=Depends(db)):
    wf = s.query(WorkflowInstance).get(wid)
    if not wf or wf.tenant_id != ctx.get("tenant_id", TENANT):
        raise HTTPException(404, "Not found")
    proc = next((p for p in APPROVAL_MATRIX if p["key"] == wf.process_key), None)
    if not _workflow_visible_to(s, wf, proc, ctx):
        raise HTTPException(403, "Workflow is outside your scope")
    return _wf_payload(s, wf, proc, ctx)


class ChairmanStartWF(BaseModel):
    process_key: str
    title: str
    semester_key: str = ""
    semester_label: str = ""
    notes: str = ""
    amount: float | None = None


@app.get("/api/approvals/chairman")
def chairman_approvals(
    tab: str = "inbox",
    semester: str = "all",
    status: str = "all",
    stage: str = "all",
    process: str = "all",
    q: str = "",
    page: int = 1,
    page_size: int = 5,
    ctx=Depends(auth),
    s=Depends(db),
):
    if ctx["office_n"] != 1:
        raise HTTPException(403, "This approvals dashboard is available only in the chairman workspace")

    page = max(1, page)
    page_size = min(20, max(5, page_size))

    rows = (s.query(WorkflowInstance)
            .join(WorkflowProfile, WorkflowProfile.workflow_id == WorkflowInstance.id)
            .order_by(desc(WorkflowInstance.updated_at)).all())
    workflow_rows = [(wf, _workflow_process(wf.process_key)) for wf in rows]
    mapped = [_chairman_request_row(s, wf) for wf, _ in workflow_rows]
    inbox_rows = [mapped[index] for index, (wf, proc) in enumerate(workflow_rows) if _chairman_can_review(proc, wf)]
    mine_rows = [row for row in mapped if row["initiator_id"] == ctx["sub"]]

    selected_tab = tab if tab in ("inbox", "mine", "all") else "inbox"
    if selected_tab == "mine":
        scoped = mine_rows
    elif selected_tab == "all":
        scoped = mapped
    else:
        scoped = inbox_rows

    query = (q or "").strip().lower()
    filtered = []
    for row in scoped:
        if semester != "all" and row["semester_key"] != semester:
            continue
        if status != "all" and row["state"]["key"] != status:
            continue
        if stage != "all" and row["stage"]["key"] != stage:
            continue
        if process != "all" and row["process_key"] != process:
            continue
        haystack = " ".join([
            row["process_label"], row["category"], row["title"], row["reference_code"],
            row["initiator"], row["semester_label"], row["notes"],
        ]).lower()
        if query and query not in haystack:
            continue
        filtered.append(row)

    total = len(filtered)
    total_pages = max(1, (total + page_size - 1) // page_size)
    page = min(page, total_pages)
    start_index = (page - 1) * page_size
    page_rows = filtered[start_index:start_index + page_size]
    month_key = datetime.utcnow().strftime("%Y-%m")

    approved_this_month = sum(
        1 for row in mapped
        if row["state"]["key"] in ("approved", "executed") and row["updated_at"].startswith(month_key)
    )
    rejected_this_month = sum(
        1 for row in mapped
        if row["state"]["key"] == "rejected" and row["updated_at"].startswith(month_key)
    )
    under_review_count = sum(
        1 for row in mapped if row["state"]["key"] in ("submitted", "under_review", "reviewed", "escalated")
    )

    semester_pairs = sorted(
        {(row["semester_key"], row["semester_label"]) for row in mapped if row["semester_key"]},
        key=lambda item: item[0],
        reverse=True,
    )
    semester_options = [{"key": "all", "label": "All Semesters"}] + [
        {"key": key, "label": label} for key, label in semester_pairs
    ]

    status_options = [{"key": "all", "label": "All Status"}]
    seen_status = set()
    for row in mapped:
        state_key = row["state"]["key"]
        if state_key in seen_status:
            continue
        seen_status.add(state_key)
        status_options.append({"key": state_key, "label": row["state"]["label"]})

    stage_options = [{"key": "all", "label": "All Stages"}]
    seen_stage = set()
    for row in mapped:
        stage_key = row["stage"]["key"]
        if stage_key in seen_stage:
            continue
        seen_stage.add(stage_key)
        stage_options.append({"key": stage_key, "label": row["stage"]["label"]})

    process_options = [{"key": "all", "label": "All Processes"}]
    seen_process = set()
    for row in mapped:
        if row["process_key"] in seen_process:
            continue
        seen_process.add(row["process_key"])
        process_options.append({"key": row["process_key"], "label": row["process_label"]})

    fallback_semester = _semester_meta_for_date(datetime.utcnow())
    return {
        "title": "Approvals",
        "subtitle": "Every request runs through the approval chain — permission, limit, delegation, workflow-state and segregation of duties, then audit.",
        "summary": {
            "pending": len(inbox_rows),
            "approved": approved_this_month,
            "rejected": rejected_this_month,
            "under_review": under_review_count,
        },
        "tabs": [
            {"key": "inbox", "label": "My office inbox", "count": len(inbox_rows)},
            {"key": "mine", "label": "My requests", "count": len(mine_rows)},
            {"key": "all", "label": "All workflows", "count": len(mapped)},
        ],
        "filters": {
            "semesters": semester_options,
            "statuses": status_options,
            "stages": stage_options,
            "processes": process_options,
        },
        "form": {
            "processes": _chairman_process_options(),
            "semesters": semester_options[1:] or [fallback_semester],
        },
        "requests": page_rows,
        "pagination": {
            "page": page,
            "page_size": page_size,
            "total": total,
            "total_pages": total_pages,
            "visible_pages": _visible_page_numbers(page, total_pages),
            "showing_from": (start_index + 1) if total else 0,
            "showing_to": min(total, start_index + len(page_rows)),
        },
        "selected": {
            "tab": selected_tab,
            "semester": semester,
            "status": status,
            "stage": stage,
            "process": process,
            "query": q,
        },
        "can_initiate": rbac_for(ctx["office_n"], office(ctx["office_n"])["level"], "create") != A.NOT_ALLOWED,
    }


@app.post("/api/approvals/chairman/initiate")
def initiate_chairman_request(body: ChairmanStartWF, ctx=Depends(auth), s=Depends(db)):
    if ctx["office_n"] != 1:
        raise HTTPException(403, "This request form is available only in the chairman workspace")
    semester_meta = _semester_meta_from_key(body.semester_key, datetime.utcnow())
    wf, proc = _start_workflow_record(
        s,
        ctx,
        body.process_key,
        body.title,
        body.amount,
        semester_key=body.semester_key or semester_meta["key"],
        semester_label=body.semester_label or semester_meta["label"],
        notes=(body.notes or "").strip(),
    )
    return {"workflow": _wf_payload(s, wf, proc)}


# --------------------------------------------------------------------------- #
#  Delegation (Document §2, §12) — time-bound, scoped, revocable, audited      #
# --------------------------------------------------------------------------- #
class DelegateIn(BaseModel):
    to_username: str
    authority: str = "*"
    days: int = 7
    limit: float | None = None
    reason: str = ""


@app.post("/api/delegations")
def create_delegation(body: DelegateIn, ctx=Depends(non_front_office), s=Depends(db)):
    o = office(ctx["office_n"])
    can = rbac_for(ctx["office_n"], o["level"], "delegate")
    if can in (A.NOT_ALLOWED,):
        raise HTTPException(403, "This office cannot delegate authority")
    target = s.query(User).filter(User.username == body.to_username).first()
    if not target:
        raise HTTPException(404, "Target user not found")
    u = s.query(User).get(ctx["sub"])
    p = s.query(Person).get(u.person_id)
    d = Delegation(id=uid(), tenant_id=TENANT, from_user=u.id, to_user=target.id,
                   authority=body.authority, scope_ref=ctx.get("scope_ref", "scope_global"),
                   limit=body.limit, start=datetime.utcnow(),
                   end=datetime.utcnow() + timedelta(days=body.days),
                   status="active", reason=body.reason)
    s.add(d)
    s.commit()
    write_audit(s, u.id, p.name if p else u.username, ctx["office_n"],
                "delegation.create", f"deleg:{d.id}", "", "active",
                f"Delegated {body.authority} to {body.to_username} for {body.days}d")
    notify(s, target.id, "Authority delegated to you",
           f"You received '{body.authority}' authority for {body.days} days", "action")
    return _deleg_payload(s, d)


@app.get("/api/delegations")
def list_delegations(ctx=Depends(non_front_office), s=Depends(db)):
    rows = (s.query(Delegation)
            .filter(or_(Delegation.from_user == ctx["sub"], Delegation.to_user == ctx["sub"]))
            .order_by(desc(Delegation.created_at)).all())
    return {"delegations": [_deleg_payload(s, d) for d in rows]}


@app.post("/api/delegations/{did}/revoke")
def revoke_delegation(did: str, ctx=Depends(non_front_office), s=Depends(db)):
    d = s.query(Delegation).get(did)
    if not d:
        raise HTTPException(404, "Not found")
    if d.from_user != ctx["sub"]:
        raise HTTPException(403, "Only the grantor can revoke")
    d.status = "revoked"
    s.commit()
    u = s.query(User).get(ctx["sub"])
    p = s.query(Person).get(u.person_id)
    write_audit(s, u.id, p.name if p else u.username, ctx["office_n"],
                "delegation.revoke", f"deleg:{d.id}", "active", "revoked",
                "Revoked — stops immediately")
    return _deleg_payload(s, d)


def _deleg_payload(s, d):
    return _delegation_payload(s, d)


# --------------------------------------------------------------------------- #
#  Authority check (Document §7 step 8) — live "may I?" probe for the UI       #
# --------------------------------------------------------------------------- #
class DelegationAttachmentIn(BaseModel):
    name: str = ""
    mime_type: str = ""
    size: int | None = None
    data_b64: str = ""


class ChairmanDelegationIn(BaseModel):
    subject: str
    policy_type_key: str
    new_policy_type: str = ""
    description: str = ""
    to_user_id: str
    delegation_scope_key: str
    access_key: str
    start: str
    end: str
    delegated_to_type: str = ""
    limit: float | None = None
    review_frequency_key: str = ""
    notes: str = ""
    attachment: DelegationAttachmentIn | None = None


def _chairman_delegation_form(s):
    policies = (s.query(DelegationPolicy)
                .filter(DelegationPolicy.active == True)
                .order_by(DelegationPolicy.sort_order, DelegationPolicy.subject).all())
    scope_options = _delegation_options(s, "delegation_scope")
    access_options = _delegation_options(s, "delegation_access")
    review_options = _delegation_options(s, "review_frequency")
    policy_type_options = _delegation_options(s, "policy_type")
    return {
        "policy_templates": [{
            "key": row.policy_key,
            "policy_type": row.policy_type,
            "subject": row.subject,
            "authority": row.authority,
            "action": row.action,
            "resource_scope": row.resource_scope,
            "default_limit": row.default_limit,
            "delegated_to_type_default": row.delegated_to_type_default,
            "icon": row.icon,
        } for row in policies],
        "policy_types": [_delegation_option_payload(row) for row in policy_type_options] + [
            {"key": "__new__", "label": "Add new policy type", "description": "Create a new policy type for this delegation"},
        ],
        "delegation_scopes": [_delegation_option_payload(row) for row in scope_options],
        "access_levels": [_delegation_option_payload(row) for row in access_options],
        "review_frequencies": [_delegation_option_payload(row) for row in review_options],
        "recipients": _delegation_recipient_options(s),
        "subject_suggestions": [{
            "subject": row.subject,
            "policy_type": row.policy_type,
            "policy_type_key": slug(row.policy_type or ""),
            "access_key": row.authority,
            "scope_key": (_delegation_option_by_description(s, "delegation_scope", row.resource_scope).option_key
                          if _delegation_option_by_description(s, "delegation_scope", row.resource_scope) else ""),
            "default_limit": row.default_limit,
            "description": "",
            "delegated_to_type_default": row.delegated_to_type_default,
        } for row in policies],
        "defaults": {
            "start": datetime.utcnow().date().isoformat(),
            "end": (datetime.utcnow().date() + timedelta(days=120)).isoformat(),
            "review_frequency_key": "none",
        },
    }


def _delegation_overlaps_range(row: dict, start: str = "", end: str = ""):
    if not start and not end:
        return True
    row_start = datetime.fromisoformat(row["start"]).date() if row.get("start") else None
    row_end = datetime.fromisoformat(row["end"]).date() if row.get("end") else None
    query_start = datetime.fromisoformat(start).date() if start else row_start
    query_end = datetime.fromisoformat(end).date() if end else row_end
    if row_start is None or row_end is None or query_start is None or query_end is None:
        return True
    return row_start <= query_end and row_end >= query_start


@app.get("/api/delegations/chairman")
def chairman_delegations(
    tab: str = "all",
    policy_type: str = "all",
    delegated_to: str = "all",
    status: str = "all",
    start: str = "",
    end: str = "",
    q: str = "",
    page: int = 1,
    page_size: int = 5,
    ctx=Depends(auth),
    s=Depends(db),
):
    if ctx["office_n"] != 1:
        raise HTTPException(403, "This delegation workspace is available only in the chairman login")

    page = max(1, page)
    page_size = min(20, max(5, page_size))

    rows = (s.query(Delegation)
            .filter(Delegation.from_user == ctx["sub"])
            .order_by(desc(Delegation.created_at)).all())
    mapped = [_delegation_payload(s, row) for row in rows]

    tabs = {
        "all": mapped,
        "active": [row for row in mapped if row["status_meta"]["key"] == "active"],
        "expiring": [row for row in mapped if row["status_meta"]["key"] == "expiring_soon"],
        "inactive": [row for row in mapped if row["status_meta"]["key"] in ("expired", "revoked")],
    }
    selected_tab = tab if tab in tabs else "all"
    scoped = tabs[selected_tab]

    query = (q or "").strip().lower()
    filtered = []
    for row in scoped:
        if policy_type != "all" and row["policy_type"] != policy_type:
            continue
        if delegated_to != "all" and row["to_user_id"] != delegated_to:
            continue
        if status != "all" and row["status_meta"]["key"] != status:
            continue
        if not _delegation_overlaps_range(row, start, end):
            continue
        haystack = " ".join([
            row["policy_type"], row["subject"], row["reference_code"], row["to_name"],
            row["to_role"], row["to_office"], row["authority_label"], row["reason"],
            row.get("description", ""), row.get("notes", ""), row.get("resource_scope_label", ""),
        ]).lower()
        if query and query not in haystack:
            continue
        filtered.append(row)

    total = len(filtered)
    total_pages = max(1, (total + page_size - 1) // page_size)
    page = min(page, total_pages)
    start_index = (page - 1) * page_size
    page_rows = filtered[start_index:start_index + page_size]

    form = _chairman_delegation_form(s)
    recipient_map = {item["id"]: item for item in form["recipients"]}
    policy_pairs = {row["policy_type"] for row in mapped if row["policy_type"]}
    policy_pairs.update(item["label"] for item in form["policy_types"] if item["key"] != "__new__")
    status_map = {}
    for row in mapped:
        status_map[row["status_meta"]["key"]] = row["status_meta"]["label"]

    return {
        "title": "Delegation",
        "subtitle": "Create policies and delegate authority to specific offices or staff. Delegated authority is time-bound, scoped, revocable and auditable.",
        "summary": {
            "total": len(mapped),
            "active": len(tabs["active"]),
            "expiring": len(tabs["expiring"]),
            "inactive": len(tabs["inactive"]),
        },
        "tabs": [
            {"key": "all", "label": "All Delegations", "count": len(tabs["all"])},
            {"key": "active", "label": "Active", "count": len(tabs["active"])},
            {"key": "expiring", "label": "Expiring Soon", "count": len(tabs["expiring"])},
            {"key": "inactive", "label": "Expired / Revoked", "count": len(tabs["inactive"])},
        ],
        "filters": {
            "policy_types": [{"key": "all", "label": "All"}] + [
                {"key": entry, "label": entry} for entry in sorted(policy_pairs)
            ],
            "delegated_to": [{"key": "all", "label": "All"}] + [
                {"key": key, "label": value["label"]} for key, value in recipient_map.items()
            ],
            "statuses": [{"key": "all", "label": "All"}] + [
                {"key": key, "label": label} for key, label in status_map.items()
            ],
        },
        "form": form,
        "delegations": page_rows,
        "pagination": {
            "page": page,
            "page_size": page_size,
            "total": total,
            "total_pages": total_pages,
            "visible_pages": _visible_page_numbers(page, total_pages),
            "showing_from": (start_index + 1) if total else 0,
            "showing_to": min(total, start_index + len(page_rows)),
        },
        "selected": {
            "tab": selected_tab,
            "policy_type": policy_type,
            "delegated_to": delegated_to,
            "status": status,
            "start": start,
            "end": end,
            "query": q,
        },
    }


@app.get("/api/frontdesk/delegations")
def frontdesk_delegations(ctx=Depends(auth), s=Depends(db)):
    """Read-only delegation register for the Front Desk workspace."""
    if ctx["office_n"] != 35:
        raise HTTPException(403, "Front Office access required")
    rows = s.query(Delegation).order_by(desc(Delegation.created_at)).all()
    delegations = []
    for row in rows:
        payload = _delegation_payload(s, row)
        # Attachments may contain internal material and are not exposed in this view.
        payload["attachment"] = None
        delegations.append(payload)
    return {"delegations": delegations, "read_only": True}


@app.post("/api/delegations/chairman")
def create_chairman_delegation(body: ChairmanDelegationIn, ctx=Depends(auth), s=Depends(db)):
    if ctx["office_n"] != 1:
        raise HTTPException(403, "This delegation form is available only in the chairman login")

    subject = (body.subject or "").strip()
    if not subject:
        raise HTTPException(400, "Enter a policy or delegation subject")

    policy_type_row = _resolve_delegation_policy_type(s, body.policy_type_key, body.new_policy_type)
    if not policy_type_row:
        raise HTTPException(400, "Choose or create a policy type")

    scope_row = (s.query(DelegationOption)
                 .filter(DelegationOption.group_key == "delegation_scope",
                         DelegationOption.option_key == body.delegation_scope_key,
                         DelegationOption.active == True).first())
    if not scope_row:
        raise HTTPException(404, "Delegation scope not found")

    access_row = (s.query(DelegationOption)
                  .filter(DelegationOption.group_key == "delegation_access",
                          DelegationOption.option_key == body.access_key,
                          DelegationOption.active == True).first())
    if not access_row:
        raise HTTPException(404, "Delegated access not found")

    review_row = None
    if body.review_frequency_key and body.review_frequency_key != "none":
        review_row = (s.query(DelegationOption)
                      .filter(DelegationOption.group_key == "review_frequency",
                              DelegationOption.option_key == body.review_frequency_key,
                              DelegationOption.active == True).first())
        if not review_row:
            raise HTTPException(404, "Review frequency not found")

    target = s.query(User).get(body.to_user_id)
    if not target:
        raise HTTPException(404, "Recipient not found")
    if target.id == ctx["sub"]:
        raise HTTPException(400, "The chairman cannot delegate authority to the same login")

    try:
        start_at = datetime.fromisoformat(body.start)
        end_at = datetime.fromisoformat(f"{body.end}T23:59:59")
    except Exception:
        raise HTTPException(400, "Enter a valid delegation date range")
    if end_at < start_at:
        raise HTTPException(400, "Delegation end date must be after the start date")

    attachment = body.attachment or DelegationAttachmentIn()
    attachment_name = (attachment.name or "").strip()
    attachment_mime = (attachment.mime_type or "").strip()
    attachment_data = (attachment.data_b64 or "").strip()
    attachment_size = attachment.size
    if attachment_name:
        if not attachment_name.lower().endswith((".pdf", ".doc", ".docx")):
            raise HTTPException(400, "Only PDF, DOC or DOCX attachments are supported")
        if attachment_size and attachment_size > 10 * 1024 * 1024:
            raise HTTPException(400, "Attachments must be 10MB or smaller")
        if not attachment_data:
            raise HTTPException(400, "The attachment payload is incomplete")

    u = s.query(User).get(ctx["sub"])
    p = s.query(Person).get(u.person_id)
    delegated_to_type = (body.delegated_to_type or ("Office" if target.office_n <= 10 else "Individual")).strip() or "Individual"
    description = (body.description or "").strip()
    notes = (body.notes or "").strip()
    reason = notes or description or f"{subject} delegated to {target.username}"
    normalized_limit = body.limit if body.limit is not None else None

    policy = (s.query(DelegationPolicy)
              .filter(func.lower(DelegationPolicy.policy_type) == policy_type_row.label.lower(),
                      func.lower(DelegationPolicy.subject) == subject.lower(),
                      DelegationPolicy.authority == access_row.option_key,
                      DelegationPolicy.resource_scope == (scope_row.description or "*"),
                      DelegationPolicy.active == True)
              .first())
    if not policy:
        policy = DelegationPolicy(
            id=uid(),
            tenant_id=TENANT,
            policy_key=_delegation_policy_key(s, policy_type_row.label, subject),
            policy_type=policy_type_row.label,
            subject=subject,
            authority=access_row.option_key,
            action=_delegation_action_for_access(access_row.option_key),
            resource_scope=scope_row.description or "*",
            default_limit=normalized_limit,
            delegated_to_type_default=delegated_to_type,
            icon=_delegation_icon_for_type(policy_type_row.label),
            sort_order=((s.query(func.max(DelegationPolicy.sort_order)).scalar() or 0) + 1),
            active=True,
            created_at=datetime.utcnow(),
            updated_at=datetime.utcnow(),
        )
        s.add(policy)
        s.flush()

    d = Delegation(
        id=uid(), tenant_id=TENANT, from_user=u.id, to_user=target.id,
        authority=policy.authority or policy.action or "approve",
        scope_ref=ctx.get("scope_ref", "scope_global"),
        limit=normalized_limit if normalized_limit is not None else policy.default_limit,
        start=start_at, end=end_at, status="active", reason=reason,
    )
    s.add(d)
    s.flush()

    profile = DelegationProfile(
        id=f"profile_{d.id}",
        tenant_id=TENANT,
        delegation_id=d.id,
        policy_key=policy.policy_key,
        policy_type=policy.policy_type,
        subject=policy.subject,
        reference_code=_delegation_reference_code(s, policy.policy_type),
        delegated_to_type=delegated_to_type,
        created_at=datetime.utcnow(),
        updated_at=datetime.utcnow(),
    )
    s.add(profile)

    context_row = DelegationContext(
        id=f"context_{d.id}",
        tenant_id=TENANT,
        delegation_id=d.id,
        policy_description=description,
        scope_key=scope_row.option_key,
        scope_label=scope_row.label,
        access_key=access_row.option_key,
        access_label=access_row.label,
        review_frequency_key=review_row.option_key if review_row else "none",
        review_frequency_label=review_row.label if review_row else "None",
        notes=notes,
        attachment_name=attachment_name,
        attachment_mime_type=attachment_mime,
        attachment_size=attachment_size,
        attachment_data=attachment_data,
        created_at=datetime.utcnow(),
        updated_at=datetime.utcnow(),
    )
    s.add(context_row)
    s.commit()

    payload = _delegation_payload(s, d)
    write_audit(
        s, u.id, p.name if p else u.username, ctx["office_n"],
        "delegation.create", f"deleg:{d.id}", "", payload["status_meta"]["key"],
        f"Delegated {policy.subject} to {target.username} from {body.start} to {body.end}",
    )
    notify(
        s, target.id, "Authority delegated to you",
        f"{policy.subject} is now delegated to your login from {body.start} to {body.end}.",
        "action",
    )
    return {"delegation": payload}


class CheckIn(BaseModel):
    action: str
    resource: str = "*"
    amount: float | None = None


@app.post("/api/authz/check")
def authz_check(body: CheckIn, ctx=Depends(auth), s=Depends(db)):
    o = office(ctx["office_n"])
    rbac = rbac_for(ctx["office_n"], o["level"], body.action if body.action in VERBS else "view")
    resource = body.resource.strip().lower().replace(" ", "_")
    if ctx["office_n"] == 35 and resource in FRONT_OFFICE_REMOVED_RESOURCES:
        return {
            "rbac_authority": A.NOT_ALLOWED,
            "outcome": A.DENY,
            "reason": f"{body.resource} is not available to Front Office",
            "authority": A.NOT_ALLOWED,
            "escalate_to": None,
        }
    dec = authorize(ctx=ctx, action=body.action, resource=body.resource,
                    rbac_authority=rbac, amount=body.amount,
                    active_delegation=active_delegations_for(s, ctx["sub"]),
                    target_scope_level=ctx.get("scope_level", "individual"))
    d = dec.as_dict()
    return {"rbac_authority": rbac, **d}


@app.get("/api/authz/my-permissions")
def my_permissions(ctx=Depends(auth), s=Depends(db)):
    o = office(ctx["office_n"])
    granted = [{"verb": v, "authority": rbac_for(ctx["office_n"], o["level"], v)}
               for v in VERBS
               if rbac_for(ctx["office_n"], o["level"], v) != NOT_ALLOWED]
    scope_limits = APPROVAL_LIMITS.get(ctx["scope_level"], {})
    lim = max(scope_limits.values()) if scope_limits else None
    return {"office": o["name"], "level": o["level"],
            "scope_level": ctx["scope_level"],
            "approval_limit": lim,
            "all_verbs": list(VERBS),
            "permissions": granted}


# --------------------------------------------------------------------------- #
#  Notifications                                                               #
# --------------------------------------------------------------------------- #
@app.get("/api/notifications")
def get_notifications(ctx=Depends(auth), s=Depends(db)):
    # Front Office notification types are introduced with its approved modules.
    # Until then, do not leak unrelated institutional workflow notifications.
    if ctx["office_n"] == 35:
        return {"notifications": [], "unread": 0}
    filters = (Notification.tenant_id == ctx.get("tenant_id", TENANT),
               Notification.user_id == ctx["sub"])
    # Fetch the visible notifications and unread total in one database round
    # trip. This is a frequently polled endpoint and previously issued two
    # remote PostgreSQL queries per poll.
    unread_total = s.query(func.count(Notification.id)).filter(*filters, Notification.read == False).scalar_subquery()
    rows = (s.query(Notification, unread_total.label("unread_total")).filter(*filters)
            .order_by(desc(Notification.created_at)).limit(50).all())
    unread = int(rows[0].unread_total or 0) if rows else 0
    return {"notifications": [{"id": n.id, "severity": n.severity, "title": n.title,
                               "body": n.body, "read": n.read,
                               "at": n.created_at.isoformat()} for n, _ in rows],
            "unread": unread}


@app.post("/api/notifications/{nid}/read")
def read_notification(nid: str, ctx=Depends(auth), s=Depends(db)):
    n = s.query(Notification).get(nid)
    if n and n.user_id == ctx["sub"]:
        n.read = True
        s.commit()
    return {"ok": True}


# --------------------------------------------------------------------------- #
#  Audit (Document §2, §12) — with hash-chain verifier (Gap #7)               #
# --------------------------------------------------------------------------- #
@app.get("/api/audit")
def get_audit(limit: int = 60, ctx=Depends(non_front_office), s=Depends(db)):
    rows = (s.query(AuditLog)
            .filter(AuditLog.tenant_id == ctx.get("tenant_id", TENANT))
            .order_by(desc(AuditLog.id))
            .limit(limit)
            .all())
    return {"entries": [{"id": r.id, "actor": r.actor_name or r.actor, "office_n": r.office_n,
                         "campus": ctx.get("scope_ref", "") if ctx.get("office_n") == 4 else "",
                         "action": r.action, "entity": r.entity, "new_state": r.new_state,
                         "outcome": r.new_state, "reason": r.reason, "auth_level": r.auth_level,
                         "hash": r.hash, "prev_hash": r.prev_hash,
                         "at": r.created_at.isoformat()} for r in rows]}


@app.get("/api/audit/verify")
def verify_audit(ctx=Depends(non_front_office), s=Depends(db)):
    rows = (s.query(AuditLog)
            .filter(AuditLog.tenant_id == ctx.get("tenant_id", TENANT))
            .order_by(AuditLog.id)
            .all())
    prev = "0" * 64
    broken = None
    for r in rows:
        rec = {"actor": r.actor, "action": r.action, "entity": r.entity, "new_state": r.new_state}
        expect = audit_hash(prev, rec)
        if r.prev_hash != prev or r.hash != expect:
            broken = r.id
            break
        prev = r.hash
    return {"chain_length": len(rows), "count": len(rows),
            "intact": broken is None, "broken_at": broken}


# --------------------------------------------------------------------------- #
#  Dashboard aggregate                                                         #
# --------------------------------------------------------------------------- #
@app.get("/api/dashboard")
def dashboard(ctx=Depends(non_front_office), s=Depends(db)):
    tenant_id = ctx.get("tenant_id", TENANT)
    o = office(ctx["office_n"])
    mine = (s.query(WorkflowInstance)
            .filter(WorkflowInstance.tenant_id == tenant_id, WorkflowInstance.initiator_id == ctx["sub"]))
    inbox = (s.query(WorkflowInstance)
             .filter(WorkflowInstance.tenant_id == tenant_id,
                     WorkflowInstance.office_n == ctx["office_n"],
                     WorkflowInstance.state.in_(["submitted", "under_review", "reviewed", "escalated"])))
    pending = (s.query(WorkflowInstance)
               .filter(WorkflowInstance.tenant_id == tenant_id,
                       WorkflowInstance.state.in_(["submitted", "under_review", "reviewed"])))
    approved = (s.query(WorkflowInstance)
                .filter(WorkflowInstance.tenant_id == tenant_id,
                        WorkflowInstance.state == "approved"))
    escalated = (s.query(WorkflowInstance)
                .filter(WorkflowInstance.tenant_id == tenant_id,
                        WorkflowInstance.state == "escalated"))
    unread = (s.query(Notification)
              .filter(Notification.tenant_id == tenant_id,
                      Notification.user_id == ctx["sub"],
                      Notification.read == False))
    # processes this office owns
    owned = [p for p in APPROVAL_MATRIX if p["office_n"] == ctx["office_n"]]
    return {
        "office": o["name"], "level": o["level"],
        "kpis": {"my_requests": mine.count(), "inbox": inbox.count(), "pending_all": pending.count(),
                 "approved": approved.count(), "escalated": escalated.count(), "unread": unread.count()},
        "owned_processes": owned,
        "workflows_by_state": _wf_state_counts(s, tenant_id),
    }


def _wf_state_counts(s, tenant_id: str | None = None):
    query = s.query(WorkflowInstance.state, func.count(WorkflowInstance.id)).group_by(WorkflowInstance.state)
    if tenant_id is not None:
        query = query.filter(WorkflowInstance.tenant_id == tenant_id)
    rows = query.all()
    return {state: cnt for state, cnt in rows}


@app.get("/api/health")
def health():
    return {"status": "ok", "service": "ICMS", "time": datetime.utcnow().isoformat()}
