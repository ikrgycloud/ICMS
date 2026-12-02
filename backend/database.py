# -*- coding: utf-8 -*-
"""
Database engine + seed. Multi-tenant shared-schema with tenant_id (Document §6).
Uses PostgreSQL when DATABASE_URL is set, else falls back to local SQLite so the
whole system runs even without Docker.
"""
import os
import json
import re
from datetime import datetime, timedelta
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker
from dotenv import load_dotenv
from tenancy_context import database_engine

load_dotenv()

from models import (Base, Tenant, OrgScope, Person, User, Role, Permission,
                    RolePermission, ApprovalLimit, UserRole, Designation, AuthorityMembership)
# Register domain tables before additive schema creation.  This keeps command-line
# bootstrap and test setup consistent with FastAPI startup.
import domain_models  # noqa: F401
import administration_models  # noqa: F401
import specialist_models  # noqa: F401
from authority import pwhash, VERBS, scope_covers
import email_notifications  # Register transactional notification-to-email hooks.
from matrices import (rbac_for, APPROVAL_LIMITS, scope_for, APPROVAL_MATRIX)

HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(HERE, "catalog.json")) as f:
    CATALOG = json.load(f)

OFFICES = CATALOG["offices"]
LEVELS = CATALOG["levels"]
TENANT = "t_main"
SUPER_ADMIN_ROLE = "Super Admin"
SUPER_ADMIN_USERNAME = "superadmin"
CAMPUS_SCOPES = [
    "Main Campus",
    "North Campus",
    "City Campus",
    "Medical Sciences Campus",
    "Research Park Campus",
    "School of Design Campus",
]

DATABASE_URL = os.environ.get("DATABASE_URL", f"sqlite:///{HERE}/icms.db")
connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}

# Keep database connections bounded and recyclable in production.  SQLAlchemy's
# implicit defaults are reasonable for a developer laptop but leave no clear
# operational control when several API workers share PostgreSQL.  SQLite keeps
# its native pool because these options do not apply there.
engine_options = {"connect_args": connect_args, "pool_pre_ping": True}
if not DATABASE_URL.startswith("sqlite"):
    engine_options.update({
        "pool_size": int(os.environ.get("DB_POOL_SIZE", "10")),
        "max_overflow": int(os.environ.get("DB_MAX_OVERFLOW", "10")),
        "pool_timeout": int(os.environ.get("DB_POOL_TIMEOUT_SECONDS", "10")),
        "pool_recycle": int(os.environ.get("DB_POOL_RECYCLE_SECONDS", "1800")),
    })
engine = create_engine(DATABASE_URL, **engine_options)
class RoutedSessionFactory(sessionmaker):
    """Keep existing modules on the database selected for this request.

    ContextVars also propagate into FastAPI's synchronous endpoint threads.
    Never mutate the shared sessionmaker or global engine for a request.
    """
    def __call__(self, **kwargs):
        selected = database_engine.get()
        if selected is not None:
            kwargs.setdefault("bind", selected)
        return super().__call__(**kwargs)


SessionLocal = RoutedSessionFactory(bind=engine, autoflush=False, autocommit=False)


def ensure_additive_schema():
    """Create domain tables and add additive columns required by existing databases."""
    Base.metadata.create_all(engine)
    additions = {
        "students": [("blood_group", "VARCHAR DEFAULT ''"), ("student_type", "VARCHAR DEFAULT 'Regular'")],
        "transport_requests": [
            ("student_name", "VARCHAR DEFAULT ''"),
            ("pickup_point", "VARCHAR DEFAULT ''"),
            ("route_id", "VARCHAR"),
            ("stop_id", "VARCHAR"),
            ("created_at", "TIMESTAMP"),
        ],
        "attendance_records": [("status", "VARCHAR DEFAULT 'present'"), ("note", "VARCHAR DEFAULT ''"), ("updated_at", "TIMESTAMP")],
        "academic_rollovers": [("executed_by", "VARCHAR DEFAULT ''"), ("executed_at", "TIMESTAMP"), ("remarks", "TEXT DEFAULT ''")],
        "academic_rollover_decisions": [("academic_status", "VARCHAR DEFAULT 'PENDING'"), ("finance_status", "VARCHAR DEFAULT 'CLEAR'"), ("outstanding_amount", "FLOAT DEFAULT 0"), ("carry_forward_amount", "FLOAT DEFAULT 0"), ("processed_at", "TIMESTAMP")],
    }
    with engine.begin() as conn:
        inspector = inspect(conn)
        for table, columns in additions.items():
            if not inspector.has_table(table):
                continue
            existing = {c["name"] for c in inspector.get_columns(table)}
            for name, ddl in columns:
                if name not in existing:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))


def _ensure_course_columns():
    if not inspect(engine).has_table("courses"):
        return
    wanted = {"program_id": "VARCHAR", "regulation": "VARCHAR", "course_type": "VARCHAR", "category": "VARCHAR", "ltp": "VARCHAR", "prerequisite": "VARCHAR", "status": "VARCHAR"}
    existing = {c["name"] for c in inspect(engine).get_columns("courses")}
    with engine.begin() as conn:
        for name, ddl in wanted.items():
            if name not in existing:
                conn.execute(text(f"ALTER TABLE courses ADD COLUMN {name} {ddl}"))


def _ensure_staff_contact_columns():
    if not inspect(engine).has_table("staff_members"):
        return
    existing = {c["name"] for c in inspect(engine).get_columns("staff_members")}
    with engine.begin() as conn:
        for name in ("phone", "office_hours"):
            if name not in existing:
                conn.execute(text(f"ALTER TABLE staff_members ADD COLUMN {name} VARCHAR"))


def demo_data_enabled() -> bool:
    """Whether development-only identities and operational fixtures may exist.

    Production is deliberately opt-in: a missing flag must never populate a
    university database with users, curriculum, results, or timetable data.
    Local development retains the existing convenient bootstrap behaviour.
    """
    configured = os.environ.get("DEMO_DATA_ENABLED")
    if configured is not None:
        return configured.strip().lower() in {"1", "true", "yes", "on"}
    return os.environ.get("ICMS_ENVIRONMENT", "development").lower() in {"development", "dev", "test", "testing"}


def ensure_super_admin_identity():
    """Install the Super Admin role and optionally bootstrap its first account.

    This is intentionally safe to call at every production startup. A password
    is never invented for a production system; administrators must supply the
    one-time bootstrap secret through the server environment.
    """
    with SessionLocal() as s:
        role_id = "role_super_admin"
        if not s.get(Role, role_id):
            s.add(Role(id=role_id, tenant_id=TENANT, office_n=28,
                       name=SUPER_ADMIN_ROLE, category=LEVELS["7"]["name"]))
        for verb in VERBS:
            permission_id = f"rp_super_admin_{verb}"
            if not s.get(RolePermission, permission_id):
                s.add(RolePermission(id=permission_id, role_id=role_id, office_n=28,
                                     action=verb, authority=rbac_for(28, 7, verb)))
        password = os.environ.get("SUPERADMIN_INITIAL_PASSWORD", "")
        if not password and demo_data_enabled():
            password = "demo123"
        user = s.query(User).filter_by(username=SUPER_ADMIN_USERNAME).first()
        if not user and password:
            person_id, user_id = "person_superadmin", "user_superadmin"
            if not s.get(Person, person_id):
                s.add(Person(id=person_id, tenant_id=TENANT, name=SUPER_ADMIN_ROLE,
                             email=os.environ.get("SUPERADMIN_EMAIL", "").strip(), contact=""))
            s.flush()
            if not s.get(Designation, "desg_superadmin"):
                s.add(Designation(id="desg_superadmin", person_id=person_id, title=SUPER_ADMIN_ROLE,
                                  employee_id="SUPERADMIN"))
            user = User(id=user_id, tenant_id=TENANT, person_id=person_id,
                        username=SUPER_ADMIN_USERNAME, password_hash=pwhash(password), mfa_enabled=True,
                        office_n=28, role=SUPER_ADMIN_ROLE, scope_level="global", scope_ref="scope_global")
            s.add(user)
            s.flush()
        if user and user.role == SUPER_ADMIN_ROLE and not s.get(UserRole, "ur_superadmin"):
            s.add(UserRole(id="ur_superadmin", user_id=user.id, role_id=role_id,
                           org_scope_id="scope_global"))
        s.commit()


def ensure_versioned_migrations():
    """Apply Admissions schema revisions without resetting existing data."""
    from migrations.runner import upgrade
    upgrade(engine)


def office(n: int) -> dict:
    for o in OFFICES:
        if o["n"] == n:
            return o
    return {}


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")


# Demo username for each office head (matches the login screen's demo accounts).
DEMO_USERNAMES = {
    1: "chairman", 2: "vice_chairman", 3: "campus_head", 4: "principal",
    5: "vice_principal", 6: "dean_academics", 7: "dean_administration",
    8: "dean_student_affairs", 9: "dean_rd_iqac", 10: "hod", 11: "professor",
    12: "associate_professor", 13: "assistant_professor", 14: "lecturer",
    15: "admissions", 16: "exam_controller", 17: "academic_coordinator",
    18: "placement", 19: "librarian", 20: "grievance", 21: "discipline",
    22: "finance_manager", 23: "accounts", 24: "hr_manager", 25: "hr_executive",
    26: "admin_manager", 27: "it_manager", 28: "system_admin", 29: "maintenance",
    30: "hostel_warden", 31: "transport", 32: "purchase", 33: "store",
    34: "security", 35: "front_office", 36: "student", 37: "parent",
    38: "alumni", 39: "external_auditor", 40: "governing_body",
    41: "program_coordinator", 42: "academic_office", 43: "timetable_coordinator",
}


def seed():
    Base.metadata.create_all(engine)
    _ensure_course_columns()
    _ensure_staff_contact_columns()
    ensure_additive_schema()
    ensure_versioned_migrations()
    s = SessionLocal()
    try:
        # Tenant + scope tree (Document §6, §11).
        if not s.get(Tenant, TENANT):
            s.add(Tenant(id=TENANT, name="ICMS University Group"))
        if not s.get(OrgScope, "scope_global"):
            s.add(OrgScope(id="scope_global", tenant_id=TENANT, level="global", name="Group"))
        if not s.get(OrgScope, "scope_univ"):
            s.add(OrgScope(id="scope_univ", tenant_id=TENANT, level="university",
                           name="University", parent_id="scope_global"))
        for c in CAMPUS_SCOPES:
            sid = f"scope_{slug(c)}"
            if not s.get(OrgScope, sid):
                s.add(OrgScope(id=sid, tenant_id=TENANT, level="campus",
                               name=c, parent_id="scope_univ"))

        # Permissions catalog.
        for v in VERBS:
            pid = f"perm_{v}"
            if not s.get(Permission, pid):
                s.add(Permission(id=pid, resource="*", action=v))

        # Approval limits (Document §10).
        i = 0
        for scope_level, procs in APPROVAL_LIMITS.items():
            for proc, thr in procs.items():
                i += 1
                lid = f"lim_{i}"
                if not s.get(ApprovalLimit, lid):
                    s.add(ApprovalLimit(id=lid, tenant_id=TENANT,
                                        scope_level=scope_level, process=proc, threshold=thr))

        # Offices -> Roles -> RolePermissions (from RBAC matrix).
        for o in OFFICES:
            level = o["level"]
            level_name = LEVELS[str(level)]["name"]
            for idx, role_name in enumerate(o["internal_roles"]):
                role_id = f"role_{o['n']}_{idx}"
                if not s.get(Role, role_id):
                    s.add(Role(id=role_id, tenant_id=TENANT, office_n=o["n"],
                               name=role_name, category=level_name))
                for v in VERBS:
                    auth = rbac_for(o["n"], level, v)
                    rpid = f"rp_{o['n']}_{idx}_{v}"
                    if not s.get(RolePermission, rpid):
                        s.add(RolePermission(id=rpid, role_id=role_id,
                                             office_n=o["n"], action=v, authority=auth))

        # Super Admin is a deliberately separate platform role.  It uses the
        # System Administrator office's technical scope, but is not an
        # interchangeable role for ordinary System Administrator accounts.
        super_role_id = "role_super_admin"
        if not s.get(Role, super_role_id):
            s.add(Role(id=super_role_id, tenant_id=TENANT, office_n=28,
                       name=SUPER_ADMIN_ROLE, category=LEVELS["7"]["name"]))
        for verb in VERBS:
            permission_id = f"rp_super_admin_{verb}"
            if not s.get(RolePermission, permission_id):
                s.add(RolePermission(id=permission_id, role_id=super_role_id,
                                     office_n=28, action=verb,
                                     authority=rbac_for(28, 7, verb)))

        # Flush the shared reference data before inserting rows that depend on it.
        # SessionLocal has autoflush disabled, so PostgreSQL cannot otherwise
        # guarantee that foreign-key parents are inserted first.
        s.flush()

        # Demo people: one head account per office (password: demo123).
        for o in OFFICES:
            n = o["n"]
            uname = DEMO_USERNAMES.get(n, f"office_{n}")
            head_role = o["internal_roles"][0]
            pid = f"person_{n}"
            if not s.get(Person, pid):
                s.add(Person(id=pid, tenant_id=TENANT, name=head_role,
                             email=f"{uname}@icms.edu", contact="+91-00000-00000"))

        s.flush()

        # Designations and users depend on the people inserted above.
        for o in OFFICES:
            n = o["n"]
            uname = DEMO_USERNAMES.get(n, f"office_{n}")
            head_role = o["internal_roles"][0]
            pid = f"person_{n}"
            desg_id = f"desg_{n}"
            if not s.get(Designation, desg_id):
                s.add(Designation(id=desg_id, person_id=pid, title=head_role,
                                  employee_id=f"EMP{n:03d}"))
            uid = f"user_{n}"
            if not s.get(User, uid):
                s.add(User(id=uid, tenant_id=TENANT, person_id=pid, username=uname,
                           password_hash=pwhash("demo123"),
                           mfa_enabled=level_privileged(o["level"]),
                           office_n=n, role=head_role, scope_level=scope_for(n),
                           scope_ref=CAMPUS_SCOPES[0] if n in {3, 4} else "scope_global"))

        s.flush()

        # User-role links depend on both users and roles.
        for o in OFFICES:
            n = o["n"]
            uid = f"user_{n}"
            urid = f"ur_{n}"
            if not s.get(UserRole, urid):
                s.add(UserRole(id=urid, user_id=uid, role_id=f"role_{n}_0",
                               org_scope_id="scope_global"))

        # Create the dedicated account only when an administrator supplies an
        # initial password. Development keeps the documented demo credential.
        # Production never receives a hard-coded privileged password.
        initial_superadmin_password = os.environ.get("SUPERADMIN_INITIAL_PASSWORD", "")
        if not initial_superadmin_password and demo_data_enabled():
            initial_superadmin_password = "demo123"
        if initial_superadmin_password and not s.query(User).filter_by(username=SUPER_ADMIN_USERNAME).first():
            person_id = "person_superadmin"
            user_id = "user_superadmin"
            s.add(Person(id=person_id, tenant_id=TENANT, name=SUPER_ADMIN_ROLE,
                         email=os.environ.get("SUPERADMIN_EMAIL", "").strip(), contact=""))
            s.flush()
            s.add(Designation(id="desg_superadmin", person_id=person_id, title=SUPER_ADMIN_ROLE,
                              employee_id="SUPERADMIN"))
            s.add(User(id=user_id, tenant_id=TENANT, person_id=person_id,
                       username=SUPER_ADMIN_USERNAME, password_hash=pwhash(initial_superadmin_password),
                       mfa_enabled=True, office_n=28, role=SUPER_ADMIN_ROLE,
                       scope_level="global", scope_ref="scope_global"))
            s.add(UserRole(id="ur_superadmin", user_id=user_id, role_id=super_role_id,
                           org_scope_id="scope_global"))

        # A public-facing applicant account demonstrates the admissions portal.
        # It is deliberately distinct from a Student Portal account: it can only
        # access its own pre-enrollment application, never student services.
        if not s.get(Person, "person_applicant_demo"):
            s.add(Person(id="person_applicant_demo", tenant_id=TENANT,
                         name="Aarav Sharma", email="phase2.draft@example.test",
                         contact="9000000001"))
        s.flush()
        if not s.get(User, "user_applicant_demo"):
            s.add(User(id="user_applicant_demo", tenant_id=TENANT,
                       person_id="person_applicant_demo", username="applicant_demo",
                       password_hash=pwhash("demo123"), mfa_enabled=False,
                       office_n=36, role="Applicant", scope_level="individual",
                       scope_ref=""))
        if not s.get(UserRole, "ur_applicant_demo"):
            s.add(UserRole(id="ur_applicant_demo", user_id="user_applicant_demo",
                           role_id="role_36_0", org_scope_id="scope_global"))

        # The demo Principal is a campus role.  Older databases were seeded
        # with the global scope for every demo account, which let this account
        # see students belonging to other campuses.  Keep the scope explicit
        # and in the same human-readable form used by Student.campus.
        principal = s.get(User, "user_4")
        if principal and principal.scope_ref == "scope_global":
            principal.scope_ref = CAMPUS_SCOPES[0]
        # Branch leadership must be scoped to its campus. Older databases were
        # seeded with the global scope for every demo account.
        for leadership_id in ("user_3", "user_4"):
            leadership = s.get(User, leadership_id)
            if leadership and leadership.scope_level == "campus":
                leadership.scope_ref = CAMPUS_SCOPES[0]

        # The demonstration tenant has explicit, time-bound campus leadership
        # appointments. The directory reads these governance records, never a
        # person's free-text job title.
        main_scope = f"scope_{slug(CAMPUS_SCOPES[0])}"
        for office_number in (3, 4, 5, 6, 7, 8, 9, 10):
            membership_id = f"authority_main_{office_number}"
            if not s.get(AuthorityMembership, membership_id):
                s.add(AuthorityMembership(id=membership_id, tenant_id=TENANT,
                      user_id=f"user_{office_number}", org_scope_id=main_scope,
                      office_n=office_number, status="active"))

        # Dean Academics needs a valid academic scope before the department
        # register can open.  In the demo/development tenant we grant a default
        # whole-tenant scope so the Dean can establish departments immediately
        # without manual scope assignment.
        dean_user = s.get(User, "user_6")
        if dean_user:
            default_assignment_id = "dean_scope_default_6"
            if not s.get(domain_models.DeanScopeAssignment, default_assignment_id):
                s.add(domain_models.DeanScopeAssignment(
                    id=default_assignment_id,
                    tenant_id=TENANT,
                    dean_user_id="user_6",
                    school_id=None,
                    dept_id=None,
                    program_id=None,
                    section_id=None,
                    active=True,
                    effective_from=datetime.utcnow(),
                    effective_to=None,
                    created_by="system",
                    created_at=datetime.utcnow(),
                    updated_at=datetime.utcnow(),
                ))

        s.commit()
        return {"status": "seeded", "offices": len(OFFICES),
                "campuses": len(CAMPUS_SCOPES),
                "roles": s.query(Role).count(), "users": s.query(User).count()}
    finally:
        s.close()


def level_privileged(level: int) -> bool:
    # MFA for staff & privileged roles (Document §7 step 3) — students/parents optional.
    return level <= 7
