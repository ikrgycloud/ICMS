"""Campus Head-owned building, room and department allocation register."""
import os
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, ConfigDict
from sqlalchemy.exc import IntegrityError
from core import auth, db, uid, write_audit
from domain_api import _campus_head_scope, is_operational_superadmin
from models import OrgScope
import domain_models as D

router = APIRouter(prefix='/api/campus-facilities', tags=['campus facilities'])


class BuildingIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    code: str = Field(min_length=1, max_length=30)
    name: str = Field(min_length=1, max_length=120)
    floors: int = Field(default=1, ge=1, le=200)
    campus_id: str = ''


class RoomIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    number: str = Field(min_length=1, max_length=30)
    floor: int = Field(default=0, ge=0, le=199)
    kind: Literal['Classroom', 'Laboratory', 'Office', 'Seminar hall', 'Other'] = 'Classroom'
    capacity: int = Field(default=0, ge=0, le=10000)
    department_id: str | None = None


def facility_scope(s, ctx, campus_id='', building_id=''):
    if not is_operational_superadmin(ctx):
        campus = _campus_head_scope(s, ctx)
        if campus_id and campus_id != campus.id:
            raise HTTPException(403, 'You can manage only your assigned campus')
        return campus
    query = s.query(OrgScope).filter_by(tenant_id=ctx['tenant_id'], level='campus')
    if building_id and not campus_id:
        parent = s.query(D.CampusBuilding).filter_by(id=building_id, tenant_id=ctx['tenant_id']).first()
        if not parent:
            raise HTTPException(404, 'Building not found in this institute')
        campus_id = parent.campus_id
    campus = query.filter_by(id=campus_id).first() if campus_id else query.order_by(OrgScope.name, OrgScope.id).first()
    if not campus:
        raise HTTPException(404, 'No matching campus is configured in this institute')
    return campus


def departments(s, ctx, campus):
    return s.query(D.Department).filter(D.Department.tenant_id == ctx['tenant_id'], D.Department.campus.in_([campus.id, campus.name]), D.Department.status == 'active').order_by(D.Department.name).all()


def building(s, ctx, campus, building_id):
    row = s.query(D.CampusBuilding).filter_by(id=building_id, tenant_id=ctx['tenant_id'], campus_id=campus.id).first()
    if not row:
        raise HTTPException(404, 'Building not found in your campus')
    return row


def save(s, ctx, entity, action):
    try:
        write_audit(s, ctx['sub'], ctx['sub'], ctx['office_n'], action, entity, '', 'saved', 'Campus facilities update', ctx.get('auth_level', 'mfa'), commit=False)
        s.commit()
    except IntegrityError:
        s.rollback()
        raise HTTPException(409, 'Building code or room number already exists')
    return {'id': entity}


@router.get('')
def overview(campus_id: str = '', ctx=Depends(auth), s=Depends(db)):
    campus = facility_scope(s, ctx, campus_id)
    buildings = s.query(D.CampusBuilding).filter_by(tenant_id=ctx['tenant_id'], campus_id=campus.id).order_by(D.CampusBuilding.code).all()
    rooms = s.query(D.CampusBuildingRoom).filter(D.CampusBuildingRoom.tenant_id == ctx['tenant_id'], D.CampusBuildingRoom.building_id.in_([b.id for b in buildings])).order_by(D.CampusBuildingRoom.floor, D.CampusBuildingRoom.number).all()
    return {'campus': campus.name, 'campus_id': campus.id, 'can_select_campus': is_operational_superadmin(ctx),
            'campuses': [{'id': row.id, 'name': row.name} for row in s.query(OrgScope).filter_by(tenant_id=ctx['tenant_id'], level='campus').order_by(OrgScope.name, OrgScope.id).all()] if is_operational_superadmin(ctx) else [{'id': campus.id, 'name': campus.name}],
            'demo_available': os.getenv('DEMO_DATA_ENABLED', '').lower() == 'true',
            'summary': {'buildings': len(buildings), 'rooms': len(rooms), 'assigned_rooms': sum(bool(r.department_id) for r in rooms), 'capacity': sum(r.capacity for r in rooms)},
            'departments': [{'id': d.id, 'name': d.name} for d in departments(s, ctx, campus)],
            'buildings': [{'id': b.id, 'code': b.code, 'name': b.name, 'floors': b.floors, 'room_count': sum(r.building_id == b.id for r in rooms)} for b in buildings],
            'rooms': [{'id': r.id, 'building_id': r.building_id, 'number': r.number, 'floor': r.floor, 'kind': r.kind, 'capacity': r.capacity, 'department_id': r.department_id} for r in rooms]}


@router.post('/buildings', status_code=201)
def create_building(body: BuildingIn, ctx=Depends(auth), s=Depends(db)):
    campus = facility_scope(s, ctx, body.campus_id)
    row = D.CampusBuilding(id=uid(), tenant_id=ctx['tenant_id'], campus_id=campus.id, **body.model_dump(exclude={'campus_id'}))
    row.code = row.code.upper()
    s.add(row)
    return save(s, ctx, row.id, 'campus.building.create')


@router.put('/buildings/{building_id}')
def update_building(building_id: str, body: BuildingIn, ctx=Depends(auth), s=Depends(db)):
    campus = facility_scope(s, ctx, body.campus_id, building_id)
    row = building(s, ctx, campus, building_id)
    if s.query(D.CampusBuildingRoom).filter(D.CampusBuildingRoom.building_id == row.id, D.CampusBuildingRoom.floor >= body.floors).first():
        raise HTTPException(422, 'Move rooms on higher floors before reducing the number of floors')
    for key, value in body.model_dump(exclude={'campus_id'}).items():
        setattr(row, key, value.upper() if key == 'code' else value)
    return save(s, ctx, row.id, 'campus.building.update')


def apply_room(s, ctx, campus, parent, body, row):
    if body.floor >= parent.floors:
        raise HTTPException(422, 'Room floor must be within the building; ground floor is 0')
    if body.department_id and body.department_id not in {d.id for d in departments(s, ctx, campus)}:
        raise HTTPException(422, 'Select an active department in your campus')
    for key, value in body.model_dump().items():
        setattr(row, key, (value or None) if key == 'department_id' else value)
    s.add(row)
    return save(s, ctx, row.id, 'campus.room.save')


@router.post('/buildings/{building_id}/rooms', status_code=201)
def create_room(building_id: str, body: RoomIn, ctx=Depends(auth), s=Depends(db)):
    campus = facility_scope(s, ctx, building_id=building_id)
    parent = building(s, ctx, campus, building_id)
    row = D.CampusBuildingRoom(id=uid(), tenant_id=ctx['tenant_id'], building_id=parent.id)
    return apply_room(s, ctx, campus, parent, body, row)


@router.put('/buildings/{building_id}/rooms/{room_id}')
def update_room(building_id: str, room_id: str, body: RoomIn, ctx=Depends(auth), s=Depends(db)):
    campus = facility_scope(s, ctx, building_id=building_id)
    parent = building(s, ctx, campus, building_id)
    row = s.query(D.CampusBuildingRoom).filter_by(id=room_id, building_id=parent.id, tenant_id=ctx['tenant_id']).first()
    if not row:
        raise HTTPException(404, 'Room not found')
    return apply_room(s, ctx, campus, parent, body, row)


@router.post('/demo')
def load_demo(campus_id: str = '', ctx=Depends(auth), s=Depends(db)):
    campus = facility_scope(s, ctx, campus_id)
    if os.getenv('DEMO_DATA_ENABLED', '').lower() != 'true':
        raise HTTPException(403, 'Sample facilities are available only in demo environments')
    depts = departments(s, ctx, campus)
    for code, name in [('DEMO-A', 'Demo Academic Block'), ('DEMO-B', 'Demo Science Block')]:
        parent = s.query(D.CampusBuilding).filter_by(tenant_id=ctx['tenant_id'], campus_id=campus.id, code=code).first()
        if parent:
            continue
        parent = D.CampusBuilding(id=uid(), tenant_id=ctx['tenant_id'], campus_id=campus.id, code=code, name=name, floors=2)
        s.add(parent)
        s.flush()
        for index, number in enumerate(['001', '002', '101', '102']):
            s.add(D.CampusBuildingRoom(id=uid(), tenant_id=ctx['tenant_id'], building_id=parent.id, number=number, floor=index // 2,
                kind='Laboratory' if code == 'DEMO-B' else 'Classroom', capacity=30 if code == 'DEMO-B' else 60,
                department_id=depts[index % len(depts)].id if depts and index < 3 else None))
    return save(s, ctx, campus.id, 'campus.facilities.demo')


@router.get('/room-options')
def academic_room_options(program_id: str = '', offering_id: str = '', ctx=Depends(auth), s=Depends(db)):
    from student_sections_api import access, scoped_query
    from domain_api import _offering_in_academic_scope
    from campus_rooms import department_rooms, room_label
    access(ctx)
    if offering_id:
        offering = s.query(D.CourseOffering).filter_by(id=offering_id, tenant_id=ctx['tenant_id']).first()
        if not offering or not _offering_in_academic_scope(s, offering, ctx):
            raise HTTPException(404, 'Course offering not found in your academic scope')
        course = s.query(D.Course).filter_by(id=offering.course_id, tenant_id=ctx['tenant_id']).first()
        if not course:
            raise HTTPException(404, 'Course not found')
        department_id = course.dept_id
    elif program_id:
        program = scoped_query(s, D.Program, ctx).filter(D.Program.id == program_id).first()
        if not program:
            raise HTTPException(404, 'Program not found in your academic scope')
        department_id = program.dept_id
    else:
        raise HTTPException(422, 'Choose a program or course offering first')
    return {'rooms': [{'id': room.id, 'number': room.number, 'building': building.name,
                       'building_code': building.code, 'floor': room.floor, 'capacity': room.capacity,
                       'shared': not room.department_id, 'label': room_label(room, building)}
                      for room, building in department_rooms(s, ctx['tenant_id'], department_id).all()]}
