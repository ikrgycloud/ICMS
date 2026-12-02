"""Campus oversight across separate college databases, with explicit grants."""
import logging
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from core import auth, write_audit as core_write_audit
from database import SUPER_ADMIN_ROLE
from institute_models import CampusGroup, CampusCollege, CampusLeadership, Institute
from institutes import ControlSession, institute_engine, institute_context, manager, owned_institute
from tenancy_context import database_id
from models import User
import domain_models as D

router = APIRouter(prefix='/api/campus-groups', tags=['Campus and colleges'])
logger = logging.getLogger('icms.campus')


def write_audit(session, *args, **kwargs):
    # Keep pending registry changes and their audit in one commit. Audit queries
    # must not autoflush a conflicting insert before commit handles the error.
    try:
        with session.no_autoflush:
            return core_write_audit(session, *args, **kwargs)
    except IntegrityError:
        session.rollback()
        raise HTTPException(409, 'Campus code or college association already exists') from None


class CampusIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    code: str = Field(min_length=2, max_length=40, pattern=r'^[A-Za-z0-9_-]+$')
    name: str = Field(min_length=2, max_length=200)
    location: str = Field(min_length=2, max_length=200)

    @field_validator('code', 'name', 'location', mode='before')
    @classmethod
    def trim(cls, value):
        return value.strip() if isinstance(value, str) else value


class CollegeIn(BaseModel):
    institute_id: str


class LeaderIn(BaseModel):
    institute_id: str
    employee_id: str


def platform(ctx):
    return database_id.get() is None and ctx.get('office_n') == 28 and ctx.get('role') == SUPER_ADMIN_ROLE


def owned_campus(session, identifier, ctx):
    campus = session.query(CampusGroup).filter_by(id=identifier, owner_tenant_id=ctx['tenant_id']).first()
    if not campus:
        raise HTTPException(404, 'Campus not found')
    return campus


def permitted_campus(session, identifier, ctx):
    campus = session.get(CampusGroup, identifier)
    if not campus:
        raise HTTPException(404, 'Campus not found')
    if platform(ctx):
        return owned_campus(session, identifier, ctx)
    grant = session.get(CampusLeadership, (identifier, database_id.get(), ctx['sub'])) if database_id.get() else None
    origin = session.get(Institute, database_id.get()) if database_id.get() else None
    if ctx.get('office_n') != 3 or not grant or not origin or origin.status != 'active' or origin.owner_tenant_id != campus.owner_tenant_id:
        raise HTTPException(403, 'An explicit Campus Head oversight assignment is required')
    return campus


def campus_payload(campus):
    return {key: getattr(campus, key) for key in ('id', 'code', 'name', 'location')}


def commit(session):
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(409, 'Campus code or college association already exists') from None


@router.get('')
def campuses(ctx=Depends(auth)):
    with ControlSession() as session:
        if platform(ctx):
            rows = session.query(CampusGroup).filter_by(owner_tenant_id=ctx['tenant_id']).all()
        elif ctx.get('office_n') == 3 and database_id.get():
            ids = session.query(CampusLeadership.campus_id).filter_by(identity_institute_id=database_id.get(), user_id=ctx['sub'])
            rows = session.query(CampusGroup).filter(CampusGroup.id.in_(ids)).all()
            rows = [permitted_campus(session, row.id, ctx) for row in rows]
        else:
            raise HTTPException(403, 'Campus management or assigned Campus Head access required')
        return {'campuses': [campus_payload(row) for row in rows], 'can_manage': platform(ctx)}


@router.post('', status_code=201)
def create_campus(body: CampusIn, ctx=Depends(manager)):
    with ControlSession() as session:
        row = CampusGroup(id=uuid4().hex, owner_tenant_id=ctx['tenant_id'], code=body.code.upper(), name=body.name, location=body.location)
        session.add(row)
        write_audit(session, ctx['sub'], ctx['role'], ctx['office_n'], 'campus.create', f'campus:{row.id}', '', 'active', 'Campus registry created', commit=False)
        commit(session)
        return {'campus': campus_payload(row)}


@router.post('/{campus_id}/colleges')
def associate_college(campus_id: str, body: CollegeIn, ctx=Depends(manager)):
    with ControlSession() as session:
        campus = owned_campus(session, campus_id, ctx)
        institute = owned_institute(session, body.institute_id, ctx)
        existing = session.get(CampusCollege, institute.id)
        if existing:
            if existing.campus_id == campus.id:
                return {'ok': True, 'already_associated': True}
            raise HTTPException(409, 'College already belongs to another campus; explicit transfer is required')
        session.add(CampusCollege(campus_id=campus.id, institute_id=institute.id))
        write_audit(session, ctx['sub'], ctx['role'], ctx['office_n'], 'campus.college.link', f'campus:{campus.id}', '', institute.id, 'College associated; database unchanged', commit=False)
        commit(session)
    return {'ok': True}


@router.post('/{campus_id}/leaders')
def grant_leadership(campus_id: str, body: LeaderIn, ctx=Depends(manager)):
    with ControlSession() as registry:
        campus = owned_campus(registry, campus_id, ctx)
        institute = owned_institute(registry, body.institute_id, ctx)
        link = registry.get(CampusCollege, institute.id)
        if not link or link.campus_id != campus.id:
            raise HTTPException(422, 'Select a college associated with this campus')
        with Session(institute_engine(institute)) as college:
            staff = college.query(D.StaffMember).filter_by(emp_id=body.employee_id.strip(), status='active').first()
            user = college.get(User, staff.user_id) if staff else None
            if not user or user.status != 'active' or user.office_n != 3:
                raise HTTPException(422, 'Select an active Campus Head employee from this college')
            identifier = user.id
        key = (campus.id, institute.id, identifier)
        if not registry.get(CampusLeadership, key):
            registry.add(CampusLeadership(campus_id=campus.id, identity_institute_id=institute.id, user_id=identifier))
            write_audit(registry, ctx['sub'], ctx['role'], ctx['office_n'], 'campus.leader.grant', f'campus:{campus.id}', '', identifier, 'Read-only cross-college oversight granted', commit=False)
            commit(registry)
    return {'ok': True}


@router.delete('/{campus_id}/leaders/{institute_id}/{user_id}')
def revoke_leadership(campus_id: str, institute_id: str, user_id: str, ctx=Depends(manager)):
    with ControlSession() as session:
        owned_campus(session, campus_id, ctx)
        grant = session.get(CampusLeadership, (campus_id, institute_id, user_id))
        if not grant:
            raise HTTPException(404, 'Campus leadership assignment not found')
        session.delete(grant)
        write_audit(session, ctx['sub'], ctx['role'], ctx['office_n'], 'campus.leader.revoke', f'campus:{campus_id}', user_id, '', 'Cross-college oversight revoked', commit=False)
        commit(session)
    return {'ok': True}


def college_summary(institute):
    # A fresh context/session per college; never retarget a shared Session.
    result = {'id': institute.id, 'name': institute.name, 'code': institute.code}
    if institute.status != 'active':
        return {**result, 'status': 'unavailable', 'counts': None}
    try:
        with institute_context(institute), Session(institute_engine(institute)) as session:
            counts = {'students': session.query(D.Student).filter_by(tenant_id='t_main', status='active').count(),
                      'employees': session.query(D.StaffMember).filter_by(tenant_id='t_main', status='active').count(),
                      'departments': session.query(D.Department).filter_by(tenant_id='t_main', status='active').count(),
                      'programmes': session.query(D.Program).filter_by(tenant_id='t_main').count(),
                      'courses': session.query(D.Course).filter_by(tenant_id='t_main').count()}
            return {**result, 'status': 'available', 'counts': counts}
    except Exception:
        # Do not leak credentials, SQL parameters or private records.
        logger.warning('campus_college_summary_unavailable institute_id=%s', institute.id)
        return {**result, 'status': 'unavailable', 'counts': None}


@router.get('/{campus_id}')
def campus_detail(campus_id: str, ctx=Depends(auth)):
    with ControlSession() as session:
        campus = permitted_campus(session, campus_id, ctx)
        colleges = session.query(Institute).join(CampusCollege, CampusCollege.institute_id == Institute.id).filter(
            CampusCollege.campus_id == campus.id, Institute.owner_tenant_id == campus.owner_tenant_id).all()
        leaders = []
        if platform(ctx):
            leaders = [{'institute_id': row.identity_institute_id, 'user_id': row.user_id} for row in session.query(CampusLeadership).filter_by(campus_id=campus.id).all()]
        header = campus_payload(campus)
    with ThreadPoolExecutor(max_workers=4) as executor:
        summaries = list(executor.map(college_summary, colleges))
    totals = {key: sum(row['counts'][key] for row in summaries if row['counts'] is not None)
              for key in ('students', 'employees', 'departments', 'programmes', 'courses')}
    return {'campus': header, 'colleges': summaries, 'totals': totals,
            'complete': all(row['counts'] is not None for row in summaries), 'leaders': leaders, 'can_manage': platform(ctx)}
