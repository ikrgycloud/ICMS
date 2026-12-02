"""Resolve registered rooms eligible for a department's campus."""
from fastapi import HTTPException
from sqlalchemy import or_
from models import OrgScope
import domain_models as D


def department_rooms(s, tenant_id, department_id):
    department = s.query(D.Department).filter_by(id=department_id, tenant_id=tenant_id).first()
    if not department:
        raise HTTPException(404, 'Department not found')
    campuses = s.query(OrgScope.id).filter(OrgScope.tenant_id == tenant_id, OrgScope.level == 'campus', or_(OrgScope.id == department.campus, OrgScope.name == department.campus))
    return s.query(D.CampusBuildingRoom, D.CampusBuilding).join(D.CampusBuilding, D.CampusBuilding.id == D.CampusBuildingRoom.building_id).filter(
        D.CampusBuildingRoom.tenant_id == tenant_id, D.CampusBuilding.tenant_id == tenant_id,
        D.CampusBuilding.campus_id.in_(campuses),
        or_(D.CampusBuildingRoom.department_id == department_id, D.CampusBuildingRoom.department_id.is_(None))
    ).order_by(D.CampusBuilding.code, D.CampusBuildingRoom.floor, D.CampusBuildingRoom.number)


def room_label(room, building):
    return f'{building.code} / {room.number}'


def resolve_section_room(s, tenant_id, department_id, room_id):
    match = department_rooms(s, tenant_id, department_id).filter(D.CampusBuildingRoom.id == room_id).first()
    if not match:
        raise HTTPException(422, 'Choose a room assigned to this department or a shared room in its campus')
    room, building = match
    return room_label(room, building)
