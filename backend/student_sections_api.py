"""Student cohorts share a roster and timetable; subject classes retain their workflows."""
import re
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError

import domain_models as D
from domain_api import (auth, db, uid, scoped_academic_query, is_operational_superadmin,
                        write_audit, actor_name, _proposal_payload, _timetable_plan_payload, _validate_existing_timetable_entry)

router = APIRouter(prefix="/api/academics/student-sections", tags=["Student sections"])


def access(ctx, write=False):
    allowed = {17} if write else {4, 5, 6, 10, 17, 41, 43}
    if ctx["office_n"] not in allowed and not is_operational_superadmin(ctx):
        raise HTTPException(403, "Only the Academic Coordinator may manage student sections" if write else "Academic section access is restricted")


def scoped_query(s, model, ctx):
    if ctx["office_n"] not in {4, 5}:
        return scoped_academic_query(s, model, ctx)
    ref = (ctx.get("scope_ref") or "").strip()
    if ctx.get("scope_level") != "campus" or not ref:
        raise HTTPException(403, "Campus leadership scope is required")
    schools = s.query(D.School.id).filter(D.School.tenant_id == ctx["tenant_id"],
        or_(D.School.id == ref, D.School.name == ref, D.School.code == ref))
    departments = s.query(D.Department.id).filter(D.Department.tenant_id == ctx["tenant_id"],
        or_(D.Department.campus == ref, D.Department.school_id.in_(schools)))
    return s.query(model).filter(model.tenant_id == ctx["tenant_id"], model.dept_id.in_(departments))


def get_group(s, ctx, identifier, write=False):
    access(ctx, write)
    group = scoped_query(s, D.StudentSection, ctx).filter(D.StudentSection.id == identifier).with_for_update().first()
    if not group:
        raise HTTPException(404, "Student section not found in your academic scope")
    return group


def commit(s):
    try:
        s.commit()
    except IntegrityError:
        s.rollback()
        raise HTTPException(409, "This section or assignment already exists; refresh and try again")


def audit(s, ctx, group, action, detail):
    try:
        write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], action,
                    f"student_section:{group.id}", "", "active", detail, commit=False)
    except IntegrityError:
        s.rollback()
        raise HTTPException(409, "This section or assignment already exists; refresh and try again")


def group_payload(s, group):
    program = s.get(D.Program, group.program_id)
    room = s.get(D.CampusBuildingRoom, group.room_id) if group.room_id else None
    building = s.get(D.CampusBuilding, room.building_id) if room else None
    from campus_rooms import room_label
    return {"id": group.id, "program_id": group.program_id, "program": program.name if program else "",
            "department_id": group.dept_id, "room_id": group.room_id, "room": room_label(room, building) if room and building else "", "academic_year": group.academic_year, "term": group.term,
            "semester": group.semester, "code": group.code, "capacity": group.capacity,
            "student_count": s.query(D.StudentSectionMember).filter_by(student_section_id=group.id).count(),
            "subject_count": s.query(D.Section).filter_by(student_section_id=group.id).count()}


class StudentSectionIn(BaseModel):
    room_id: str | None = None
    program_id: str
    academic_year: str = Field(min_length=1, max_length=32)
    term: str = Field(min_length=1, max_length=64)
    semester: int = Field(ge=1, le=20)
    code: str = Field(min_length=1, max_length=12)
    capacity: int = Field(default=60, ge=1, le=1000)


class SubjectLinksIn(BaseModel):
    offering_ids: list[str] = Field(min_length=1, max_length=50)


class SectionContextIn(BaseModel):
    academic_year: str = Field(min_length=7, max_length=7)
    term: str = Field(min_length=1, max_length=64)


def validate_year(value):
    value = value.strip()
    if not re.fullmatch(r'[0-9]{4}-[0-9]{2}', value) or int(value[-2:]) != (int(value[:4]) + 1) % 100:
        raise HTTPException(422, 'Academic year must use YYYY-YY consecutive-year format, for example 2026-27')
    return value


class MembersIn(BaseModel):
    student_ids: list[str] = Field(min_length=1, max_length=1000)


@router.get("")
def list_student_sections(ctx=Depends(auth), s=Depends(db)):
    access(ctx)
    groups = scoped_query(s, D.StudentSection, ctx).order_by(D.StudentSection.created_at.desc()).all()
    programs = scoped_query(s, D.Program, ctx).order_by(D.Program.name).all()
    return {"sections": [group_payload(s, group) for group in groups],
            "programs": [{"id": p.id, "code": p.code, "name": p.name} for p in programs],
            "can_manage": ctx["office_n"] == 17 or is_operational_superadmin(ctx)}


@router.post("")
def create_student_section(body: StudentSectionIn, ctx=Depends(auth), s=Depends(db)):
    access(ctx, True)
    program = scoped_query(s, D.Program, ctx).filter(D.Program.id == body.program_id).first()
    if not program:
        raise HTTPException(404, "Program not found in your academic scope")
    department = s.get(D.Department, program.dept_id)
    if not department or department.status == "archived":
        raise HTTPException(409, "An active department is required")
    values = {key: value.strip() if isinstance(value, str) else value for key, value in body.model_dump().items()}
    values['room_id'] = body.room_id or None
    if body.room_id:
        from campus_rooms import resolve_section_room
        resolve_section_room(s, ctx['tenant_id'], program.dept_id, body.room_id)
    values["code"] = values["code"].upper()
    values['academic_year'] = validate_year(values['academic_year'])
    if not all(values[key] for key in ("code", "academic_year", "term")):
        raise HTTPException(422, "Section code, academic year, and term are required")
    if body.semester > (program.duration_years or 1) * 2:
        raise HTTPException(422, "Semester exceeds the program duration")
    group = D.StudentSection(id=uid(), tenant_id=ctx["tenant_id"], dept_id=program.dept_id,
                             school_id=program.school_id or department.school_id, **values)
    s.add(group)
    audit(s, ctx, group, "student_section.create", f"Created {program.code} / {group.code}")
    commit(s)
    return {"section": group_payload(s, group)}


@router.patch('/{identifier}/context')
def correct_section_context(identifier: str, body: SectionContextIn, ctx=Depends(auth), s=Depends(db)):
    group = get_group(s, ctx, identifier, True)
    if s.query(D.Section).filter_by(tenant_id=ctx['tenant_id'], student_section_id=group.id).first() or s.query(D.StudentSectionMember).filter_by(student_section_id=group.id).first():
        raise HTTPException(409, 'Year and term can only be corrected before adding subjects or students')
    year, term = validate_year(body.academic_year), body.term.strip()
    if not term:
        raise HTTPException(422, 'Term is required')
    previous = f'{group.academic_year} / {group.term}'
    group.academic_year, group.term = year, term
    audit(s, ctx, group, 'student_section.context.correct', f'{previous} -> {year} / {term}')
    commit(s)
    return {'section': group_payload(s, group)}


def allocation_payload(s, proposal):
    version = s.query(D.AcademicProposalVersion).filter_by(proposal_id=proposal.id, version_no=proposal.version_no).first()
    return {**_proposal_payload(s, proposal), "rationale": version.rationale if version else ""}


def subject_payload(s, section):
    course = s.get(D.Course, section.course_id)
    faculty = s.get(D.StaffMember, section.faculty_person_id) if section.faculty_person_id else None
    proposals = s.query(D.AcademicProposal).filter_by(tenant_id=section.tenant_id, section_id=section.id, proposal_type="allocation").order_by(D.AcademicProposal.updated_at.desc()).all()
    slots = s.query(D.TimetableEntry).filter_by(tenant_id=section.tenant_id, section_id=section.id, status="active").order_by(D.TimetableEntry.day_of_week, D.TimetableEntry.start_time).all()
    plans = {p.timetable_entry_id: p for p in s.query(D.TimetablePlanWorkflow).filter_by(tenant_id=section.tenant_id, section_id=section.id).all()}
    return {"id": section.id, "offering_id": section.offering_id, "course_id": section.course_id,
            "code": course.code if course else "", "title": course.title if course else "", "credits": course.credits if course else 0,
            "faculty_id": section.faculty_person_id or "", "faculty": faculty.name if faculty else "Not assigned",
            "proposals": [allocation_payload(s, p) for p in proposals],
            "timetable": [{"id": slot.id, "day_of_week": slot.day_of_week, "start_time": slot.start_time,
                           "end_time": slot.end_time, "room": slot.room,
                           "plan": _timetable_plan_payload(plans[slot.id]) if slot.id in plans else None} for slot in slots]}


@router.get("/{identifier}")
def student_section_detail(identifier: str, ctx=Depends(auth), s=Depends(db)):
    group = get_group(s, ctx, identifier)
    classes = s.query(D.Section).filter_by(tenant_id=ctx["tenant_id"], student_section_id=group.id).all()
    linked = {section.offering_id for section in classes}
    offerings = s.query(D.CourseOffering).filter_by(tenant_id=ctx["tenant_id"], program_id=group.program_id,
        academic_year=group.academic_year, term=group.term, semester=group.semester).all()
    choices = []
    for offering in offerings:
        if offering.id in linked:
            continue
        course = s.get(D.Course, offering.course_id)
        requirements = s.query(D.HODInput).filter_by(tenant_id=ctx["tenant_id"], offering_id=offering.id).first()
        choices.append({"id": offering.id, "code": course.code if course else "", "title": course.title if course else "",
                        "requirements_ready": bool(requirements and requirements.status == "Submitted" and requirements.required_sections > 0)})
    # Show programme subjects even before an offering exists, without making
    # them selectable or bypassing curriculum and HOD approval requirements.
    offered_courses = {offering.course_id for offering in offerings}
    catalog = s.query(D.Course).filter_by(tenant_id=ctx['tenant_id'], program_id=group.program_id,
        dept_id=group.dept_id, semester=group.semester, status='Active').order_by(D.Course.code).all()
    unoffered = [{"id": course.id, "code": course.code, "title": course.title}
                for course in catalog if course.id not in offered_courses]
    contexts = s.query(D.CourseOffering.academic_year, D.CourseOffering.term).filter_by(
        tenant_id=ctx['tenant_id'], program_id=group.program_id, semester=group.semester).distinct().all()
    other_contexts = [{"academic_year": year, "term": term} for year, term in contexts
                      if (year, term) != (group.academic_year, group.term)]
    members = s.query(D.Student).join(D.StudentSectionMember, D.StudentSectionMember.student_id == D.Student.id).filter(
        D.StudentSectionMember.student_section_id == group.id, D.Student.tenant_id == ctx["tenant_id"]).all()
    candidates = s.query(D.Student).filter_by(tenant_id=ctx["tenant_id"], program_id=group.program_id, semester=group.semester, status="active").order_by(D.Student.roll_no).all()
    faculty = s.query(D.StaffMember).filter(D.StaffMember.tenant_id == ctx["tenant_id"], D.StaffMember.dept_id == group.dept_id,
        D.StaffMember.status == "active", D.StaffMember.office_n.in_({10, 11, 12, 13, 14})).order_by(D.StaffMember.name).all()
    return {"section": group_payload(s, group), "subjects": [subject_payload(s, section) for section in classes],
            "offerings": choices, "unoffered_subjects": unoffered, "other_offering_contexts": other_contexts,
            "members": [{"id": m.id, "name": m.name, "roll_no": m.roll_no} for m in members],
            "student_options": [{"id": m.id, "name": m.name, "roll_no": m.roll_no} for m in candidates],
            "faculty": [{"id": f.id, "name": f.name, "designation": f.designation} for f in faculty]}


def validate_roster(s, group, student_ids):
    students = s.query(D.Student).filter(D.Student.id.in_(student_ids), D.Student.tenant_id == group.tenant_id,
        D.Student.program_id == group.program_id, D.Student.semester == group.semester,
        D.Student.status == "active").all()
    if len(students) != len(student_ids):
        raise HTTPException(422, "All students must be active in this program and semester")
    other = s.query(D.StudentSectionMember).join(D.StudentSection, D.StudentSection.id == D.StudentSectionMember.student_section_id).filter(
        D.StudentSection.tenant_id == group.tenant_id, D.StudentSection.program_id == group.program_id,
        D.StudentSection.academic_year == group.academic_year, D.StudentSection.term == group.term,
        D.StudentSection.semester == group.semester, D.StudentSection.id != group.id,
        D.StudentSectionMember.student_id.in_(student_ids)).first()
    if other:
        raise HTTPException(409, "A selected student already belongs to another section in this term")
    if len(student_ids) > group.capacity:
        raise HTTPException(409, "Student section capacity would be exceeded")


def synchronize_roster(s, group, student_ids, classes):
    """Keep existing enrollments; only add/reactivate the explicitly selected cohort."""
    existing = {m.student_id for m in s.query(D.StudentSectionMember).filter_by(student_section_id=group.id).all()}
    for student_id in student_ids - existing:
        s.add(D.StudentSectionMember(id=uid(), tenant_id=group.tenant_id, student_section_id=group.id, student_id=student_id))
    for section in classes:
        enrollments = {e.student_id: e for e in s.query(D.Enrollment).filter_by(tenant_id=group.tenant_id, section_id=section.id).all()}
        enrolled = {sid for sid, e in enrollments.items() if e.status == "enrolled"}
        if len(enrolled | student_ids) > section.capacity:
            raise HTTPException(409, "A subject class has insufficient capacity")
        for student_id in student_ids:
            if student_id in enrollments:
                if enrollments[student_id].status != "enrolled":
                    enrollments[student_id].status = "enrolled"
            else:
                s.add(D.Enrollment(id=uid(), tenant_id=group.tenant_id, student_id=student_id, section_id=section.id, status="enrolled"))


@router.post("/{identifier}/subjects")
def add_student_section_subjects(identifier: str, body: SubjectLinksIn, ctx=Depends(auth), s=Depends(db)):
    group = get_group(s, ctx, identifier, True)
    room_name = ''
    if group.room_id:
        from campus_rooms import resolve_section_room
        room_name = resolve_section_room(s, ctx['tenant_id'], group.dept_id, group.room_id)
    classes = s.query(D.Section).filter_by(tenant_id=ctx["tenant_id"], student_section_id=group.id).all()
    student_ids = {m.student_id for m in s.query(D.StudentSectionMember).filter_by(student_section_id=group.id).all()}
    for offering_id in set(body.offering_ids):
        offering = s.query(D.CourseOffering).filter_by(id=offering_id, tenant_id=ctx["tenant_id"], program_id=group.program_id,
            academic_year=group.academic_year, term=group.term, semester=group.semester).with_for_update().first()
        if not offering:
            raise HTTPException(422, "Subjects must belong to the section program, academic year, term, and semester")
        if any(section.offering_id == offering.id for section in classes):
            continue
        requirements = s.query(D.HODInput).filter_by(tenant_id=ctx["tenant_id"], offering_id=offering.id).first()
        if not requirements or requirements.status != "Submitted" or requirements.required_sections < 1:
            raise HTTPException(409, "Submit HOD requirements for each subject offering first")
        section = s.query(D.Section).filter_by(tenant_id=ctx["tenant_id"], offering_id=offering.id, section_code=group.code).first()
        if section and section.student_section_id and section.student_section_id != group.id:
            raise HTTPException(409, "This subject class already belongs to another student section")
        if not section:
            count = s.query(D.Section).filter_by(tenant_id=ctx["tenant_id"], offering_id=offering.id).count()
            if count >= requirements.required_sections:
                raise HTTPException(409, "HOD requirements must allow another section for this subject")
            section = D.Section(id=uid(), tenant_id=ctx["tenant_id"], offering_id=offering.id, course_id=offering.course_id,
                dept_id=group.dept_id, school_id=group.school_id, term=group.term, section_code=group.code,
                capacity=group.capacity, scope_ref=group.dept_id, schedule="", room_id=group.room_id, room=room_name)
            s.add(section)
        section.student_section_id = group.id
        classes.append(section)
        student_ids.update(e.student_id for e in s.query(D.Enrollment).filter_by(tenant_id=group.tenant_id, section_id=section.id, status="enrolled").all())
    for section in classes:
        for entry in s.query(D.TimetableEntry).filter_by(tenant_id=group.tenant_id, section_id=section.id, status="active").all():
            _validate_existing_timetable_entry(s, entry, section)
    validate_roster(s, group, student_ids)
    synchronize_roster(s, group, student_ids, classes)
    audit(s, ctx, group, "student_section.subjects.add", f"Subject offerings: {', '.join(body.offering_ids)}")
    commit(s)
    return {"section": group_payload(s, group)}


@router.post("/{identifier}/members")
def add_student_section_members(identifier: str, body: MembersIn, ctx=Depends(auth), s=Depends(db)):
    group = get_group(s, ctx, identifier, True)
    ids = {m.student_id for m in s.query(D.StudentSectionMember).filter_by(student_section_id=group.id).all()} | set(body.student_ids)
    validate_roster(s, group, ids)
    classes = s.query(D.Section).filter_by(tenant_id=group.tenant_id, student_section_id=group.id).all()
    synchronize_roster(s, group, ids, classes)
    audit(s, ctx, group, "student_section.members.add", f"Added {len(set(body.student_ids))} students; subject enrollments synchronized")
    commit(s)
    return {"section": group_payload(s, group)}
