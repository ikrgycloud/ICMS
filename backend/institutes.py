"""Database-per-institute provisioning for the dedicated Super Admin role."""
import logging
import base64
import binascii
import json
import os
import re
import uuid
from datetime import datetime, timedelta
from contextlib import contextmanager
from pathlib import Path
from threading import Lock
from collections import OrderedDict

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator, ConfigDict
from sqlalchemy import create_engine, update, text, and_, or_
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from database import engine, DATABASE_URL, HERE, TENANT, OFFICES, LEVELS, office, SUPER_ADMIN_ROLE
from models import (Base, Tenant, OrgScope, Permission, Role, RolePermission,
                    ApprovalLimit, User, Person, Designation, UserRole, AuthorityMembership, Notification, OutboundEmail)
from institute_models import RegistryBase, Institute, EmployeeDirectory
from tenancy_context import database_id, database_engine, institute_name
from authority import VERBS, secure_pwhash, issue_token
from matrices import rbac_for, APPROVAL_LIMITS
from core import auth, write_audit
from email_notifications import queue_email, SMTPSettings, valid_address, workspace_url
import domain_models as D
from employee_onboarding import EMPLOYMENT_TYPES, CATEGORY_OFFICES, validate_employment

router = APIRouter(prefix="/api/institutes", tags=["Institute management"])
ControlSession = sessionmaker(bind=engine, expire_on_commit=False)
_engines = OrderedDict()
_engine_lock = Lock()
logger = logging.getLogger("icms.institutes")
EMPLOYEE_OFFICES = {item["n"] for item in OFFICES if 1 <= item["n"] <= 35}


def register_student_login(institute_id, user_id, username, roll_number):
    """Register login identifiers only; credentials stay in the institute database.

    A conflicting identifier is left untouched and can still be used with an
    explicit institute code. Each alias is committed independently.
    """
    from sqlalchemy.exc import IntegrityError
    for identifier in {str(username or "").strip().lower(), str(roll_number or "").strip().lower()} - {""}:
        with ControlSession() as registry:
            entry = registry.get(EmployeeDirectory, identifier)
            if entry:
                if entry.institute_id != institute_id or entry.user_id != user_id:
                    logger.warning("Student login identifier already belongs to another account")
                continue
            registry.add(EmployeeDirectory(employee_id=identifier, institute_id=institute_id, user_id=user_id))
            try:
                registry.commit()
            except IntegrityError:
                registry.rollback()
                logger.warning("Student login identifier was registered concurrently")


def primary_role(office_n):
    roles = office(office_n).get("internal_roles", [])
    if not roles:
        raise HTTPException(422, "Choose a valid employee role")
    return "HR Manager" if office_n == 24 else roles[0]


def role_index(office_n, role):
    return office(office_n)["internal_roles"].index(role)


def ensure_registry():
    RegistryBase.metadata.create_all(engine)


def institute_url(row):
    base = make_url(DATABASE_URL)
    if base.get_backend_name() == "sqlite":
        root = Path(os.environ.get("INSTITUTE_DATABASE_DIR", str(Path(HERE) / "institute-databases"))).resolve()
        root.mkdir(parents=True, exist_ok=True)
        return base.set(database=str(root / f"{row.database_name}.sqlite3"))
    if base.get_backend_name() != "postgresql":
        raise RuntimeError("Institute databases require PostgreSQL or SQLite")
    return base.set(database=row.database_name)


def institute_engine(row):
    with _engine_lock:
        if row.id not in _engines:
            url = institute_url(row)
            options = {"pool_pre_ping": True}
            if url.get_backend_name() == "sqlite":
                options["connect_args"] = {"check_same_thread": False}
            else:
                options.update(pool_size=1, max_overflow=1, pool_recycle=1800)
            _engines[row.id] = create_engine(url, **options)
        _engines.move_to_end(row.id)
        # Avoid retaining idle PostgreSQL connections for every institute ever
        # visited. Disposing a pool does not interrupt checked-out connections.
        limit = max(1, int(os.environ.get("INSTITUTE_ENGINE_CACHE_SIZE", "16")))
        while len(_engines) > limit:
            _, unused = _engines.popitem(last=False)
            unused.dispose()
        return _engines[row.id]


@contextmanager
def institute_context(row):
    tokens = (database_id.set(row.id), database_engine.set(institute_engine(row)), institute_name.set(row.name))
    try:
        yield
    finally:
        institute_name.reset(tokens[2])
        database_engine.reset(tokens[1])
        database_id.reset(tokens[0])


def provision_database(row):
    if make_url(DATABASE_URL).get_backend_name() == "postgresql":
        # The identifier is generated server-side; no user input enters this DDL.
        if not re.fullmatch(r"icms_inst_[a-f0-9]{32}", row.database_name):
            raise RuntimeError("Invalid generated database name")
        admin_url = make_url(os.environ.get("INSTITUTE_DATABASE_ADMIN_URL") or DATABASE_URL)
        admin = create_engine(admin_url, isolation_level="AUTOCOMMIT")
        try:
            with admin.connect() as conn:
                exists = conn.execute(text("SELECT 1 FROM pg_database WHERE datname=:name"), {"name": row.database_name}).scalar()
                if not exists:
                    runtime_user = make_url(DATABASE_URL).username
                    owner = f" OWNER {conn.dialect.identifier_preparer.quote_identifier(runtime_user)}" if runtime_user else ""
                    conn.execute(text(f'CREATE DATABASE "{row.database_name}"{owner}'))
        finally:
            admin.dispose()
    target = institute_engine(row)
    Base.metadata.create_all(target)
    from migrations.runner import upgrade
    upgrade(target)
    seed_reference_data(row, target)


def seed_reference_data(row, target):
    """Install policies and roles, never demo people or operational records."""
    with sessionmaker(bind=target)() as s:
        if s.get(Tenant, TENANT):
            return
        s.add(Tenant(id=TENANT, name=row.name))
        s.add(OrgScope(id="scope_global", tenant_id=TENANT, level="global", name=row.name))
        s.flush()
        s.add(OrgScope(id="scope_univ", tenant_id=TENANT, level="university", name=row.name, parent_id="scope_global"))
        s.flush()
        s.add(OrgScope(id="scope_institute", tenant_id=TENANT, level="campus", name=row.name, parent_id="scope_univ"))
        s.add(D.Campus(id="campus_institute", tenant_id=TENANT, name=row.name, code=row.code, is_active=True))
        s.add(D.School(id="school_institute", tenant_id=TENANT, name=row.name, code=row.code))
        for verb in VERBS:
            s.add(Permission(id=f"perm_{verb}", resource="*", action=verb))
        for o in OFFICES:
            for index, name in enumerate(o["internal_roles"]):
                role_id = f"role_{o['n']}_{index}"
                s.add(Role(id=role_id, tenant_id=TENANT, office_n=o["n"], name=name,
                           category=LEVELS[str(o["level"])]["name"]))
                for verb in VERBS:
                    s.add(RolePermission(id=f"rp_{o['n']}_{index}_{verb}", role_id=role_id,
                                         office_n=o["n"], action=verb, authority=rbac_for(o["n"], o["level"], verb)))
        for scope, processes in APPROVAL_LIMITS.items():
            for process, threshold in processes.items():
                s.add(ApprovalLimit(id=uuid.uuid4().hex, tenant_id=TENANT,
                                    scope_level=scope, process=process, threshold=threshold))
        s.commit()


def manager(ctx=Depends(auth)):
    # A token's office number alone is insufficient: ordinary System
    # Administrator users (office 28) must not acquire tenant-provisioning
    # power. Check the persisted, dedicated Super Admin role as well.
    with ControlSession() as s:
        user = s.get(User, ctx.get("sub"))
        is_superadmin = bool(user and user.role == SUPER_ADMIN_ROLE and user.office_n == 28)
    if database_id.get() is not None or not is_superadmin:
        raise HTTPException(403, "Only Super Admin can manage institutes and employees")
    return ctx


def owned_institute(s, institute_id, ctx, active=True):
    row = s.get(Institute, institute_id)
    if not row or row.owner_tenant_id != ctx["tenant_id"]:
        raise HTTPException(404, "Institute not found")
    if active and row.status != "active":
        raise HTTPException(409, "Institute database is not ready. Retry setup first.")
    return row


def payload(row, email_status=None):
    result = {key: getattr(row, key) for key in
            ("id", "code", "name", "location", "address", "email", "phone", "status", "created_at")}
    result["email_status"] = email_status or ("not_queued" if row.email else "not_provided")
    return result


def notify_management(session, row, title, body):
    for user in session.query(User).filter(User.tenant_id == row.owner_tenant_id,
                                          User.office_n == 28, User.role == SUPER_ADMIN_ROLE,
                                          User.status == "active").all():
        session.add(Notification(id=uuid.uuid4().hex, tenant_id=row.owner_tenant_id, user_id=user.id,
                                 severity="info" if row.status == "active" else "critical", title=title, body=body))


class InstituteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=2, max_length=200)
    location: str = Field(min_length=2, max_length=200)
    address: str = Field(default="", max_length=500)
    email: str = Field(default="", max_length=200)
    phone: str = Field(default="", max_length=40)

    @field_validator("name", "location", "address", "email", "phone", mode="before")
    @classmethod
    def trim(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("email")
    @classmethod
    def validate_email(cls, value):
        if value and not valid_address(value):
            raise ValueError("Enter a valid email address")
        return value

class EmployeeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=2, max_length=200)
    email: str = Field(default="", max_length=200)
    phone: str = Field(default="", max_length=40)
    office_n: int
    department_id: str = Field(default="", max_length=100)
    password: str = Field(min_length=8, max_length=128)

    @field_validator("name", "email", "phone", mode="before")
    @classmethod
    def trim(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("email")
    @classmethod
    def validate_email(cls, value):
        if value and not valid_address(value):
            raise ValueError("Enter a valid email address")
        return value

    @field_validator("office_n")
    @classmethod
    def office_allowed(cls, value):
        if value not in EMPLOYEE_OFFICES:
            raise ValueError("Choose a valid employee role")
        return value


class FacultyFile(BaseModel):
    kind: str = Field(min_length=1, max_length=80)
    filename: str = Field(min_length=1, max_length=255)
    content_type: str
    data: str = Field(max_length=7000000)


class FacultyRegistrationIn(EmployeeIn):
    details: dict
    documents: list[FacultyFile] = Field(max_length=20)

    @field_validator("office_n")
    @classmethod
    def office_allowed(cls, value):
        if value not in EMPLOYEE_OFFICES:
            raise ValueError("Choose a valid employee role")
        return value


class DepartmentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=2, max_length=160)
    code: str = Field(min_length=2, max_length=30)

    @field_validator("name", "code", mode="before")
    @classmethod
    def trim(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("code")
    @classmethod
    def clean_code(cls, value):
        value = value.upper()
        if not re.fullmatch(r"[A-Z0-9_-]+", value):
            raise ValueError("Department code may use letters, numbers, hyphens and underscores only")
        return value


class HODReassignmentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    new_employee_id: str = Field(min_length=1, max_length=100)
    previous_hod_office_n: int
    previous_hod_department_id: str = Field(default="", max_length=100)

    @field_validator("previous_hod_office_n")
    @classmethod
    def previous_role_allowed(cls, value):
        if value not in EMPLOYEE_OFFICES or value == 10:
            raise ValueError("Choose a non-HOD role for the previous Department Head")
        return value


class EmployeeUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=2, max_length=200)
    email: str = Field(default="", max_length=200)
    phone: str = Field(default="", max_length=40)
    office_n: int
    department_id: str = Field(default="", max_length=100)
    status: str = Field(default="active", pattern="^(active|inactive)$")

    @field_validator("office_n")
    @classmethod
    def role_allowed(cls, value):
        if value not in EMPLOYEE_OFFICES or value == 10:
            raise ValueError("Use Department Head reassignment to assign the HOD role")
        return value


@router.get("")
def list_institutes(ctx=Depends(manager)):
    with ControlSession() as s:
        rows = s.query(Institute).filter_by(owner_tenant_id=ctx["tenant_id"]).order_by(Institute.created_at).all()
        keys = [f"institute-ready:{row.id}" for row in rows]
        statuses = {mail.event_key: mail.status for mail in s.query(OutboundEmail).filter(OutboundEmail.event_key.in_(keys)).all()} if keys else {}
        return {"institutes": [payload(row, statuses.get(f"institute-ready:{row.id}")) for row in rows]}


@router.get("/workspace-options")
def workspace_options(ctx=Depends(auth)):
    if not database_id.get() or ctx.get("office_n") != 28 or ctx.get("role") != SUPER_ADMIN_ROLE:
        raise HTTPException(403, "An institute-scoped Super Admin session is required")
    with ControlSession() as s:
        rows = s.query(Institute).filter_by(owner_tenant_id=ctx["tenant_id"], status="active").order_by(Institute.name).all()
        return {"institutes": [{"id": row.id, "code": row.code, "name": row.name, "location": row.location} for row in rows]}


@router.get("/public-options")
def public_options():
    """Names/codes used by the public admission form; no private fields."""
    with ControlSession() as s:
        rows = s.query(Institute).filter_by(status="active").order_by(Institute.name).all()
        return {"institutes": [{"id": row.id, "code": row.code, "name": row.name, "location": row.location} for row in rows]}


@router.post("/workspace-options/{institute_id}/switch")
def switch_institute_workspace(institute_id: str, ctx=Depends(auth)):
    if not database_id.get() or ctx.get("office_n") != 28 or ctx.get("role") != SUPER_ADMIN_ROLE:
        raise HTTPException(403, "An institute-scoped Super Admin session is required")
    with ControlSession() as s:
        row = owned_institute(s, institute_id, ctx)
        user = s.get(User, ctx["sub"])
        if not user or user.role != SUPER_ADMIN_ROLE or user.office_n != 28 or user.status != "active":
            raise HTTPException(403, "Super Admin access required")
    with institute_context(row):
        token = issue_token(user.id, user.tenant_id, user.office_n, user.role, "institute", row.id, ctx.get("auth_level", "mfa"))
    return {"token": token, "institute": {"id": row.id, "name": row.name, "code": row.code}}


@router.get("/email-status")
def email_status(ctx=Depends(manager)):
    settings = SMTPSettings.current()
    return {"configured": settings.configured, "enabled": settings.enabled,
            "message": "Email notifications are enabled. Delivery is handled by the worker." if settings.configured and settings.enabled
            else "Email notifications are paused." if not settings.enabled
            else "SMTP setup is needed. Emails stay queued until the mail settings are configured."}


def finish_provisioning(row):
    try:
        provision_database(row)
        status = "active"
    except Exception:
        logger.exception("Institute provisioning failed: %s", row.id)
        status = "failed"
    with ControlSession() as s:
        stored = s.get(Institute, row.id)
        stored.status = status
        mail = None
        details = (f"Institute: {stored.name}\nInstitute code: {stored.code}\nLocation: {stored.location}\n"
                   f"Address: {stored.address or '-'}\nEmail: {stored.email or '-'}\nPhone: {stored.phone or '-'}")
        if status == "active":
            link = f"\n\nSign in: {workspace_url()}" if workspace_url() else ""
            mail = queue_email(s, tenant_id=stored.owner_tenant_id, recipient=stored.email,
                               subject=f"{stored.name}: institute setup complete",
                               body=f"Your institute is ready in ICMS.\n\n{details}\n\nYour Super Admin can now add the leadership team.{link}",
                               event_key=f"institute-ready:{stored.id}")
        notify_management(s, stored, "Institute setup complete" if status == "active" else "Institute setup needs attention",
                          f"{details}\n\n" + ("The institute is ready for employee accounts." if status == "active" else "Open Institutes & Employees and retry setup after the database configuration is corrected."))
        s.commit()
        return payload(stored, mail.status if mail else None)


@router.post("", status_code=201)
def create_institute(body: InstituteIn, ctx=Depends(manager)):
    identifier = uuid.uuid4().hex
    with ControlSession() as s:
        row = Institute(id=identifier, code=f"INST{identifier[:10].upper()}", database_name=f"icms_inst_{identifier}",
                        owner_tenant_id=ctx["tenant_id"], created_by=ctx["sub"], **body.model_dump())
        s.add(row)
        s.commit()
        write_audit(s, ctx["sub"], ctx["role"], ctx["office_n"], "institute.create", row.id,
                    new_state="provisioning", reason=f"Created institute {row.name}")
    return {"institute": finish_provisioning(row)}


@router.post("/{institute_id}/retry")
def retry_provisioning(institute_id: str, ctx=Depends(manager)):
    with ControlSession() as s:
        row = owned_institute(s, institute_id, ctx, active=False)
        # Compare-and-swap prevents duplicate provisioning by concurrent requests.
        changed = s.execute(update(Institute).where(Institute.id == row.id, or_(Institute.status == "failed",
                            and_(Institute.status == "provisioning", Institute.provisioning_started_at < datetime.utcnow() - timedelta(minutes=10))))
                            .values(status="provisioning", provisioning_started_at=datetime.utcnow())).rowcount
        s.commit()
        if not changed:
            raise HTTPException(409, "Setup is already running or the institute is ready")
    return {"institute": finish_provisioning(row)}


@router.post("/{institute_id}/open-workspace")
def open_institute_workspace(institute_id: str, ctx=Depends(manager)):
    """Issue a short-lived, institute-scoped Super Admin session.

    The token is still tied to the platform Super Admin in the management
    database; the middleware uses its database_id only to route operational
    data to this institute's isolated database.
    """
    with ControlSession() as s:
        row = owned_institute(s, institute_id, ctx)
        user = s.get(User, ctx["sub"])
        if not user or user.role != SUPER_ADMIN_ROLE:
            raise HTTPException(403, "Only Super Admin can open an institute workspace")
    with institute_context(row):
        token = issue_token(user.id, user.tenant_id, user.office_n, user.role,
                            "institute", row.id, ctx.get("auth_level", "mfa"))
    return {"token": token, "institute": {"id": row.id, "name": row.name, "code": row.code}}


@router.get("/{institute_id}/employees")
def list_employees(institute_id: str, ctx=Depends(manager)):
    with ControlSession() as s:
        row = owned_institute(s, institute_id, ctx)
    with sessionmaker(bind=institute_engine(row))() as s:
        staff = s.query(D.StaffMember).order_by(D.StaffMember.emp_id).all()
        department_names = {department.id: department.name for department in s.query(D.Department).all()}
        ids = [f"welcome_{p.user_id}" for p in staff if p.user_id]
        statuses = {mail.notification_id: mail.status for mail in s.query(OutboundEmail).filter(OutboundEmail.notification_id.in_(ids)).all()} if ids else {}
        return {"employees": [{"employee_id": p.emp_id, "name": p.name, "email": p.email,
                               "phone": p.phone, "role": p.designation, "status": p.status,
                               "department_id": p.dept_id or "",
                               "department_name": department_names.get(p.dept_id, "Not assigned"),
                               "email_status": statuses.get(f"welcome_{p.user_id}", "not_queued" if p.email else "not_provided")} for p in staff]}


@router.get("/{institute_id}/departments")
def list_departments(institute_id: str, ctx=Depends(manager)):
    with ControlSession() as registry:
        row = owned_institute(registry, institute_id, ctx)
    with sessionmaker(bind=institute_engine(row))() as s:
        departments = s.query(D.Department).order_by(D.Department.name).all()
        people = {p.id: p.name for p in s.query(Person).all()}
        return {"departments": [{"id": item.id, "name": item.name, "code": item.code,
                                  "status": item.status, "hod_person_id": item.hod_person_id or "",
                                  "hod_name": people.get(item.hod_person_id, "")} for item in departments]}


@router.post("/{institute_id}/departments", status_code=201)
def create_department(institute_id: str, body: DepartmentIn, ctx=Depends(manager)):
    with ControlSession() as registry:
        row = owned_institute(registry, institute_id, ctx)
    with institute_context(row), sessionmaker(bind=institute_engine(row))() as s:
        if s.query(D.Department).filter(D.Department.code == body.code).first():
            raise HTTPException(409, "A department with this code already exists in this institute")
        identifier = f"department_{uuid.uuid4().hex}"
        s.add(D.Department(id=identifier, tenant_id=TENANT, code=body.code, name=body.name,
                           campus=row.name, school_id="school_institute", status="active"))
        s.add(OrgScope(id=f"scope_{identifier}", tenant_id=TENANT, level="department", name=body.name,
                       parent_id="scope_institute"))
        write_audit(s, ctx["sub"], ctx["role"], ctx["office_n"], "department.create", identifier,
                    new_state="active", reason=f"Created department {body.name}", commit=False)
        s.commit()
    return {"department": {"id": identifier, "name": body.name, "code": body.code, "status": "active", "hod_name": ""}}


@router.put("/{institute_id}/departments/{department_id}")
def update_department(institute_id: str, department_id: str, body: DepartmentIn, ctx=Depends(manager)):
    with ControlSession() as registry:
        row = owned_institute(registry, institute_id, ctx)
    with institute_context(row), sessionmaker(bind=institute_engine(row))() as s:
        department = s.get(D.Department, department_id)
        if not department: raise HTTPException(404, "Department not found")
        duplicate = s.query(D.Department).filter(D.Department.code == body.code, D.Department.id != department.id).first()
        if duplicate: raise HTTPException(409, "A department with this code already exists in this institute")
        department.name, department.code = body.name, body.code
        scope = s.get(OrgScope, f"scope_{department.id}")
        if scope: scope.name = body.name
        write_audit(s, ctx["sub"], ctx["role"], ctx["office_n"], "department.update", department.id,
                    new_state="active", reason=f"Updated department {body.name}", commit=False)
        s.commit()
    return {"message": "Department updated"}


@router.delete("/{institute_id}/departments/{department_id}")
def deactivate_department(institute_id: str, department_id: str, ctx=Depends(manager)):
    with ControlSession() as registry:
        row = owned_institute(registry, institute_id, ctx)
    with institute_context(row), sessionmaker(bind=institute_engine(row))() as s:
        department = s.get(D.Department, department_id)
        if not department: raise HTTPException(404, "Department not found")
        department.status = "inactive"
        write_audit(s, ctx["sub"], ctx["role"], ctx["office_n"], "department.deactivate", department.id,
                    new_state="inactive", reason=f"Deactivated department {department.name}", commit=False)
        s.commit()
    return {"message": "Department deactivated"}


def department_authority_scope(s, department):
    """Repair missing scopes for departments created by legacy academic APIs."""
    if department is None:
        return 'scope_institute'
    scope_id = f'scope_{department.id}'
    scope = s.get(OrgScope, scope_id)
    if scope and scope.tenant_id != department.tenant_id:
        raise HTTPException(409, 'Department authority scope belongs to another tenant')
    if scope is None:
        scope = OrgScope(id=scope_id, tenant_id=department.tenant_id, level='department',
                         name=department.name, parent_id='scope_institute')
        s.add(scope)
        s.flush()
    return scope_id


def set_employee_role(s, staff, user, department, office_n, institute_name_value):
    role = primary_role(office_n)
    user.office_n, user.role = office_n, role
    user.scope_level = "department" if department else "campus"
    user.scope_ref = department.id if department else institute_name_value
    staff.office_n, staff.designation, staff.dept_id = office_n, role, department.id if department else None
    designation = s.query(Designation).filter_by(person_id=user.person_id).first()
    if designation: designation.title = role
    scope_id = department_authority_scope(s, department)
    role_link = s.query(UserRole).filter_by(user_id=user.id).first()
    if role_link:
        role_link.role_id, role_link.org_scope_id = f"role_{office_n}_{role_index(office_n, role)}", scope_id
    membership = s.query(AuthorityMembership).filter_by(user_id=user.id).first()
    if membership:
        membership.office_n, membership.org_scope_id, membership.status = office_n, scope_id, user.status


@router.post("/{institute_id}/departments/{department_id}/reassign-hod")
def reassign_hod(institute_id: str, department_id: str, body: HODReassignmentIn, ctx=Depends(manager)):
    with ControlSession() as registry:
        row = owned_institute(registry, institute_id, ctx)
    with institute_context(row), sessionmaker(bind=institute_engine(row))() as s:
        department = s.get(D.Department, department_id)
        if not department or department.status != "active": raise HTTPException(404, "Active department not found")
        candidate = s.query(D.StaffMember).filter_by(emp_id=body.new_employee_id).first()
        if not candidate or candidate.status != "active" or not candidate.user_id:
            raise HTTPException(422, "Choose an active employee in this institute")
        candidate_user = s.get(User, candidate.user_id)
        if not candidate_user: raise HTTPException(422, "Employee login is unavailable")
        previous_person_id = department.hod_person_id
        if previous_person_id:
            previous_user = s.query(User).filter_by(person_id=previous_person_id).first()
            previous_staff = s.query(D.StaffMember).filter_by(user_id=previous_user.id).first() if previous_user else None
            if previous_user and previous_staff:
                old_department = s.get(D.Department, body.previous_hod_department_id) if body.previous_hod_department_id else None
                if body.previous_hod_department_id and (not old_department or old_department.status != "active"):
                    raise HTTPException(422, "Choose an active department for the previous Department Head")
                set_employee_role(s, previous_staff, previous_user, old_department, body.previous_hod_office_n, row.name)
        # A person can lead only one department at a time.
        for other in s.query(D.Department).filter(D.Department.hod_person_id == candidate_user.person_id,
                                                   D.Department.id != department.id).all():
            other.hod_person_id = None
        set_employee_role(s, candidate, candidate_user, department, 10, row.name)
        department.hod_person_id = candidate_user.person_id
        write_audit(s, ctx["sub"], ctx["role"], ctx["office_n"], "department.hod.reassign", department.id,
                    new_state="active", reason=f"Assigned HOD {candidate.emp_id}", commit=False)
        s.commit()
    return {"message": "Department Head reassigned"}


class RetryEmailIn(BaseModel):
    employee_id: str | None = Field(default=None, max_length=100)


@router.post("/{institute_id}/retry-email")
def retry_email(institute_id: str, body: RetryEmailIn, ctx=Depends(manager)):
    with ControlSession() as registry:
        row = owned_institute(registry, institute_id, ctx)
    target = institute_engine(row) if body.employee_id else engine
    with sessionmaker(bind=target)() as s:
        if body.employee_id:
            staff = s.query(D.StaffMember).filter_by(emp_id=body.employee_id).first()
            if not staff:
                raise HTTPException(404, "Employee not found in this institute")
            key = f"notification:welcome_{staff.user_id}"
        else:
            key = f"institute-ready:{row.id}"
        changed = s.execute(update(OutboundEmail).where(OutboundEmail.event_key == key, OutboundEmail.status == "failed")
                            .values(status="queued", attempts=0, last_error="", available_at=datetime.utcnow(),
                                    lease_token=None, locked_until=None)).rowcount
        s.commit()
        if not changed:
            raise HTTPException(409, "Only a failed email can be retried")
    return {"message": "Email queued for another delivery attempt"}


@router.post("/{institute_id}/employees", status_code=201)
def create_employee(institute_id: str, body: EmployeeIn, ctx=Depends(manager)):
    return _create_employee(institute_id, body, ctx)


def _create_employee(institute_id, body, ctx, registration=None, documents=None):
    with ControlSession() as s:
        row = owned_institute(s, institute_id, ctx)
        sequence = s.execute(update(Institute).where(Institute.id == row.id)
                             .values(employee_sequence=Institute.employee_sequence + 1)
                             .returning(Institute.employee_sequence)).scalar_one()
        s.commit()  # Reserving an ID is atomic; failed creations may leave gaps.
        employee_id = f"{row.code}-EMP{sequence:05d}"
        user_id = f"employee_{uuid.uuid4().hex}"
        directory = EmployeeDirectory(employee_id=employee_id.lower(), institute_id=row.id, user_id=user_id)
        s.add(directory)
        s.commit()  # Route is reserved before the account can be enabled.
    role_names = office(body.office_n)["internal_roles"]
    role = primary_role(body.office_n)
    role_index = role_names.index(role)
    try:
        with institute_context(row), sessionmaker(bind=institute_engine(row))() as target:
            department = None
            if body.department_id:
                department = target.get(D.Department, body.department_id)
                if not department or department.status != "active":
                    raise HTTPException(422, "Choose an active department")
            if body.office_n == 10 and not department:
                raise HTTPException(422, "A Department Head must be assigned to a department")
            if body.office_n == 10 and department.hod_person_id:
                raise HTTPException(409, "This department already has a Department Head. Use Reassign HOD.")
            scope_id = department_authority_scope(target, department)
            person_id = f"person_{uuid.uuid4().hex}"
            target.add(Person(id=person_id, tenant_id=TENANT, name=body.name, email=body.email, contact=body.phone))
            target.flush()
            target.add(User(id=user_id, tenant_id=TENANT, person_id=person_id, username=employee_id.lower(),
                            password_hash=secure_pwhash(body.password), office_n=body.office_n, role=role,
                            scope_level="department" if department else "campus",
                            scope_ref=department.id if department else row.name, status="active", mfa_enabled=False))
            target.flush()
            target.add(Designation(id=uuid.uuid4().hex, person_id=person_id, title=role, employee_id=employee_id))
            target.add(UserRole(id=uuid.uuid4().hex, user_id=user_id, role_id=f"role_{body.office_n}_{role_index}",
                                    org_scope_id=scope_id))
            target.add(AuthorityMembership(id=uuid.uuid4().hex, tenant_id=TENANT, user_id=user_id,
                                           office_n=body.office_n,
                                           org_scope_id=scope_id, status="active"))
            staff = D.StaffMember(id=uuid.uuid4().hex, tenant_id=TENANT, emp_id=employee_id, name=body.name,
                                    email=body.email, phone=body.phone, designation=role, office_n=body.office_n,
                                    campus=row.name, school_id="school_institute", dept_id=department.id if department else None, user_id=user_id)
            target.add(staff)
            target.flush()
            if registration is not None:
                target.add(D.FacultyRegistration(id=uuid.uuid4().hex, tenant_id=TENANT, staff_id=staff.id,
                                                 details_json=json.dumps(registration)))
                payroll = D.PayrollEmployee(id=uuid.uuid4().hex, tenant_id=TENANT, staff_member_id=staff.id,
                    employee_code=employee_id, bank_account_no=registration["bank_account"],
                    bank_ifsc=registration["ifsc"], pan_no=registration.get("pan", ""))
                target.add(payroll)
                target.flush()
                target.add(D.PayrollSalaryStructure(id=uuid.uuid4().hex, tenant_id=TENANT, employee_id=payroll.id,
                    basic_pay=float(registration["basic_salary"]), hra=float(registration.get("hra") or 0),
                    other_earnings=float(registration.get("allowances") or 0), effective_from=datetime.utcnow()))
                for doc, content in documents:
                    target.add(D.FacultyDocument(id=uuid.uuid4().hex, tenant_id=TENANT, staff_id=staff.id,
                        kind=doc.kind, filename=doc.filename, content_type=doc.content_type, content=content))
                from faculty_offer import offer_pdf
                from email_notifications import protect_email_body
                offer = offer_pdf(row, body.name, registration.get('designation') or role, department.name if department else row.name, registration)
                target.add(D.FacultyDocument(id=uuid.uuid4().hex, tenant_id=TENANT, staff_id=staff.id,
                    kind='generated_offer', filename='Faculty-Offer-Letter.pdf' if registration.get('employee_category', 'Teaching and research') == 'Teaching and research' else 'Employee-Offer-Letter.pdf', content_type='application/pdf', content=offer))
                credential_body = (f'Hello {body.name},\n\nYour employee onboarding at {row.name} is complete. '
                    f'Your offer letter with the salary breakdown is attached.\n\n'
                    f'Username: {employee_id}\nInitial password: {body.password}\n'
                    f'Sign in: {workspace_url() or "Use the institute ICMS portal address supplied by HR."}\n\n'
                    'Keep these credentials private. Login credentials are not included in the offer letter.')
                queue_email(target, tenant_id=TENANT, recipient=body.email, subject=f'{row.name}: Employment offer and account details',
                    body=protect_email_body(credential_body), event_key=f'faculty-onboarding:{staff.id}', notification_id=f'welcome_{user_id}')
            if body.office_n == 10:
                department.hod_person_id = person_id
            target.add(Notification(id=f"welcome_{user_id}", tenant_id=TENANT, user_id=user_id, severity="info",
                                    title="Your employee account is ready",
                                    body=f"Your ICMS account has been created.\n\nName: {body.name}\nEmployee ID: {employee_id}\nRole: {role}\nInstitute: {row.name}\nLocation: {row.location}\nEmail: {body.email or '-'}\nPhone: {body.phone or '-'}\n\nSign in with your employee ID and the password assigned by your Super Admin. You do not need to enter an institute code."))
            write_audit(target, ctx["sub"], ctx["role"], ctx["office_n"], "employee.create", user_id,
                        new_state="active", reason=f"Created {role}: {employee_id}", commit=False)
            target.commit()
    except HTTPException:
        with ControlSession() as s:
            s.query(EmployeeDirectory).filter_by(employee_id=employee_id.lower()).delete()
            s.commit()
        raise
    except Exception:
        with ControlSession() as s:
            s.query(EmployeeDirectory).filter_by(employee_id=employee_id.lower()).delete()
            s.commit()
        logger.exception("Employee provisioning failed for institute %s", row.id)
        raise HTTPException(503, "Employee could not be created. Please try again.")
    with ControlSession() as s:
        write_audit(s, ctx["sub"], ctx["role"], ctx["office_n"], "institute.employee.create", row.id,
                    new_state="active", reason=f"Created employee {employee_id}")
        notify_management(s, row, "Employee account created",
                          f"Name: {body.name}\nEmployee ID: {employee_id}\nRole: {role}\nInstitute: {row.name}\nEmail: {body.email or '-'}\nPhone: {body.phone or '-'}")
        s.commit()
    return {"employee": {"employee_id": employee_id, "name": body.name, "role": role,
                         "institute": row.name, "email": body.email, "email_status": "queued" if registration is not None else ("not_queued" if body.email else "not_provided")},
            "message": "Employee can now sign in with this ID and the password you assigned."}


def _faculty_onboarding_institute(ctx):
    institute_id = database_id.get()
    allowed = ctx.get("office_n") == 24 or (ctx.get("office_n") == 28 and ctx.get("role") == SUPER_ADMIN_ROLE)
    if not institute_id or not allowed:
        raise HTTPException(403, "An institute HR Manager or Super Admin session is required")
    return institute_id


@router.get("/faculty-onboarding/options")
def faculty_onboarding_options(ctx=Depends(auth)):
    institute_id = _faculty_onboarding_institute(ctx)
    with ControlSession() as registry:
        row = owned_institute(registry, institute_id, ctx)
    with institute_context(row), sessionmaker(bind=institute_engine(row))() as s:
        departments = s.query(D.Department).filter_by(tenant_id=ctx["tenant_id"], status="active").order_by(D.Department.name).all()
        return {"institute": row.name, "departments": [{"id": item.id, "name": item.name} for item in departments],
                "employment_types": EMPLOYMENT_TYPES,
                "employee_categories": [{"name": name, "roles": [{"office_n": n, "name": primary_role(n)} for n in numbers]} for name, numbers in CATEGORY_OFFICES.items()]}


@router.post("/faculty-onboarding", status_code=201)
def faculty_onboarding(body: FacultyRegistrationIn, ctx=Depends(auth)):
    institute_id = _faculty_onboarding_institute(ctx)
    if body.office_n not in {n for numbers in CATEGORY_OFFICES.values() for n in numbers}:
        raise HTTPException(422, "Choose a college employee role")
    if (body.office_n in CATEGORY_OFFICES['Teaching and research'] and not body.department_id) or not body.email or not body.phone:
        raise HTTPException(422, "Email and mobile number are required; teaching staff also require a department")
    validate_employment(body.details, body.office_n)
    labels = body.details.get('salary_component_labels', {})
    if not isinstance(labels, dict) or any(
        key not in {'basic_salary', 'hra', 'allowances'} or
        not isinstance(label, str) or not label.strip() or len(label.strip()) > 60
        for key, label in labels.items()
    ):
        raise HTTPException(422, "Salary component names must be between 1 and 60 characters")
    body.details['salary_component_labels'] = {key: label.strip() for key, label in labels.items()}

    required = ("father_name", "mother_name", "date_of_birth", "gender", "nationality", "permanent_address", "present_address", "state", "district", "city", "pin_code", "emergency_name", "emergency_phone", "emergency_relationship", "employment_type", "joining_date", "work_location", "salary_structure", "basic_salary", "gross_salary", "bank_holder", "bank_account", "ifsc", "bank_name")
    missing = [name for name in required if not str(body.details.get(name, "")).strip()]
    if missing:
        raise HTTPException(422, "Required fields: " + ", ".join(missing))
    from payroll_service import validate_bank_details
    body.details['bank_account'], body.details['ifsc'] = validate_bank_details(body.details['bank_account'], body.details['ifsc'], purpose='onboarding')
    try:
        from decimal import Decimal, InvalidOperation
        amounts = [Decimal(str(body.details.get(k) or 0)) for k in ("basic_salary", "gross_salary", "hra", "allowances")]
        if any(not amount.is_finite() or not 0 <= amount < 100000000 or amount != amount.quantize(Decimal('0.01')) for amount in amounts) or amounts[1] <= 0:
            raise ValueError()
        if amounts[1] != amounts[0] + amounts[2] + amounts[3]:
            raise HTTPException(422, "Gross salary must equal the total of all salary components")
    except (ValueError, TypeError, InvalidOperation):
        raise HTTPException(422, "Enter valid salary amounts")
    if not any(doc.kind == "photograph" and doc.content_type in {"image/jpeg", "image/png"} for doc in body.documents):
        raise HTTPException(422, "A photograph is required")
    try:
        datetime.strptime(str(body.details["date_of_birth"]), "%Y-%m-%d")
        datetime.strptime(str(body.details["joining_date"]), "%Y-%m-%d")
    except (ValueError, TypeError):
        raise HTTPException(422, "Enter valid dates for birth and joining")
    documents = []
    for doc in body.documents:
        if doc.kind == 'generated_offer':
            raise HTTPException(422, 'Generated offer letters cannot be supplied as uploaded documents')
        if doc.content_type not in {"application/pdf", "image/jpeg", "image/png"}:
            raise HTTPException(422, "Documents must be PDF, JPG or PNG")
        try:
            data = base64.b64decode(doc.data, validate=True)
        except (ValueError, binascii.Error):
            raise HTTPException(422, "Invalid document encoding")
        if not data or len(data) > 5 * 1024 * 1024:
            raise HTTPException(422, "Each document must be between 1 byte and 5 MB")
        if not ((doc.content_type == "application/pdf" and data.startswith(b"%PDF-")) or
                (doc.content_type == "image/jpeg" and data.startswith(b"\xff\xd8\xff")) or
                (doc.content_type == "image/png" and data.startswith(b"\x89PNG\r\n\x1a\n"))):
            raise HTTPException(422, "Document content does not match its file type")
        documents.append((doc, data))
    return _create_employee(institute_id, body, ctx, body.details, documents)


@router.get("/faculty-onboarding/{employee_id}")
def faculty_registration_details(employee_id: str, ctx=Depends(auth)):
    institute_id = _faculty_onboarding_institute(ctx)
    with ControlSession() as registry:
        row = owned_institute(registry, institute_id, ctx)
    with institute_context(row), sessionmaker(bind=institute_engine(row))() as s:
        staff = s.query(D.StaffMember).filter_by(tenant_id=ctx["tenant_id"], emp_id=employee_id).first()
        profile = s.query(D.FacultyRegistration).filter_by(tenant_id=ctx["tenant_id"], staff_id=staff.id).first() if staff else None
        if not profile:
            raise HTTPException(404, "Faculty registration not found")
        docs = s.query(D.FacultyDocument).filter_by(tenant_id=ctx["tenant_id"], staff_id=staff.id).all()
        return {"employee_id": staff.emp_id, "name": staff.name, "details": json.loads(profile.details_json),
                "documents": [{"id": doc.id, "kind": doc.kind, "filename": doc.filename} for doc in docs]}


@router.get("/faculty-onboarding/{employee_id}/documents/{document_id}")
def faculty_registration_document(employee_id: str, document_id: str, ctx=Depends(auth)):
    from fastapi.responses import Response
    institute_id = _faculty_onboarding_institute(ctx)
    with ControlSession() as registry:
        row = owned_institute(registry, institute_id, ctx)
    with institute_context(row), sessionmaker(bind=institute_engine(row))() as s:
        staff = s.query(D.StaffMember).filter_by(tenant_id=ctx["tenant_id"], emp_id=employee_id).first()
        doc = s.query(D.FacultyDocument).filter_by(id=document_id, tenant_id=ctx["tenant_id"], staff_id=staff.id).first() if staff else None
        if not doc:
            raise HTTPException(404, "Document not found")
        return Response(content=doc.content, media_type="application/octet-stream",
                        headers={"Content-Disposition": "attachment", "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})


@router.put("/{institute_id}/employees/{employee_id}")
def update_employee(institute_id: str, employee_id: str, body: EmployeeUpdateIn, ctx=Depends(manager)):
    with ControlSession() as registry:
        row = owned_institute(registry, institute_id, ctx)
    with institute_context(row), sessionmaker(bind=institute_engine(row))() as s:
        staff = s.query(D.StaffMember).filter_by(emp_id=employee_id).first()
        if not staff or not staff.user_id: raise HTTPException(404, "Employee not found")
        user, person = s.get(User, staff.user_id), None
        if not user: raise HTTPException(404, "Employee login not found")
        person = s.get(Person, user.person_id)
        department = s.get(D.Department, body.department_id) if body.department_id else None
        if body.department_id and (not department or department.status != "active"):
            raise HTTPException(422, "Choose an active department")
        if any(d.hod_person_id == user.person_id for d in s.query(D.Department).all()) and body.office_n != 10:
            raise HTTPException(409, "Reassign this Department Head before changing their role")
        person.name, person.email, person.contact = body.name, body.email, body.phone
        staff.name, staff.email, staff.phone, staff.status = body.name, body.email, body.phone, body.status
        user.status = body.status
        set_employee_role(s, staff, user, department, body.office_n, row.name)
        write_audit(s, ctx["sub"], ctx["role"], ctx["office_n"], "employee.update", user.id,
                    new_state=body.status, reason=f"Updated employee {employee_id}", commit=False)
        s.commit()
    return {"message": "Employee updated"}


@router.delete("/{institute_id}/employees/{employee_id}")
def deactivate_employee(institute_id: str, employee_id: str, ctx=Depends(manager)):
    with ControlSession() as registry:
        row = owned_institute(registry, institute_id, ctx)
    with institute_context(row), sessionmaker(bind=institute_engine(row))() as s:
        staff = s.query(D.StaffMember).filter_by(emp_id=employee_id).first()
        if not staff or not staff.user_id: raise HTTPException(404, "Employee not found")
        user = s.get(User, staff.user_id)
        if any(d.hod_person_id == user.person_id for d in s.query(D.Department).all()):
            raise HTTPException(409, "Reassign this Department Head before deactivation")
        staff.status, user.status = "inactive", "inactive"
        membership = s.query(AuthorityMembership).filter_by(user_id=user.id).first()
        if membership: membership.status = "inactive"
        write_audit(s, ctx["sub"], ctx["role"], ctx["office_n"], "employee.deactivate", user.id,
                    new_state="inactive", reason=f"Deactivated employee {employee_id}", commit=False)
        s.commit()
    return {"message": "Employee deactivated"}
