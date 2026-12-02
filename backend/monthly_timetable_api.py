"""Read-only monthly faculty/class timetable for institute Super Admin and HOD."""
from datetime import datetime, timedelta
from fastapi import APIRouter, Depends, HTTPException
from core import auth, db
from domain_api import is_operational_superadmin, actor_department_id
from staff_attendance import month_bounds
from staff_attendance_api import valid_month
import domain_models as D

router = APIRouter(prefix='/api/academics/monthly-timetable', tags=['Monthly timetable'])


@router.get('')
def monthly_timetable(month: str = '', ctx=Depends(auth), s=Depends(db)):
    admin = is_operational_superadmin(ctx)
    if not admin and ctx.get('office_n') != 10:
        raise HTTPException(403, 'HOD or institute Super Admin access required')
    tenant = ctx['tenant_id']
    query = s.query(D.Section).filter_by(tenant_id=tenant)
    if not admin:
        department = actor_department_id(s, ctx)
        if not department:
            raise HTTPException(403, 'An assigned HOD department is required')
        query = query.filter_by(dept_id=department)
    sections = {row.id: row for row in query.all()}
    month = valid_month(month)
    start, end = month_bounds(month)
    courses = {row.id: row for row in s.query(D.Course).filter_by(tenant_id=tenant).all()}
    departments = {row.id: row for row in s.query(D.Department).filter_by(tenant_id=tenant).all()}
    faculty = {row.id: row for row in s.query(D.StaffMember).filter_by(tenant_id=tenant).all()}
    sessions = s.query(D.ClassSession).filter(D.ClassSession.tenant_id == tenant, D.ClassSession.section_id.in_(sections), D.ClassSession.session_date >= start, D.ClassSession.session_date <= end).all()
    allocations = s.query(D.TeachingAllocation).filter(D.TeachingAllocation.tenant_id == tenant, D.TeachingAllocation.section_id.in_(sections), D.TeachingAllocation.status.in_(['active', 'ended'])).all()
    entries = s.query(D.TimetableEntry).join(D.TimetablePlanWorkflow, D.TimetablePlanWorkflow.timetable_entry_id == D.TimetableEntry.id).filter(D.TimetableEntry.tenant_id == tenant, D.TimetablePlanWorkflow.tenant_id == tenant, D.TimetablePlanWorkflow.status == 'Published', D.TimetableEntry.status == 'active', D.TimetableEntry.section_id.in_(sections)).all()
    rows, materialized = [], {(row.timetable_entry_id, row.session_date) for row in sessions if row.timetable_entry_id}
    def add(identifier, section_id, day, begins, finishes, room, faculty_id, status, source):
        section = sections[section_id]
        course, dept, teacher = courses.get(section.course_id), departments.get(section.dept_id), faculty.get(faculty_id)
        rows.append({'id': identifier, 'date': day.isoformat(), 'day': day.strftime('%A'), 'start_time': begins, 'end_time': finishes, 'room': room or section.room or '', 'faculty_id': faculty_id or '', 'faculty': teacher.name if teacher else 'Unassigned', 'course': course.title if course else '', 'course_code': course.code if course else '', 'section': section.section_code, 'section_id': section.id, 'department_id': section.dept_id, 'department': dept.name if dept else '', 'status': status, 'source': source})
    for row in sessions:
        add(row.id, row.section_id, row.session_date, row.scheduled_start.strftime('%H:%M') if row.scheduled_start else '', row.scheduled_end.strftime('%H:%M') if row.scheduled_end else '', row.room, row.faculty_id, row.status, 'Class session')
    for entry in entries:
        day = max(start, entry.effective_from or (entry.created_at.date() if entry.created_at else start))
        last = min(end, entry.effective_to or end)
        while day <= last:
            if day.weekday() == entry.day_of_week and (entry.id, day) not in materialized:
                candidates = [a for a in allocations if a.section_id == entry.section_id and (not a.effective_from or a.effective_from <= day) and (not a.effective_to or a.effective_to >= day)]
                candidates.sort(key=lambda a: (a.effective_from or start, a.id), reverse=True)
                add(entry.id + ':' + day.isoformat(), entry.section_id, day, entry.start_time, entry.end_time, entry.room, candidates[0].faculty_id if candidates else None, 'scheduled', 'Published timetable')
            day += timedelta(days=1)
    rows.sort(key=lambda row: (row['date'], row['start_time'], row['faculty'], row['course_code']))
    return {'month': month, 'scope': 'Institute' if admin else 'Department', 'rows': rows,
            'departments': [{'id': key, 'name': departments[key].name} for key in sorted({section.dept_id for section in sections.values()}) if key in departments],
            'faculty': [{'id': key, 'name': faculty[key].name} for key in sorted({row['faculty_id'] for row in rows}) if key in faculty]}


@router.get('/pdf')
def monthly_timetable_pdf(month: str = '', faculty_id: str = '', department_id: str = '', search: str = '', on_date: str = '', ctx=Depends(auth), s=Depends(db)):
    from io import BytesIO
    from xml.sax.saxutils import escape
    from fastapi.responses import Response
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
    # Reuse the exact role/tenant/department authorization of the on-screen view.
    payload = monthly_timetable(month, ctx, s)
    if on_date:
        try:
            parsed = datetime.strptime(on_date, '%Y-%m-%d').date()
            if parsed.strftime('%Y-%m') != payload['month']:
                raise ValueError()
        except ValueError:
            raise HTTPException(422, 'Choose a date within the selected month')
    rows = [row for row in payload['rows'] if (not faculty_id or row['faculty_id'] == faculty_id)
            and (not department_id or row['department_id'] == department_id)
            and (not on_date or row['date'] == on_date)
            and search.lower() in f"{row['faculty']} {row['course_code']} {row['course']} {row['section']} {row['room']}".lower()]
    output = BytesIO()
    styles = getSampleStyleSheet()
    cell_style = styles['Normal'].clone('TimetableCell')
    cell_style.fontSize, cell_style.leading = 8, 11
    def cell(value):
        return Paragraph(escape(str(value or '—')), cell_style)
    content = [Paragraph('Monthly Timetable — ' + escape(payload['month']), styles['Title']),
               Paragraph(escape(payload['scope']) + ' schedule · ' + str(len(rows)) + ' classes', styles['Normal'])]
    filters = []
    if faculty_id:
        filters.append('Professor: ' + next((row['name'] for row in payload['faculty'] if row['id'] == faculty_id), faculty_id))
    if department_id:
        filters.append('Department: ' + next((row['name'] for row in payload['departments'] if row['id'] == department_id), department_id))
    if on_date:
        filters.append('Date: ' + on_date)
    if search:
        filters.append('Search: ' + search)
    if filters:
        content.append(Paragraph(escape(' | '.join(filters)), styles['Normal']))
    content.append(Spacer(1, 14))
    if rows:
        values = [[cell(label) for label in ['Date / day', 'Time', 'Professor', 'Course', 'Section', 'Room', 'Department', 'Status']]]
        for row in rows:
            values.append([cell(row['date'] + ' ' + row['day']), cell(row['start_time'] + '–' + row['end_time']), cell(row['faculty']),
                           cell(row['course_code'] + ' — ' + row['course']), cell(row['section']), cell(row['room']), cell(row['department']), cell(row['status'].replace('_', ' '))])
        table = Table(values, colWidths=[81, 66, 105, 151, 42, 70, 100, 78], repeatRows=1, hAlign='LEFT')
        table.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#e8eef5')),
            ('GRID', (0, 0), (-1, -1), .35, colors.HexColor('#d7dee8')), ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('TOPPADDING', (0, 0), (-1, -1), 7), ('BOTTOMPADDING', (0, 0), (-1, -1), 7)]))
        content.append(table)
    else:
        content.append(Paragraph('No classes match the selected month and filters.', styles['Normal']))
    def footer(canvas, document):
        canvas.saveState()
        canvas.setFont('Helvetica', 8)
        canvas.drawString(24, 16, 'ICMS · Monthly timetable')
        canvas.drawRightString(817, 16, f'Page {document.page}')
        canvas.restoreState()
    SimpleDocTemplate(output, pagesize=landscape(A4), leftMargin=24, rightMargin=24, topMargin=26, bottomMargin=32).build(content, onFirstPage=footer, onLaterPages=footer)
    return Response(output.getvalue(), media_type='application/pdf', headers={'Content-Disposition': f'attachment; filename="ICMS-monthly-timetable-{payload["month"]}.pdf"'})
