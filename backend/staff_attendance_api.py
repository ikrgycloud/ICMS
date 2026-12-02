"""Attendance register used by HR and each teacher's own portal."""
import re
from fastapi import APIRouter, Depends, HTTPException
from core import auth, db
from domain_api import is_operational_superadmin
from models import User
import domain_models as D
from staff_attendance import attendance_month, local_today, month_bounds

router = APIRouter(prefix='/api', tags=['Staff attendance'])


def valid_month(value):
    value = value or local_today().strftime('%Y-%m')
    if not re.fullmatch(r'[0-9]{4}-(0[1-9]|1[0-2])', value):
        raise HTTPException(422, 'Choose a month in YYYY-MM format')
    try:
        month_bounds(value)
    except ValueError:
        raise HTTPException(422, 'Choose a valid month')
    return value


@router.get('/hr/staff-attendance')
def register(month: str = '', ctx=Depends(auth), s=Depends(db)):
    if ctx.get('office_n') not in {24, 25} and not is_operational_superadmin(ctx):
        raise HTTPException(403, 'HR or institute Super Admin access required')
    month = valid_month(month)
    rows = s.query(D.StaffMember).filter_by(tenant_id=ctx['tenant_id'], status='active').order_by(D.StaffMember.name).all()
    users = {row.id: row.office_n for row in s.query(User).filter_by(tenant_id=ctx['tenant_id']).all()}
    teachers = [staff for staff in rows if (staff.office_n or users.get(staff.user_id)) in {10, 11, 12, 13, 14}]
    return {'month': month, 'policy': 'Past scheduled working days without attendance or approved paid leave count as absence. Today and future days remain pending. Approved unpaid leave and absence are never counted twice. Payroll uses calendar-day proration.',
            'teachers': [{'id': staff.id, 'name': staff.name, 'employee_code': staff.emp_id, **attendance_month(s, ctx['tenant_id'], staff.id, month)} for staff in teachers]}


@router.get('/portal/faculty/attendance')
def own_attendance(month: str = '', ctx=Depends(auth), s=Depends(db)):
    if ctx.get('office_n') not in {10, 11, 12, 13, 14}:
        raise HTTPException(403, 'Teaching faculty access required')
    staff = s.query(D.StaffMember).filter_by(tenant_id=ctx['tenant_id'], user_id=ctx['sub'], status='active').first()
    if not staff:
        raise HTTPException(404, 'Teacher profile not found')
    month = valid_month(month)
    return {'month': month, 'name': staff.name, **attendance_month(s, ctx['tenant_id'], staff.id, month)}
