"""Daily faculty attendance from published schedules, check-ins and approved leave."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import calendar
import hashlib
import json
from sqlalchemy import or_
import domain_models as D

UNPAID = {'unpaid', 'unpaid leave', 'lop', 'loss of pay', 'loss of pay leave', 'leave without pay', 'lwp'}


def local_today():
    return datetime.now(timezone(timedelta(hours=5, minutes=30))).date()


def month_bounds(month):
    year, number = map(int, month.split('-'))
    start = date(year, number, 1)
    return start, date(year, number, calendar.monthrange(year, number)[1])


def attendance_month(s, tenant_id, staff_id, month, today=None):
    today = today or local_today()
    start, end = month_bounds(month)
    staff = s.query(D.StaffMember).filter_by(id=staff_id, tenant_id=tenant_id).first()
    if not staff:
        # Legacy payroll profiles may predate tenant tagging on staff rows.
        # Every attendance/leave source below still requires the payroll tenant.
        from types import SimpleNamespace
        staff = SimpleNamespace(date_joined=start, dept_id=None, campus=None, program_id=None)
    join_date = staff.date_joined or start
    sessions = s.query(D.ClassSession).filter(D.ClassSession.tenant_id == tenant_id, D.ClassSession.faculty_id == staff_id, D.ClassSession.session_date >= start, D.ClassSession.session_date <= end).all()
    cancelled = {(row.timetable_entry_id, row.session_date) for row in sessions if (row.status or '').lower() == 'cancelled'}
    scheduled = {row.session_date for row in sessions if (row.status or '').lower() != 'cancelled' and row.session_date >= join_date}
    allocations = s.query(D.TeachingAllocation).filter(D.TeachingAllocation.tenant_id == tenant_id, D.TeachingAllocation.faculty_id == staff_id, D.TeachingAllocation.status.in_(['active', 'ended']), or_(D.TeachingAllocation.effective_from.is_(None), D.TeachingAllocation.effective_from <= end), or_(D.TeachingAllocation.effective_to.is_(None), D.TeachingAllocation.effective_to >= start)).all()
    entries = s.query(D.TimetableEntry).join(D.TimetablePlanWorkflow, D.TimetablePlanWorkflow.timetable_entry_id == D.TimetableEntry.id).filter(D.TimetableEntry.tenant_id == tenant_id, D.TimetablePlanWorkflow.tenant_id == tenant_id, D.TimetablePlanWorkflow.status == 'Published', D.TimetableEntry.status == 'active', D.TimetableEntry.section_id.in_([a.section_id for a in allocations])).all()
    for allocation in allocations:
        for entry in entries:
            if entry.section_id != allocation.section_id:
                continue
            begins = max(start, join_date, allocation.effective_from or start, entry.effective_from or (entry.created_at.date() if entry.created_at else start))
            ends = min(end, allocation.effective_to or end, entry.effective_to or end)
            day = begins
            while day <= ends:
                if day.weekday() == entry.day_of_week and (entry.id, day) not in cancelled:
                    scheduled.add(day)
                day += timedelta(days=1)
    holidays = set()
    events = s.query(D.AcademicCalendarEntry).filter(D.AcademicCalendarEntry.tenant_id == tenant_id, D.AcademicCalendarEntry.status == 'Published', D.AcademicCalendarEntry.start_date <= end).all()
    department = s.query(D.Department).filter_by(id=staff.dept_id, tenant_id=tenant_id).first() if staff.dept_id else None
    campus_names = {staff.campus, department.campus if department else None, 'All Campuses', 'All', '', None}
    for event in events:
        if (event.category or '').lower() not in {'holiday', 'holidays', 'vacation', 'non-working day'} or event.campus not in campus_names:
            continue
        if event.department_id and event.department_id != staff.dept_id or event.program_id and event.program_id != staff.program_id:
            continue
        day, last = max(start, event.start_date), min(end, event.end_date or event.start_date)
        while day <= last:
            holidays.add(day); day += timedelta(days=1)
    scheduled -= holidays
    checked_in = {row.on_date for row in s.query(D.StaffCheckIn).filter(D.StaffCheckIn.tenant_id == tenant_id, D.StaffCheckIn.staff_id == staff_id, D.StaffCheckIn.on_date >= start, D.StaffCheckIn.on_date <= min(end, today)).all()}
    checked_in.update(row.session_date for row in sessions if row.checked_in_at and row.session_date <= today and (row.status or '').lower() != 'cancelled')
    leaves = s.query(D.LeaveRequest).filter(D.LeaveRequest.tenant_id == tenant_id, D.LeaveRequest.staff_id == staff_id, D.LeaveRequest.status == 'approved', D.LeaveRequest.from_date <= end, D.LeaveRequest.to_date >= start).all()
    paid, unpaid = {}, {}
    for leave in leaves:
        kind = ' '.join((leave.kind or '').lower().replace('-', ' ').replace('_', ' ').split())
        target = unpaid if kind in UNPAID else paid
        day, last = max(start, leave.from_date), min(end, leave.to_date)
        while day <= last:
            target[day] = max(target.get(day, Decimal(0)), Decimal('.5') if leave.half_day else Decimal(1))
            day += timedelta(days=1)
    result = []
    for day in sorted(scheduled | set(paid) | set(unpaid) | checked_in):
        if day < join_date and day not in paid and day not in unpaid:
            continue
        lop = unpaid.get(day, Decimal(0))
        paid_part = min(paid.get(day, Decimal(0)), Decimal(1) - lop)
        missing = max(Decimal(0), Decimal(1) - lop - paid_part) if day in scheduled and day < today and day not in checked_in else Decimal(0)
        pending = day in scheduled and day >= today and day not in checked_in and lop + paid_part < 1
        status = 'unpaid_leave' if lop else 'present' if day in checked_in else 'paid_leave' if paid_part == 1 else 'absent' if missing else 'pending' if pending else 'paid_leave'
        result.append({'date': day.isoformat(), 'scheduled': day in scheduled, 'present': day in checked_in, 'paid_leave': float(paid_part), 'unpaid_leave': float(lop), 'absence': float(missing), 'pending': pending, 'status': status})
    # Exclude volatile pending/future rows: merely advancing through a non-working day must not invalidate payroll.
    fingerprint = hashlib.sha256(json.dumps([{key: row[key] for key in ('date', 'unpaid_leave', 'absence')} for row in result if row['unpaid_leave'] or row['absence']], sort_keys=True).encode()).hexdigest()
    return {'days': result, 'scheduled_work_days': len(scheduled), 'present_work_days': sum(row['scheduled'] and row['present'] for row in result),
            'absence_days': sum(row['absence'] for row in result), 'unpaid_leave_days': sum(row['unpaid_leave'] for row in result),
            'approved_paid_leave_days': sum(row['paid_leave'] for row in result), 'pending_work_days': sum(row['pending'] for row in result), 'fingerprint': fingerprint}
