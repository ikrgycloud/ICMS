# -*- coding: utf-8 -*-
"""
Domain model (Document §12 "Core entities").

These are the academic + administrative entities that make the 40 offices
*functional* — students, courses, sections, enrollment, attendance, marks,
results, fees, payments, library, HR/leave, hostel, transport, placements,
research, grievances, assets. They reuse the same Base/tenant_id convention
as the authority core in models.py.

Every table carries tenant_id; scoped tables also carry a scope_ref
(campus/department/program/section) so the authority engine's scope filter
applies uniformly.
"""
from datetime import datetime, date
from sqlalchemy import (Column, Integer, String, Boolean, Float, DateTime,
                        Date, Text, LargeBinary, ForeignKey, Index, UniqueConstraint)
from models import Base


# --------------------------------------------------------------------------- #
#  Academic structure
# --------------------------------------------------------------------------- #
class Department(Base):
    __tablename__ = "departments"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    code = Column(String)              # CSE, ECE, MEC, ...
    name = Column(String)
    campus = Column(String)            # scope_ref (campus)
    school_id = Column(String, ForeignKey("schools.id"), nullable=True, index=True)
    hod_person_id = Column(String, nullable=True)
    status = Column(String, default="active", nullable=False, index=True)


class School(Base):
    __tablename__ = "schools"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    code = Column(String, index=True)
    name = Column(String)
    dean_name = Column(String, default="")
    status = Column(String, default="active")


class Program(Base):
    __tablename__ = "programs"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    dept_id = Column(String, ForeignKey("departments.id"))
    school_id = Column(String, ForeignKey("schools.id"), nullable=True, index=True)
    code = Column(String)              # BTECH-CSE, MTECH-CSE, PHD-CSE
    name = Column(String)
    level = Column(String)             # UG / PG / Doctoral
    duration_years = Column(Integer, default=4)


class Course(Base):
    __tablename__ = "courses"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    dept_id = Column(String, ForeignKey("departments.id"))
    program_id = Column(String, ForeignKey("programs.id"), nullable=True)
    school_id = Column(String, ForeignKey("schools.id"), nullable=True, index=True)
    code = Column(String)              # CS101
    title = Column(String)
    credits = Column(Integer, default=3)
    semester = Column(Integer, default=1)
    description = Column(Text, default="")
    regulation = Column(String, default="R2023")
    course_type = Column(String, default="Core")
    category = Column(String, default="Professional Core")
    ltp = Column(String, default="3-0-0")
    prerequisite = Column(String, default="")
    status = Column(String, default="Active")


class CourseOffering(Base):
    """A course from the catalog offered for a specific academic term."""
    __tablename__ = "course_offerings"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    course_id = Column(String, ForeignKey("courses.id"), index=True)
    program_id = Column(String, ForeignKey("programs.id"), index=True)
    curriculum_version_id = Column(String, ForeignKey("curriculum_versions.id"), nullable=True, index=True)
    academic_year = Column(String, index=True)
    term = Column(String, index=True)
    semester = Column(Integer)
    status = Column(String, default="Draft", index=True)
    created_by = Column(String, default="")
    updated_by = Column(String, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)
    expected_completion_date = Column(Date, nullable=True)
    actual_completion_date = Column(Date, nullable=True)
    execution_status = Column(String, default="Not Started", index=True)
    execution_remarks = Column(Text, default="")
    course_start_date = Column(Date, nullable=True)
    execution_duration_months = Column(Integer, nullable=True)
    execution_completed_by = Column(String, default="")
    execution_completed_at = Column(DateTime, nullable=True)
    lab_marks = Column(Integer, nullable=True)
    mid_marks = Column(Integer, nullable=True)
    semester_marks = Column(Integer, nullable=True)
    mid1_completion_percentage = Column(Integer, nullable=True)
    mid2_remaining_syllabus_percentage = Column(Integer, nullable=True)


class HODInput(Base):
    __tablename__ = "course_offering_hod_inputs"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    offering_id = Column(String, ForeignKey("course_offerings.id"), unique=True, index=True)
    required_faculty_count = Column(Integer, default=0)
    required_sections = Column(Integer, default=0)
    expected_capacity = Column(Integer, default=0)
    delivery_type = Column(String, default="theory")
    remarks = Column(Text, default="")
    status = Column(String, default="Pending")
    created_by = Column(String, default="")
    updated_by = Column(String, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


class TimetablePlanWorkflow(Base):
    __tablename__ = "timetable_plan_workflows"
    __table_args__ = (Index("ix_timetable_plans_tenant_updated", "tenant_id", "updated_at"),)
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    offering_id = Column(String, ForeignKey("course_offerings.id"), index=True)
    section_id = Column(String, ForeignKey("sections.id"), index=True)
    timetable_entry_id = Column(String, ForeignKey("timetable_entries.id"), index=True)
    status = Column(String, default="Draft", index=True)
    last_action = Column(String, default="")
    reason = Column(Text, default="")
    submitted_by = Column(String, default="")
    updated_by = Column(String, default="")
    version_no = Column(Integer, default=1, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


class TimetableConflict(Base):
    __tablename__ = "timetable_conflicts"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    conflict_key = Column(String, unique=True, index=True)
    conflict_type = Column(String, index=True)
    severity = Column(String, default="Medium", index=True)
    status = Column(String, default="Active", index=True)
    left_entry_id = Column(String, ForeignKey("timetable_entries.id"), index=True)
    right_entry_id = Column(String, ForeignKey("timetable_entries.id"), index=True)
    resolution_note = Column(Text, default="")
    resolved_by = Column(String, default="")
    resolved_at = Column(DateTime, nullable=True)
    detected_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


class CurriculumExecutionIssue(Base):
    __tablename__ = "curriculum_execution_issues"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    offering_id = Column(String, ForeignKey("course_offerings.id"), index=True, nullable=True)
    course_id = Column(String, ForeignKey("courses.id"), index=True, nullable=True)
    curriculum_version_id = Column(String, ForeignKey("curriculum_versions.id"), index=True, nullable=True)
    issue_type = Column(String)
    description = Column(Text, default="")
    status = Column(String, default="Open", index=True)
    responsible_role = Column(String, default="Curriculum Officer")
    created_by = Column(String, default="")
    updated_by = Column(String, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


class ClassSessionCheckIn(Base):
    __tablename__ = "class_session_checkins"
    id = Column(String, primary_key=True); tenant_id = Column(String, index=True)
    session_id = Column(String, ForeignKey("class_sessions.id"), unique=True, index=True)
    faculty_id = Column(String, ForeignKey("staff_members.id"), index=True)
    checked_in_at = Column(DateTime, default=datetime.utcnow); created_by = Column(String, default="")


class StudentSection(Base):
    """A program/semester student cohort shared by several subject classes."""
    __tablename__ = "student_sections"
    __table_args__ = (UniqueConstraint("tenant_id", "program_id", "academic_year", "term", "semester", "code", name="uq_student_section_context"),)
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True, nullable=False)
    program_id = Column(String, ForeignKey("programs.id"), nullable=False)
    dept_id = Column(String, ForeignKey("departments.id"), nullable=False)
    school_id = Column(String, ForeignKey("schools.id"), nullable=True)
    academic_year = Column(String, nullable=False)
    term = Column(String, nullable=False)
    semester = Column(Integer, nullable=False)
    code = Column(String, nullable=False)
    room_id = Column(String, ForeignKey('campus_building_rooms.id'), nullable=True)
    capacity = Column(Integer, nullable=False, default=60)
    created_at = Column(DateTime, default=datetime.utcnow)


class StudentSectionMember(Base):
    __tablename__ = "student_section_members"
    __table_args__ = (UniqueConstraint("student_section_id", "student_id", name="uq_student_section_member"),)
    id = Column(String, primary_key=True)
    tenant_id = Column(String, nullable=False, index=True)
    student_section_id = Column(String, ForeignKey("student_sections.id"), nullable=False, index=True)
    student_id = Column(String, ForeignKey("students.id"), nullable=False, index=True)


class Section(Base):
    """A running class: a course offered in a term by a faculty member."""
    __tablename__ = "sections"
    __table_args__ = (
        Index("ix_sections_tenant_dept", "tenant_id", "dept_id"),
        Index("ix_sections_tenant_offering", "tenant_id", "offering_id"),
    )
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    course_id = Column(String, ForeignKey("courses.id"))
    offering_id = Column(String, ForeignKey("course_offerings.id"), nullable=True, index=True)
    student_section_id = Column(String, ForeignKey("student_sections.id"), nullable=True, index=True)
    dept_id = Column(String, ForeignKey("departments.id"))
    school_id = Column(String, ForeignKey("schools.id"), nullable=True, index=True)
    term = Column(String)              # 2025-Odd
    section_code = Column(String)      # A / B
    faculty_person_id = Column(String, nullable=True)
    room_id = Column(String, ForeignKey('campus_building_rooms.id'), nullable=True)
    room = Column(String, default="")
    schedule = Column(String, default="")   # "Mon 10:00, Wed 10:00"
    capacity = Column(Integer, default=60)
    scope_ref = Column(String, default="")  # department scope


class TeachingAllocation(Base):
    """Authoritative, time-bound faculty ownership of a teaching section."""
    __tablename__ = "teaching_allocations"
    __table_args__ = (
        Index("ix_teaching_allocations_faculty_status", "faculty_id", "status"),
        Index("ix_teaching_allocations_section_status", "section_id", "status"),
    )
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    faculty_id = Column(String, ForeignKey("staff_members.id"), index=True)
    course_id = Column(String, ForeignKey("courses.id"), index=True)
    section_id = Column(String, ForeignKey("sections.id"), index=True)
    academic_year = Column(String, default="")
    term = Column(String, default="")
    allocation_type = Column(String, default="primary")
    lecture_hours = Column(Float, default=0)
    lab_hours = Column(Float, default=0)
    tutorial_hours = Column(Float, default=0)
    workload_units = Column(Float, default=0)
    assigned_by = Column(String, default="")
    effective_from = Column(Date, nullable=True)
    effective_to = Column(Date, nullable=True)
    status = Column(String, default="draft", index=True)
    is_coordinator = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


class CourseMaterial(Base):
    __tablename__ = "course_materials"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    section_id = Column(String, ForeignKey("sections.id"), index=True)
    title = Column(String)
    description = Column(Text, default="")
    material_type = Column(String, default="document")
    resource_url = Column(String, default="")
    topic = Column(String, default="")
    status = Column(String, default="draft")
    uploaded_by = Column(String, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


# --------------------------------------------------------------------------- #
#  People: students & staff (distinct from auth Users)
# --------------------------------------------------------------------------- #
class Student(Base):
    __tablename__ = "students"
    __table_args__ = (
        Index("ix_students_tenant_campus_cgpa", "tenant_id", "campus", "cgpa"),
        Index("ix_students_tenant_scope_cgpa", "tenant_id", "campus_scope_id", "cgpa"),
    )
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    roll_no = Column(String, index=True)
    name = Column(String)
    email = Column(String, default="")
    program_id = Column(String, ForeignKey("programs.id"))
    dept_id = Column(String, ForeignKey("departments.id"))
    campus = Column(String, default="Main Campus")
    # Canonical campus ownership.  The legacy campus label is retained for
    # compatibility, but campus-leadership reads must use this stable scope id.
    campus_scope_id = Column(String, ForeignKey("org_scopes.id"), nullable=True, index=True)
    batch = Column(String)             # 2023
    semester = Column(Integer, default=1)
    section = Column(String, default="A")
    status = Column(String, default="active")   # active / graduated / suspended
    cgpa = Column(Float, default=0.0)
    hosteller = Column(Boolean, default=False)
    scholarship = Column(Boolean, default=False)
    blood_group = Column(String, default="")
    student_type = Column(String, default="Regular")
    user_id = Column(String, nullable=True)     # link to portal login if any


class StudentCalendarEvent(Base):
    __tablename__ = "student_calendar_events"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    student_id = Column(String, ForeignKey("students.id"), index=True)
    title = Column(String)
    note = Column(Text, default="")
    start_at = Column(DateTime, nullable=False)
    end_at = Column(DateTime, nullable=False)
    status = Column(String, default="active")
    created_by = Column(String, default="")
    updated_by = Column(String, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


class StudentCourseViewPreference(Base):
    __tablename__ = "student_course_view_preferences"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    student_id = Column(String, ForeignKey("students.id"), index=True)
    section_id = Column(String, ForeignKey("sections.id"), index=True)
    faculty_label = Column(String, default="")
    schedule_label = Column(String, default="")
    created_by = Column(String, default="")
    updated_by = Column(String, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


class StaffMember(Base):
    __tablename__ = "staff_members"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    emp_id = Column(String, index=True)
    name = Column(String)
    email = Column(String, default="")
    phone = Column(String, default="")
    office_hours = Column(String, default="")
    dept_id = Column(String, nullable=True)
    school_id = Column(String, ForeignKey("schools.id"), nullable=True, index=True)
    program_id = Column(String, ForeignKey("programs.id"), nullable=True, index=True)
    section_id = Column(String, ForeignKey("sections.id"), nullable=True, index=True)
    designation = Column(String)       # Professor, Assistant Professor, Clerk...
    office_n = Column(Integer, nullable=True)
    campus = Column(String, default="Main Campus")
    status = Column(String, default="active")
    date_joined = Column(Date, default=date.today)
    user_id = Column(String, nullable=True)


class FacultyRegistration(Base):
    __tablename__ = "faculty_registrations"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, nullable=False, index=True)
    staff_id = Column(String, ForeignKey("staff_members.id"), nullable=False, unique=True)
    details_json = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class FacultyDocument(Base):
    __tablename__ = "faculty_documents"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, nullable=False, index=True)
    staff_id = Column(String, ForeignKey("staff_members.id"), nullable=False, index=True)
    kind = Column(String, nullable=False)
    filename = Column(String, nullable=False)
    content_type = Column(String, nullable=False)
    content = Column(LargeBinary, nullable=False)


class PayrollEmployee(Base):
    __tablename__ = "payroll_employees"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    staff_member_id = Column(String, ForeignKey("staff_members.id"), index=True, nullable=False)
    employee_code = Column(String, unique=True, nullable=False)
    bank_account_no = Column(String, default="")
    bank_ifsc = Column(String, default="")
    pan_no = Column(String, default="")
    pf_no = Column(String, default="")
    esi_no = Column(String, default="")
    pay_mode = Column(String, default="bank_transfer")
    status = Column(String, default="active")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class PayrollSalaryStructure(Base):
    __tablename__ = "payroll_salary_structures"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    employee_id = Column(String, ForeignKey("payroll_employees.id"), index=True, nullable=False)

    basic_pay = Column(Float, default=0)
    hra = Column(Float, default=0)
    special_allowance = Column(Float, default=0)
    conveyance_allowance = Column(Float, default=0)
    medical_allowance = Column(Float, default=0)
    other_earnings = Column(Float, default=0)

    pf_employee_share = Column(Float, default=0)
    pf_employer_share = Column(Float, default=0)
    professional_tax = Column(Float, default=0)
    income_tax = Column(Float, default=0)
    loan_deduction = Column(Float, default=0)
    advance_deduction = Column(Float, default=0)
    other_deductions = Column(Float, default=0)

    effective_from = Column(DateTime, nullable=False)
    effective_to = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class PayrollRun(Base):
    __tablename__ = "payroll_runs"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    payroll_month = Column(String, nullable=False)
    run_name = Column(String, nullable=False)
    status = Column(String, default="draft")
    generated_by = Column(String, default="")
    reviewed_by = Column(String, default="")
    approved_by = Column(String, default="")
    payment_date = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class PayrollEntry(Base):
    __tablename__ = "payroll_entries"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    run_id = Column(String, ForeignKey("payroll_runs.id"), index=True, nullable=False)
    employee_id = Column(String, ForeignKey("payroll_employees.id"), index=True, nullable=False)

    gross_salary = Column(Float, default=0)
    total_earnings = Column(Float, default=0)
    total_deductions = Column(Float, default=0)
    net_salary = Column(Float, default=0)

    present_days = Column(Integer, default=0)
    paid_days = Column(Integer, default=0)
    leave_days = Column(Integer, default=0)

    payslip_status = Column(String, default="not_generated")
    payment_status = Column(String, default="pending")
    notes = Column(Text, default="")

    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class PayrollPayslip(Base):
    __tablename__ = "payroll_payslips"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    entry_id = Column(String, ForeignKey("payroll_entries.id"), index=True, nullable=False)
    pdf_url = Column(String, default="")
    generated_at = Column(DateTime, default=datetime.utcnow)
    viewed_at = Column(DateTime, nullable=True)


class PayrollPaymentPosting(Base):
    __tablename__ = "payroll_payment_postings"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    entry_id = Column(String, ForeignKey("payroll_entries.id"), index=True, nullable=False)
    payment_method = Column(String, default="bank_transfer")
    bank_ref_no = Column(String, default="")
    posted_by = Column(String, default="")
    posted_at = Column(DateTime, nullable=True)
    status = Column(String, default="pending")
    remarks = Column(Text, default="")


class StaffCheckIn(Base):
    __tablename__ = "staff_check_ins"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    staff_id = Column(String, ForeignKey("staff_members.id"), index=True)
    on_date = Column(Date, default=date.today, index=True)
    checked_in_at = Column(DateTime, default=datetime.utcnow)
    note = Column(String, default="")


class MentorAssignment(Base):
    __tablename__ = "mentor_assignments"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    faculty_id = Column(String, ForeignKey("staff_members.id"), index=True)
    student_id = Column(String, ForeignKey("students.id"), index=True)
    assigned_at = Column(DateTime, default=datetime.utcnow)
    status = Column(String, default="active")


class MentoringCase(Base):
    __tablename__ = "mentoring_cases"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    student_id = Column(String, ForeignKey("students.id"), index=True)
    mentor_id = Column(String, ForeignKey("staff_members.id"), index=True)
    department_id = Column(String, ForeignKey("departments.id"), index=True)
    category = Column(String, default="Academic Performance")
    risk_level = Column(String, default="low")
    status = Column(String, default="open", index=True)
    summary = Column(Text, default="")
    action_plan = Column(Text, default="")
    follow_up_date = Column(Date, nullable=True)
    referred_to_office = Column(String, default="")
    referred_to_user_id = Column(String, default="", index=True)
    referred_at = Column(DateTime, nullable=True)
    resolved_at = Column(DateTime, nullable=True)
    closed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


class MentoringNote(Base):
    __tablename__ = "mentoring_notes"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    case_id = Column(String, ForeignKey("mentoring_cases.id"), index=True)
    author_user_id = Column(String, ForeignKey("users.id"), index=True)
    author_name = Column(String, default="")
    note_type = Column(String, default="note")
    content = Column(Text, default="")
    created_at = Column(DateTime, default=datetime.utcnow)


class MentoringFollowUp(Base):
    __tablename__ = "mentoring_follow_ups"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    case_id = Column(String, ForeignKey("mentoring_cases.id"), index=True)
    scheduled_for = Column(Date, nullable=False, index=True)
    created_by = Column(String, ForeignKey("users.id"), index=True)
    completed_at = Column(DateTime, nullable=True)
    completed_by = Column(String, default="")
    outcome = Column(Text, default="")
    created_at = Column(DateTime, default=datetime.utcnow)


class FacultyFunctionalAssignment(Base):
    __tablename__ = "faculty_functional_assignments"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    faculty_id = Column(String, ForeignKey("staff_members.id"), index=True)
    role_key = Column(String, index=True)
    permission_key = Column(String, default="", index=True)
    scope_type = Column(String, default="")
    scope_ref = Column(String, default="", index=True)
    status = Column(String, default="active", index=True)
    valid_from = Column(DateTime, default=datetime.utcnow)
    valid_to = Column(DateTime, nullable=True)
    assigned_at = Column(DateTime, default=datetime.utcnow)


# --------------------------------------------------------------------------- #
#  Enrollment · attendance · assessment · results
# --------------------------------------------------------------------------- #
class Enrollment(Base):
    __tablename__ = "enrollments"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    student_id = Column(String, ForeignKey("students.id"))
    section_id = Column(String, ForeignKey("sections.id"))
    status = Column(String, default="enrolled")  # requested/enrolled/dropped
    requested_at = Column(DateTime, default=datetime.utcnow)
    grade = Column(String, default="")
    __table_args__ = (
        UniqueConstraint("tenant_id", "student_id", "section_id", name="uq_enrollment_student_section"),
        Index("ix_enrollments_tenant_section_status", "tenant_id", "section_id", "status"),
    )


class AttendanceRecord(Base):
    __tablename__ = "attendance_records"
    __table_args__ = (Index("ix_attendance_tenant_student_date", "tenant_id", "student_id", "on_date"),)
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    section_id = Column(String, ForeignKey("sections.id"))
    session_id = Column(String, ForeignKey("class_sessions.id"), nullable=True, index=True)
    student_id = Column(String, ForeignKey("students.id"))
    class_session_id = Column(String, ForeignKey("class_sessions.id"), nullable=True, index=True)
    on_date = Column(Date, default=date.today)
    present = Column(Boolean, default=True)
    status = Column(String, default="present")
    note = Column(String, default="")
    marked_by = Column(String, default="")
    version_no = Column(Integer, default=1)
    finalized_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow)


class AttendanceCorrectionRequest(Base):
    __tablename__ = "attendance_correction_requests"
    __table_args__ = (
        Index("ix_attendance_correction_requested_by", "requested_by"),
        Index("ix_attendance_correction_status", "status"),
        Index("ix_attendance_correction_workflow", "workflow_instance_id"),
    )
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    attendance_record_id = Column(String, ForeignKey("attendance_records.id"), index=True)
    class_session_id = Column(String, ForeignKey("class_sessions.id"), index=True)
    student_id = Column(String, ForeignKey("students.id"), index=True)
    section_id = Column(String, ForeignKey("sections.id"), index=True)
    requested_by = Column(String, ForeignKey("users.id"), index=True)
    original_status = Column(String)
    requested_status = Column(String)
    reason = Column(Text)
    workflow_instance_id = Column(String, ForeignKey("workflow_instances.id"), unique=True, index=True)
    status = Column(String, default="draft", index=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)
    applied_at = Column(DateTime, nullable=True)
    applied_by = Column(String, default="")


class AttendanceCondonationRequest(Base):
    __tablename__ = "attendance_condonation_requests"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    student_id = Column(String, ForeignKey("students.id"), index=True)
    section_id = Column(String, ForeignKey("sections.id"), index=True)
    attendance_percent = Column(Float, default=0)
    shortage_percent = Column(Float, default=0)
    reason = Column(Text, default="")
    requested_by = Column(String, ForeignKey("users.id"), index=True)
    workflow_id = Column(String, ForeignKey("workflow_instances.id"), unique=True, index=True)
    status = Column(String, default="submitted", index=True)
    decided_by = Column(String, default="")
    decided_at = Column(DateTime, nullable=True)
    invoice_id = Column(String, ForeignKey("fee_invoices.id"), nullable=True, index=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


class Assessment(Base):
    __tablename__ = "assessments"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    section_id = Column(String, ForeignKey("sections.id"))
    name = Column(String)              # Midterm / Endterm / Quiz 1
    max_marks = Column(Float, default=100)
    weight = Column(Float, default=1.0)
    locked = Column(Boolean, default=False)
    assessment_type = Column(String, default="exam")
    scheduled_at = Column(DateTime, nullable=True)
    end_at = Column(DateTime, nullable=True)
    published = Column(Boolean, default=False)
    instructions = Column(Text, default="")
    status = Column(String, default="draft")
    academic_year = Column(String, default="")
    created_by = Column(String, default="")
    updated_by = Column(String, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)
    published_at = Column(DateTime, nullable=True)
    published_by = Column(String, default="")
    marks_state = Column(String, default="draft", index=True)
    workflow_instance_id = Column(String, ForeignKey("workflow_instances.id"), nullable=True, unique=True, index=True)
    marks_submitted_by = Column(String, default="")
    marks_submitted_at = Column(DateTime, nullable=True)
    marks_approved_at = Column(DateTime, nullable=True)
    marks_published_at = Column(DateTime, nullable=True)
    marks_revision = Column(Integer, default=1)
    marks_return_comment = Column(Text, default="")


class Mark(Base):
    __tablename__ = "marks"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    assessment_id = Column(String, ForeignKey("assessments.id"))
    student_id = Column(String, ForeignKey("students.id"))
    score = Column(Float, default=0)
    entered_by = Column(String, default="")
    entered_at = Column(DateTime, default=datetime.utcnow)
    status = Column(String, default="published")
    published_at = Column(DateTime, nullable=True)
    published_by = Column(String, default="")
    is_valid = Column(Boolean, default=True)
    updated_at = Column(DateTime, default=datetime.utcnow)


class ResultSheet(Base):
    """A published result for a section/term (result publication ≠ marks entry)."""
    __tablename__ = "result_sheets"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    section_id = Column(String, ForeignKey("sections.id"))
    term = Column(String)
    status = Column(String, default="draft")   # draft/moderated/published
    published_by = Column(String, default="")
    published_at = Column(DateTime, nullable=True)
    academic_year = Column(String, default="")
    semester = Column(Integer, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow)


class StudentSubjectResult(Base):
    """Subject-level published outcomes; backlog state is derived, never manually cleared."""
    __tablename__ = "student_subject_results"
    __table_args__ = (Index("ix_subject_results_tenant_student_subject_attempt", "tenant_id", "student_id", "subject_code", "attempt"),)
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    student_id = Column(String, ForeignKey("students.id"), index=True)
    academic_year = Column(String, index=True)
    semester = Column(Integer, index=True)
    subject_code = Column(String)
    subject_title = Column(String)
    attempt = Column(Integer, default=1)
    outcome = Column(String)  # passed / failed / result_pending
    published_at = Column(DateTime, nullable=True)
    source = Column(String, default="examination")  # examination / development_sample
    course_id = Column(String, nullable=True)
    section_id = Column(String, nullable=True)
    result_sheet_id = Column(String, nullable=True)
    credits = Column(Float, default=0)
    grade = Column(String, default="")
    grade_point = Column(Float, nullable=True)
    percentage = Column(Float, nullable=True)
    total_score = Column(Float, nullable=True)
    max_score = Column(Float, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow)


class ExamScheduleEntry(Base):
    __tablename__ = "exam_schedule_entries"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    assessment_id = Column(String, ForeignKey("assessments.id"), nullable=True)
    section_id = Column(String, ForeignKey("sections.id"))
    academic_year = Column(String, index=True)
    semester = Column(Integer, index=True)
    exam_type = Column(String, default="exam")
    start_at = Column(DateTime, nullable=True)
    end_at = Column(DateTime, nullable=True)
    venue = Column(String, default="")
    mode = Column(String, default="Offline")
    status = Column(String, default="scheduled")  # scheduled/rescheduled/completed/cancelled
    version_no = Column(Integer, default=1)
    is_active = Column(Boolean, default=True)
    managed_by_office_n = Column(Integer, nullable=True)
    note = Column(Text, default="")
    created_by = Column(String, default="")
    updated_by = Column(String, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


class ExamScheduleHistory(Base):
    __tablename__ = "exam_schedule_history"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    schedule_id = Column(String, ForeignKey("exam_schedule_entries.id"))
    assessment_id = Column(String, ForeignKey("assessments.id"), nullable=True)
    change_type = Column(String, default="created")
    previous_start_at = Column(DateTime, nullable=True)
    previous_end_at = Column(DateTime, nullable=True)
    previous_venue = Column(String, default="")
    previous_status = Column(String, default="")
    new_start_at = Column(DateTime, nullable=True)
    new_end_at = Column(DateTime, nullable=True)
    new_venue = Column(String, default="")
    new_status = Column(String, default="")
    note = Column(Text, default="")
    created_by = Column(String, default="")
    created_at = Column(DateTime, default=datetime.utcnow)


class ExamSeatAssignment(Base):
    __tablename__ = "exam_seat_assignments"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    schedule_id = Column(String, ForeignKey("exam_schedule_entries.id"), nullable=True)
    assessment_id = Column(String, ForeignKey("assessments.id"), nullable=True)
    student_id = Column(String, ForeignKey("students.id"), index=True)
    seat_label = Column(String, default="")
    seat_zone = Column(String, default="")
    note = Column(Text, default="")
    assigned_by = Column(String, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


# --------------------------------------------------------------------------- # --------------------------------------------------------------------------- #
class Application(Base):
    __tablename__ = "applications"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    applicant_name = Column(String)
    email = Column(String, default="")
    program_id = Column(String, nullable=True)
    program_name = Column(String, default="")
    score = Column(Float, default=0)   # entrance rank/score
    status = Column(String, default="submitted")  # submitted/verified/offered/admitted/rejected
    # ``status`` is retained for compatibility with the original admissions
    # endpoints.  New work is driven by the canonical state and version below.
    current_status = Column(String, default="SUBMITTED", index=True)
    status_version = Column(Integer, default=0, nullable=False)
    cycle_id = Column(String, ForeignKey("admission_cycles.id"), nullable=True, index=True)
    cycle_program_id = Column(String, ForeignKey("admission_cycle_programs.id"), nullable=True, index=True)
    application_no = Column(String, nullable=True, index=True)
    phone = Column(String, default="")
    date_of_birth = Column(Date, nullable=True)
    gender = Column(String, default="")
    campus = Column(String, default="")
    category_code = Column(String, default="")
    quota_code = Column(String, default="")
    profile_json = Column(Text, default="{}")
    selected_program_id = Column(String, ForeignKey("programs.id"), nullable=True)
    allocated_program_id = Column(String, ForeignKey("programs.id"), nullable=True)
    submitted_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


# --------------------------------------------------------------------------- #
#  Admissions foundation (Phase 1).  These tables retain detailed process
#  state; Application.current_status is only the lifecycle projection.
# --------------------------------------------------------------------------- #
class AdmissionCycle(Base):
    __tablename__ = "admission_cycles"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    code = Column(String, index=True)
    name = Column(String)
    academic_year = Column(String, index=True)
    campus = Column(String, default="", index=True)
    opens_at = Column(DateTime, nullable=True)
    closes_at = Column(DateTime, nullable=True)
    status = Column(String, default="draft")
    configuration_json = Column(Text, default="{}")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


class AdmissionCycleProgram(Base):
    __tablename__ = "admission_cycle_programs"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    cycle_id = Column(String, ForeignKey("admission_cycles.id"), index=True)
    program_id = Column(String, ForeignKey("programs.id"), index=True)
    campus = Column(String, default="", index=True)
    application_fee = Column(Float, default=0)
    admission_fee = Column(Float, default=0)
    intake = Column(Integer, default=0)
    assessment_mode = Column(String, default="merit")
    settings_json = Column(Text, default="{}")
    active = Column(Boolean, default=True)


class AdmissionDocumentRequirement(Base):
    __tablename__ = "admission_document_requirements"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    cycle_id = Column(String, ForeignKey("admission_cycles.id"), index=True)
    program_id = Column(String, ForeignKey("programs.id"), nullable=True)
    document_type = Column(String)
    mandatory = Column(Boolean, default=True)
    allowed_mime_types = Column(String, default="")
    max_size_bytes = Column(Integer, nullable=True)
    active = Column(Boolean, default=True)


class ApplicationPreference(Base):
    __tablename__ = "application_preferences"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    application_id = Column(String, ForeignKey("applications.id"), index=True)
    program_id = Column(String, ForeignKey("programs.id"), index=True)
    preference_rank = Column(Integer)
    submitted_at = Column(DateTime, default=datetime.utcnow)
    revised_at = Column(DateTime, nullable=True)


class ApplicationDocument(Base):
    __tablename__ = "application_documents"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    application_id = Column(String, ForeignKey("applications.id"), index=True)
    requirement_id = Column(String, ForeignKey("admission_document_requirements.id"), nullable=True)
    document_type = Column(String)
    storage_key = Column(String, default="")
    file_name = Column(String, default="")
    mime_type = Column(String, default="")
    checksum = Column(String, default="")
    verification_status = Column(String, default="pending")
    verified_by_user_id = Column(String, ForeignKey("users.id"), nullable=True)
    verified_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class ApplicationReview(Base):
    __tablename__ = "application_reviews"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    application_id = Column(String, ForeignKey("applications.id"), index=True)
    review_type = Column(String)
    status = Column(String, default="open")
    reviewer_user_id = Column(String, ForeignKey("users.id"), nullable=True)
    notes = Column(Text, default="")
    due_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    resolved_at = Column(DateTime, nullable=True)


class AdmissionEligibilityRule(Base):
    __tablename__ = "admission_eligibility_rules"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    cycle_id = Column(String, ForeignKey("admission_cycles.id"), index=True)
    program_id = Column(String, ForeignKey("programs.id"), nullable=True)
    quota_code = Column(String, default="")
    rule_key = Column(String)
    criteria_json = Column(Text, default="{}")
    active = Column(Boolean, default=True)
    version = Column(Integer, default=1)


class ApplicationEligibilityCheck(Base):
    __tablename__ = "application_eligibility_checks"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    application_id = Column(String, ForeignKey("applications.id"), index=True)
    rule_id = Column(String, ForeignKey("admission_eligibility_rules.id"), nullable=True)
    check_type = Column(String)
    outcome = Column(String, default="pending")
    evaluated_values_json = Column(Text, default="{}")
    reason = Column(Text, default="")
    evaluated_by_user_id = Column(String, ForeignKey("users.id"), nullable=True)
    evaluated_at = Column(DateTime, nullable=True)
    quota_id = Column(String, ForeignKey("admission_quotas.id"), nullable=True, index=True)
    evaluation_run_id = Column(String, ForeignKey("eligibility_evaluation_runs.id"), nullable=True, index=True)
    rule_version = Column(Integer, default=1)


class ApplicationAssessment(Base):
    __tablename__ = "application_assessments"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    application_id = Column(String, ForeignKey("applications.id"), index=True)
    assessment_type = Column(String)
    score = Column(Float, nullable=True)
    rank = Column(Integer, nullable=True)
    percentile = Column(Float, nullable=True)
    max_score = Column(Float, nullable=True)
    merit_score = Column(Float, nullable=True, index=True)
    merit_context_json = Column(Text, default="{}")
    source = Column(String, default="")
    status = Column(String, default="pending")
    verified_by_user_id = Column(String, ForeignKey("users.id"), nullable=True)
    verified_at = Column(DateTime, nullable=True)


class AdmissionCounsellingSession(Base):
    __tablename__ = "admission_counselling_sessions"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    cycle_id = Column(String, ForeignKey("admission_cycles.id"), index=True)
    campus = Column(String, default="")
    scheduled_at = Column(DateTime, nullable=True)
    mode = Column(String, default="offline")
    location = Column(String, default="")
    status = Column(String, default="scheduled")


class ApplicationCounselling(Base):
    __tablename__ = "application_counselling"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    application_id = Column(String, ForeignKey("applications.id"), index=True)
    session_id = Column(String, ForeignKey("admission_counselling_sessions.id"), nullable=True)
    attendance_status = Column(String, default="pending")
    choices_json = Column(Text, default="[]")
    outcome = Column(String, default="pending")
    counsellor_user_id = Column(String, ForeignKey("users.id"), nullable=True)
    recorded_at = Column(DateTime, nullable=True)
    recommended_program_id = Column(String, ForeignKey("programs.id"), nullable=True)
    recommended_quota_id = Column(String, ForeignKey("admission_quotas.id"), nullable=True)
    preference_rank = Column(Integer, nullable=True)
    remarks = Column(Text, default="")


class AdmissionQuota(Base):
    __tablename__ = "admission_quotas"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    cycle_id = Column(String, ForeignKey("admission_cycles.id"), index=True)
    code = Column(String)
    name = Column(String)
    category_code = Column(String, default="")
    active = Column(Boolean, default=True)
    program_id = Column(String, ForeignKey("programs.id"), nullable=True, index=True)
    description = Column(Text, default="")
    priority = Column(Integer, default=0)


class EligibilityEvaluationRun(Base):
    __tablename__ = "eligibility_evaluation_runs"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    application_id = Column(String, ForeignKey("applications.id"), index=True)
    initiated_by_user_id = Column(String, ForeignKey("users.id"), nullable=True)
    outcome = Column(String, default="pending")
    context_json = Column(Text, default="{}")
    started_at = Column(DateTime, default=datetime.utcnow)
    completed_at = Column(DateTime, nullable=True)


class AdmissionSeatPool(Base):
    __tablename__ = "admission_seat_pools"
    __table_args__ = (UniqueConstraint("tenant_id", "cycle_id", "campus", "program_id",
                                       "quota_id", "category_code", "intake_key",
                                       name="uq_admission_seat_pool_scope"),)
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    cycle_id = Column(String, ForeignKey("admission_cycles.id"), index=True)
    campus = Column(String, default="", index=True)
    program_id = Column(String, ForeignKey("programs.id"), index=True)
    quota_id = Column(String, ForeignKey("admission_quotas.id"), nullable=True)
    category_code = Column(String, default="")
    intake_key = Column(String, default="")
    capacity = Column(Integer, default=0)
    reserved_capacity = Column(Integer, default=0)
    status = Column(String, default="open")


class AdmissionSeatAllocation(Base):
    __tablename__ = "admission_seat_allocations"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    application_id = Column(String, ForeignKey("applications.id"), index=True)
    seat_pool_id = Column(String, ForeignKey("admission_seat_pools.id"), index=True)
    round_no = Column(Integer, default=1)
    status = Column(String, default="allocated")
    merit_rank = Column(Integer, nullable=True)
    expires_at = Column(DateTime, nullable=True)
    waitlist_position = Column(Integer, nullable=True)
    released_at = Column(DateTime, nullable=True)
    release_reason = Column(Text, default="")
    created_at = Column(DateTime, default=datetime.utcnow)


class AdmissionOffer(Base):
    __tablename__ = "admission_offers"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    application_id = Column(String, ForeignKey("applications.id"), index=True)
    allocation_id = Column(String, ForeignKey("admission_seat_allocations.id"), nullable=True)
    offer_no = Column(String, index=True)
    status = Column(String, default="draft")
    conditions_json = Column(Text, default="[]")
    issued_at = Column(DateTime, nullable=True)
    expires_at = Column(DateTime, nullable=True)
    accepted_at = Column(DateTime, nullable=True)
    declined_at = Column(DateTime, nullable=True)
    workflow_id = Column(String, ForeignKey("workflow_instances.id"), nullable=True)
    program_id = Column(String, ForeignKey("programs.id"), nullable=True)
    campus = Column(String, default="")
    quota_id = Column(String, ForeignKey("admission_quotas.id"), nullable=True)


class AdmissionFeeResolution(Base):
    __tablename__ = "admission_fee_resolutions"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    application_id = Column(String, ForeignKey("applications.id"), index=True)
    resolution_type = Column(String)
    approved_amount = Column(Float, default=0)
    due_at = Column(DateTime, nullable=True)
    status = Column(String, default="pending")
    decided_by_user_id = Column(String, ForeignKey("users.id"), nullable=True)
    notes = Column(Text, default="")


class AdmissionFinanceClearance(Base):
    __tablename__ = "admission_finance_clearances"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    application_id = Column(String, ForeignKey("applications.id"), index=True)
    invoice_id = Column(String, ForeignKey("fee_invoices.id"), nullable=True)
    accounts_status = Column(String, default="pending")
    finance_status = Column(String, default="pending")
    accounts_user_id = Column(String, ForeignKey("users.id"), nullable=True)
    finance_user_id = Column(String, ForeignKey("users.id"), nullable=True)
    notes = Column(Text, default="")
    updated_at = Column(DateTime, default=datetime.utcnow)
    total_payable = Column(Float, default=0)
    total_paid = Column(Float, default=0)
    total_waived = Column(Float, default=0)
    balance = Column(Float, default=0)
    cleared_at = Column(DateTime, nullable=True)


class Guardian(Base):
    __tablename__ = "guardians"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    name = Column(String)
    email = Column(String, default="")
    phone = Column(String, default="")
    address = Column(Text, default="")


class ApplicationGuardian(Base):
    __tablename__ = "application_guardians"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    application_id = Column(String, ForeignKey("applications.id"), index=True)
    guardian_id = Column(String, ForeignKey("guardians.id"), index=True)
    relationship = Column(String)
    is_primary = Column(Boolean, default=False)


class StudentGuardian(Base):
    __tablename__ = "student_guardians"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    student_id = Column(String, ForeignKey("students.id"), index=True)
    guardian_id = Column(String, ForeignKey("guardians.id"), index=True)
    relationship = Column(String)
    is_primary = Column(Boolean, default=False)


class AdmissionWorkflowLink(Base):
    __tablename__ = "admission_workflow_links"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    application_id = Column(String, ForeignKey("applications.id"), index=True)
    workflow_id = Column(String, ForeignKey("workflow_instances.id"), index=True)
    purpose = Column(String)
    status = Column(String, default="active")


class AdmissionConversion(Base):
    __tablename__ = "admission_conversions"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    application_id = Column(String, ForeignKey("applications.id"), unique=True, index=True)
    student_id = Column(String, ForeignKey("students.id"), nullable=True)
    user_id = Column(String, ForeignKey("users.id"), nullable=True)
    status = Column(String, default="pending")
    student_identifier = Column(String, default="")
    converted_by_user_id = Column(String, ForeignKey("users.id"), nullable=True)
    converted_at = Column(DateTime, nullable=True)
    failure_reason = Column(Text, default="")


class ApplicantAccessToken(Base):
    __tablename__ = "applicant_access_tokens"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    application_id = Column(String, ForeignKey("applications.id"), index=True)
    token_hash = Column(String, unique=True, index=True)
    purpose = Column(String)
    expires_at = Column(DateTime)
    consumed_at = Column(DateTime, nullable=True)
    revoked_at = Column(DateTime, nullable=True)


class ApplicationStatusHistory(Base):
    __tablename__ = "application_status_history"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    application_id = Column(String, ForeignKey("applications.id"), index=True)
    from_status = Column(String, default="")
    to_status = Column(String)
    action = Column(String)
    status_version = Column(Integer)
    actor_id = Column(String, nullable=True)
    actor_name = Column(String, default="")
    office_n = Column(Integer, nullable=True)
    reason = Column(Text, default="")
    created_at = Column(DateTime, default=datetime.utcnow)


# --------------------------------------------------------------------------- #
#  Finance
# --------------------------------------------------------------------------- #
class FeeInvoice(Base):
    __tablename__ = "fee_invoices"
    __table_args__ = (Index("ix_fee_invoices_tenant_student", "tenant_id", "student_id"),)
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    student_id = Column(String, ForeignKey("students.id"))
    application_id = Column(String, ForeignKey("applications.id"), nullable=True, index=True)
    term = Column(String)
    invoice_type = Column(String, default="student_fee")
    challan_no = Column(String, default="")
    issued_at = Column(DateTime, nullable=True)
    issued_by_user_id = Column(String, ForeignKey("users.id"), nullable=True)
    invoice_number = Column(String, default="")
    academic_year_id = Column(String, nullable=True, index=True)
    semester_id = Column(String, nullable=True, index=True)
    fee_assignment_id = Column(String, default="")
    fee_structure_id = Column(String, ForeignKey("fee_structures.id"), nullable=True, index=True)
    gross_amount = Column(Float, default=0)
    scholarship_amount = Column(Float, default=0)
    waiver_amount = Column(Float, default=0)
    net_amount = Column(Float, default=0)
    amount = Column(Float, default=0)
    paid = Column(Float, default=0)
    status = Column(String, default="due")    # due/partial/paid/waived
    due_date = Column(Date, nullable=True)


class FinanceInvoiceReview(Base):
    __tablename__ = "finance_invoice_reviews"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    invoice_id = Column(String, ForeignKey("fee_invoices.id"), index=True)
    student_id = Column(String, default="", index=True)
    decision = Column(String, default="approved")
    remarks = Column(Text, default="")
    reviewed_by = Column(String, default="")
    reviewed_at = Column(DateTime, default=datetime.utcnow)
    created_at = Column(DateTime, default=datetime.utcnow)


class FinanceAdjustment(Base):
    __tablename__ = "finance_adjustments"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    invoice_id = Column(String, ForeignKey("fee_invoices.id"), index=True)
    student_id = Column(String, default="", index=True)
    adjustment_type = Column(String, default="credit")  # credit / debit / refund
    amount = Column(Float, default=0)
    reason = Column(Text, default="")
    status = Column(String, default="pending_review")  # pending_review / approved / rejected
    created_by = Column(String, default="")
    reviewed_by = Column(String, default="")
    remarks = Column(Text, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    reviewed_at = Column(DateTime, nullable=True)


class FeeWaiverRequest(Base):
    """A controlled fee waiver recommendation and its Accounts execution trail."""
    __tablename__ = "fee_waiver_requests"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    invoice_id = Column(String, ForeignKey("fee_invoices.id"), index=True, nullable=False)
    student_id = Column(String, ForeignKey("students.id"), index=True, nullable=False)
    amount = Column(Float, default=0, nullable=False)
    reason = Column(Text, default="", nullable=False)
    status = Column(String, default="pending_principal_approval", index=True)
    workflow_id = Column(String, ForeignKey("workflow_instances.id"), unique=True, index=True)
    requested_by = Column(String, default="", nullable=False)
    decided_by = Column(String, default="")
    executed_by = Column(String, default="")
    decision_remarks = Column(Text, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    decided_at = Column(DateTime, nullable=True)
    executed_at = Column(DateTime, nullable=True)


class FinanceReconciliation(Base):
    __tablename__ = "finance_reconciliations"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    period_start = Column(DateTime, nullable=True)
    period_end = Column(DateTime, nullable=True)
    opening_balance = Column(Float, default=0)
    total_collected = Column(Float, default=0)
    total_adjustments = Column(Float, default=0)
    closing_balance = Column(Float, default=0)
    status = Column(String, default="draft")  # draft / closed
    notes = Column(Text, default="")
    created_by = Column(String, default="")
    closed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class FinanceRefund(Base):
    __tablename__ = "finance_refunds"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    invoice_id = Column(String, ForeignKey("fee_invoices.id"), index=True)
    student_id = Column(String, default="", index=True)
    amount = Column(Float, default=0)
    reason = Column(Text, default="")
    status = Column(String, default="pending_approval")  # pending_approval / approved / rejected / executed
    created_by = Column(String, default="")
    approved_by = Column(String, default="")
    executed_by = Column(String, default="")
    remarks = Column(Text, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    approved_at = Column(DateTime, nullable=True)
    executed_at = Column(DateTime, nullable=True)


class FinanceDayClose(Base):
    __tablename__ = "finance_day_closes"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    close_date = Column(Date, nullable=False, index=True)
    total_collected = Column(Float, default=0)
    total_pending_verification = Column(Float, default=0)
    total_pending_clearance = Column(Float, default=0)
    total_adjustments = Column(Float, default=0)
    total_refunds = Column(Float, default=0)
    total_vendor_payments = Column(Float, default=0)
    opening_balance = Column(Float, default=0)
    closing_balance = Column(Float, default=0)
    status = Column(String, default="closed")  # closed / draft
    notes = Column(Text, default="")
    created_by = Column(String, default="")
    closed_at = Column(DateTime, default=datetime.utcnow)
    created_at = Column(DateTime, default=datetime.utcnow)


class VendorPayment(Base):
    __tablename__ = "vendor_payments"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    vendor_name = Column(String, default="")
    invoice_ref = Column(String, default="")
    amount = Column(Float, default=0)
    status = Column(String, default="pending_approval")  # pending_approval / approved / paid / rejected
    approval_reference = Column(String, default="")
    notes = Column(Text, default="")
    created_by = Column(String, default="")
    approved_by = Column(String, default="")
    paid_by = Column(String, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    approved_at = Column(DateTime, nullable=True)
    paid_at = Column(DateTime, nullable=True)


class FeeComponent(Base):
    __tablename__ = "fee_components"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    code = Column(String, index=True)
    name = Column(String)
    component_type = Column(String, default="charge")  # charge / waiver / adjustment
    active = Column(Boolean, default=True)


class FeeStructure(Base):
    __tablename__ = "fee_structures"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    academic_year = Column(String, index=True)
    campus = Column(String, default="")
    program_id = Column(String, ForeignKey("programs.id"), nullable=True, index=True)
    quota_id = Column(String, ForeignKey("admission_quotas.id"), nullable=True, index=True)
    cycle_program_id = Column(String, ForeignKey("admission_cycle_programs.id"), nullable=True, index=True)
    name = Column(String, default="Admission fees")
    status = Column(String, default="active")
    code = Column(String, default="", index=True)
    academic_year_id = Column(String, nullable=True, index=True)
    semester_id = Column(String, nullable=True, index=True)
    campus_id = Column(String, nullable=True, index=True)
    batch_id = Column(String, nullable=True, index=True)
    student_type_id = Column(String, nullable=True, index=True)
    version = Column(Integer, default=1)
    workflow_id = Column(String, nullable=True, index=True)
    effective_from = Column(Date, nullable=True)
    effective_to = Column(Date, nullable=True)
    description = Column(Text, default="")
    notes = Column(Text, default="")
    created_by = Column(String, default="")
    updated_by = Column(String, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class AcademicYear(Base):
    __tablename__ = "academic_years"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    name = Column(String, nullable=False, unique=True)
    start_date = Column(Date, nullable=True)
    end_date = Column(Date, nullable=True)
    is_active = Column(Boolean, default=True)


class Campus(Base):
    __tablename__ = "campuses"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    name = Column(String, nullable=False, unique=True)
    code = Column(String, nullable=False, unique=True)
    is_active = Column(Boolean, default=True)


class Batch(Base):
    __tablename__ = "batches"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    name = Column(String, nullable=False, unique=True)
    is_active = Column(Boolean, default=True)


class StudentType(Base):
    __tablename__ = "student_types"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    name = Column(String, nullable=False, unique=True)
    is_active = Column(Boolean, default=True)


class Semester(Base):
    __tablename__ = "semesters"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    academic_year_id = Column(String, ForeignKey("academic_years.id"), nullable=False)
    name = Column(String, nullable=False)
    sequence = Column(Integer, nullable=False)
    start_date = Column(Date, nullable=True)
    end_date = Column(Date, nullable=True)
    is_active = Column(Boolean, default=True)
    __table_args__ = (UniqueConstraint("academic_year_id", "sequence", name="uq_semester_year_sequence"),)


class AcademicRollover(Base):
    __tablename__ = "academic_rollovers"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    source_academic_year = Column(String, nullable=False)
    source_semester = Column(Integer, nullable=False)
    target_academic_year = Column(String, nullable=False)
    target_semester = Column(Integer, nullable=False)
    dept_id = Column(String, ForeignKey("departments.id"), nullable=True, index=True)
    status = Column(String, default="draft")
    version_no = Column(Integer, default=1, nullable=False)
    created_by = Column(String, default="")
    hod_reviewed_by = Column(String, default="")
    dean_reviewed_by = Column(String, default="")
    finance_reviewed_by = Column(String, default="")
    approved_by = Column(String, default="")
    executed_by = Column(String, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    approved_at = Column(DateTime, nullable=True)
    executed_at = Column(DateTime, nullable=True)
    remarks = Column(Text, default="")
    workflow_reason = Column(Text, default="")


class AcademicRolloverDecision(Base):
    __tablename__ = "academic_rollover_decisions"
    id = Column(String, primary_key=True)
    rollover_id = Column(String, ForeignKey("academic_rollovers.id"), index=True)
    student_id = Column(String, ForeignKey("students.id"), index=True)
    decision = Column(String, default="pending")
    note = Column(Text, default="")
    academic_status = Column(String, default="PENDING")
    finance_status = Column(String, default="CLEAR")
    outstanding_amount = Column(Float, default=0)
    carry_forward_amount = Column(Float, default=0)
    processed_at = Column(DateTime, nullable=True)
    __table_args__ = (UniqueConstraint("rollover_id", "student_id", name="uq_rollover_student"),)


class StudentAcademicHistory(Base):
    __tablename__ = "student_academic_history"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    student_id = Column(String, ForeignKey("students.id"), nullable=False, index=True)
    rollover_id = Column(String, ForeignKey("academic_rollovers.id"), nullable=False, index=True)
    source_academic_year = Column(String, nullable=False)
    source_semester = Column(Integer, nullable=False)
    target_academic_year = Column(String, nullable=False)
    target_semester = Column(Integer, nullable=False)
    decision = Column(String, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    __table_args__ = (UniqueConstraint("rollover_id", "student_id", name="uq_student_academic_history_rollover"),)


class AcademicProgressionPolicy(Base):
    __tablename__ = "academic_progression_policies"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, unique=True, index=True)
    max_backlogs = Column(Integer, default=0)
    minimum_attendance_pct = Column(Float, default=75)
    fee_policy = Column(String, default="carry_forward")
    discipline_policy = Column(String, default="high_severity_block")
    updated_by = Column(String, default="")
    updated_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


class FeeStructureComponent(Base):
    __tablename__ = "fee_structure_components"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    structure_id = Column(String, ForeignKey("fee_structures.id"), index=True)
    component_id = Column(String, ForeignKey("fee_components.id"), index=True)
    amount = Column(Float, default=0)
    required = Column(Boolean, default=True)
    sort_order = Column(Integer, default=0)


class ApplicantFeeAssignment(Base):
    __tablename__ = "applicant_fee_assignments"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    application_id = Column(String, ForeignKey("applications.id"), index=True)
    invoice_id = Column(String, ForeignKey("fee_invoices.id"), nullable=True, index=True)
    component_id = Column(String, ForeignKey("fee_components.id"), nullable=True)
    component_name = Column(String, default="")
    amount = Column(Float, default=0)
    waived_amount = Column(Float, default=0)
    status = Column(String, default="resolved")
    resolution_id = Column(String, ForeignKey("admission_fee_resolutions.id"), nullable=True)


class AdmissionChallan(Base):
    __tablename__ = "admission_challans"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    application_id = Column(String, ForeignKey("applications.id"), index=True)
    invoice_id = Column(String, ForeignKey("fee_invoices.id"), index=True)
    challan_no = Column(String, unique=True, index=True)
    amount = Column(Float, default=0)
    due_at = Column(DateTime, nullable=True)
    status = Column(String, default="GENERATED")
    generated_at = Column(DateTime, default=datetime.utcnow)
    payment_reference = Column(String, default="")
    verified_by_user_id = Column(String, ForeignKey("users.id"), nullable=True)
    verified_at = Column(DateTime, nullable=True)


class Payment(Base):
    __tablename__ = "payments"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    invoice_id = Column(String, ForeignKey("fee_invoices.id"))
    student_id = Column(String, default="")
    amount = Column(Float, default=0)
    method = Column(String, default="online")
    at = Column(DateTime, default=datetime.utcnow)
    reference = Column(String, default="")
    status = Column(String, default="recorded")
    recorded_by_user_id = Column(String, ForeignKey("users.id"), nullable=True)
    verified_by_user_id = Column(String, ForeignKey("users.id"), nullable=True)
    verified_at = Column(DateTime, nullable=True)
    verification_note = Column(Text, default="")
    challan_id = Column(String, ForeignKey("fee_challans.id"), nullable=True, index=True)
    cleared_at = Column(DateTime, nullable=True)
    cleared_by = Column(String, default="")
    remarks = Column(String, default="")


class FeeHead(Base):
    __tablename__ = "fee_heads"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    code = Column(String, nullable=False, unique=True)
    name = Column(String, nullable=False)
    description = Column(Text, default="")
    category = Column(String, default="OTHER")
    is_mandatory = Column(Boolean, default=True)
    is_active = Column(Boolean, default=True)
    display_order = Column(Integer, default=0)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)
    created_by = Column(String, default="")
    updated_by = Column(String, default="")


class FeeStructureLine(Base):
    __tablename__ = "fee_structure_lines"
    id = Column(String, primary_key=True)
    fee_structure_id = Column(String, ForeignKey("fee_structures.id", ondelete="CASCADE"), nullable=False, index=True)
    fee_head_id = Column(String, ForeignKey("fee_heads.id"), nullable=False, index=True)
    amount = Column(Float, default=0)
    installment_no = Column(Integer, default=1)
    installment_name = Column(String, default="")
    due_date = Column(Date, nullable=True)
    is_mandatory = Column(Boolean, default=True)
    description = Column(Text, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    __table_args__ = (UniqueConstraint("fee_structure_id", "fee_head_id", "installment_no", name="uq_fee_structure_line_installment"),)


class FeeChallan(Base):
    __tablename__ = "fee_challans"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    challan_number = Column(String, unique=True, index=True, nullable=False)
    student_id = Column(String, ForeignKey("students.id"), nullable=False, index=True)
    invoice_id = Column(String, ForeignKey("fee_invoices.id"), nullable=False, index=True)
    amount = Column(Float, nullable=False, default=0)
    issue_date = Column(Date, default=date.today)
    due_date = Column(Date, nullable=True)
    status = Column(String, default="GENERATED")
    created_by = Column(String, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)
    payment_reference = Column(String, default="")


class PaymentProof(Base):
    __tablename__ = "payment_proofs"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    payment_id = Column(String, ForeignKey("payments.id"), unique=True, nullable=False, index=True)
    reference_number = Column(String, default="")
    transaction_date = Column(Date, nullable=True)
    bank_name = Column(String, default="")
    remarks = Column(String, default="")
    file_name = Column(String, default="")
    file_type = Column(String, default="")
    file_data = Column(Text, default="")
    submitted_at = Column(DateTime, default=datetime.utcnow)


class PaymentAllocation(Base):
    __tablename__ = "payment_allocations"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    payment_id = Column(String, ForeignKey("payments.id"), unique=True, nullable=False, index=True)
    invoice_id = Column(String, ForeignKey("fee_invoices.id"), nullable=False, index=True)
    student_id = Column(String, ForeignKey("students.id"), nullable=False, index=True)
    amount = Column(Float, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class PaymentReceipt(Base):
    __tablename__ = "payment_receipts"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    receipt_number = Column(String, unique=True, nullable=False, index=True)
    payment_id = Column(String, ForeignKey("payments.id"), unique=True, nullable=False, index=True)
    invoice_id = Column(String, ForeignKey("fee_invoices.id"), nullable=False, index=True)
    student_id = Column(String, ForeignKey("students.id"), nullable=False, index=True)
    challan_id = Column(String, ForeignKey("fee_challans.id"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class RazorpayOrder(Base):
    __tablename__ = "razorpay_orders"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    invoice_id = Column(String, ForeignKey("fee_invoices.id"), nullable=False, index=True)
    student_id = Column(String, ForeignKey("students.id"), nullable=False, index=True)
    razorpay_order_id = Column(String, unique=True, nullable=False, index=True)
    amount = Column(Float, nullable=False)
    status = Column(String, default="created")
    razorpay_payment_id = Column(String, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    paid_at = Column(DateTime, nullable=True)


class BudgetLine(Base):
    __tablename__ = "budget_lines"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    campus = Column(String, default="Main Campus")
    campus_scope_id = Column(String, ForeignKey("org_scopes.id"), nullable=True, index=True)
    category = Column(String)          # Salaries / Infrastructure / Labs ...
    allocated = Column(Float, default=0)
    spent = Column(Float, default=0)
    reserved = Column(Float, default=0)
    committed = Column(Float, default=0)
    fiscal_year = Column(String, default="2025-26")


class FinancialEntry(Base):
    __tablename__ = "financial_entries"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    entry_type = Column(String, default="income")   # income / expense
    category = Column(String)
    amount = Column(Float, default=0)
    campus = Column(String, default="Group")
    source = Column(String, default="")
    recorded_on = Column(Date, default=date.today)
    note = Column(String, default="")


class InstitutionSnapshot(Base):
    __tablename__ = "institution_snapshots"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    snapshot_month = Column(Date, index=True)
    total_staff = Column(Integer, default=0)
    non_teaching_staff = Column(Integer, default=0)
    active_users = Column(Integer, default=0)
    outstanding_fees = Column(Float, default=0)
    system_uptime = Column(Float, default=99.0)


class OutstandingFeeSnapshot(Base):
    __tablename__ = "outstanding_fee_snapshots"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    snapshot_month = Column(Date, index=True)
    outstanding_amount = Column(Float, default=0)
    students_with_dues = Column(Integer, default=0)
    overdue_over_60 = Column(Float, default=0)
    notices_sent = Column(Integer, default=0)


# --------------------------------------------------------------------------- #
#  Governance dashboards
# --------------------------------------------------------------------------- #
class GovernanceDashboardSnapshot(Base):
    __tablename__ = "governance_dashboard_snapshots"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    semester_key = Column(String, index=True)
    semester_label = Column(String)
    is_default = Column(Boolean, default=False)
    student_count = Column(Integer, default=0)
    faculty_count = Column(Integer, default=0)
    student_faculty_ratio = Column(Float, default=0)
    fee_collection_pct = Column(Float, default=0)
    research_grants = Column(Float, default=0)
    placement_offers = Column(Integer, default=0)
    average_cgpa = Column(Float, default=0)
    total_budget = Column(Float, default=0)
    utilized_budget = Column(Float, default=0)
    compliance_score = Column(Float, default=0)
    compliance_label = Column(String, default="Healthy")
    as_of_date = Column(Date, default=date.today)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


class GovernanceComplianceMetric(Base):
    __tablename__ = "governance_compliance_metrics"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    snapshot_id = Column(String, ForeignKey("governance_dashboard_snapshots.id"), index=True)
    metric_key = Column(String, default="")
    category = Column(String, default="All")
    label = Column(String)
    score = Column(Float, default=0)
    status = Column(String, default="healthy")
    sort_order = Column(Integer, default=0)


class GovernancePerformanceMetric(Base):
    __tablename__ = "governance_performance_metrics"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    snapshot_id = Column(String, ForeignKey("governance_dashboard_snapshots.id"), index=True)
    area = Column(String)
    metric = Column(String)
    current_value = Column(String, default="")
    target_value = Column(String, default="")
    status = Column(String, default="On Track")
    trend_pct = Column(Float, default=0)
    trend_direction = Column(String, default="up")
    icon = Column(String, default="")
    sort_order = Column(Integer, default=0)


# --------------------------------------------------------------------------- #
#  Calendar hub
# --------------------------------------------------------------------------- #
class CalendarEvent(Base):
    __tablename__ = "calendar_events"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    title = Column(String)
    category = Column(String, default="Institution")
    audience = Column(String, default="all")   # all/students/parents/staff/leadership/operations
    start_at = Column(DateTime, nullable=False)
    end_at = Column(DateTime, nullable=True)
    all_day = Column(Boolean, default=True)
    location = Column(String, default="")
    description = Column(Text, default="")
    owner_office_n = Column(Integer, nullable=True)
    source_type = Column(String, default="manual")   # manual/academic/placement/finance/library/hr
    source_ref = Column(String, default="")
    color = Column(String, default="")
    status = Column(String, default="published")
    created_by = Column(String, default="")
    updated_by = Column(String, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


class AcademicCalendarEntry(Base):
    __tablename__ = "academic_calendar_entries"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    term = Column(String, index=True)
    academic_year = Column(String, default="", index=True)
    program_id = Column(String, ForeignKey("programs.id"), nullable=True, index=True)
    department_id = Column(String, ForeignKey("departments.id"), nullable=True, index=True)
    student_year = Column(Integer, nullable=True, index=True)
    title = Column(String)
    category = Column(String, default="Teaching")
    campus = Column(String, default="All Campuses")
    start_date = Column(Date, nullable=False)
    end_date = Column(Date, nullable=True)
    start_time = Column(String, default="")
    end_time = Column(String, default="")
    description = Column(Text, default="")
    # Calendar workflow states are title-cased. Migration v0067 normalizes
    # existing rows created before the governed workflow was introduced.
    status = Column(String, default="Published")
    version_no = Column(Integer, default=1, nullable=False)
    requires_vp = Column(Boolean, default=False, nullable=False)
    dean_approved_by = Column(String, default="")
    dean_approved_at = Column(DateTime, nullable=True)
    vp_approved_by = Column(String, default="")
    vp_approved_at = Column(DateTime, nullable=True)
    workflow_reason = Column(Text, default="")
    owner_office_n = Column(Integer, nullable=True)
    created_by = Column(String, default="")
    updated_by = Column(String, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


# --------------------------------------------------------------------------- #
#  Academic governance — reusable, versioned proposals and decisions
# --------------------------------------------------------------------------- #
class AcademicProposal(Base):
    """A governed academic change.  Payload lives in immutable versions."""
    __tablename__ = "academic_proposals"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    proposal_type = Column(String, index=True)  # calendar / curriculum / allocation / ...
    title = Column(String)
    scope_level = Column(String, default="institution")
    scope_ref = Column(String, default="")
    school_id = Column(String, ForeignKey("schools.id"), nullable=True, index=True)
    dept_id = Column(String, ForeignKey("departments.id"), nullable=True, index=True)
    program_id = Column(String, ForeignKey("programs.id"), nullable=True, index=True)
    section_id = Column(String, ForeignKey("sections.id"), nullable=True, index=True)
    state = Column(String, default="DRAFT", index=True)
    version_no = Column(Integer, default=1, nullable=False)
    status_version = Column(Integer, default=0, nullable=False)
    submitted_by = Column(String, default="")
    submitted_office_n = Column(Integer, nullable=True)
    assigned_to_office_n = Column(Integer, nullable=True)
    assigned_reviewer_id = Column(String, nullable=True, index=True)
    due_at = Column(DateTime, nullable=True)
    escalated_to_office_n = Column(Integer, nullable=True)
    implementation_ref = Column(String, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


class AcademicProposalVersion(Base):
    __tablename__ = "academic_proposal_versions"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    proposal_id = Column(String, ForeignKey("academic_proposals.id"), index=True)
    version_no = Column(Integer, nullable=False)
    payload_json = Column(Text, default="{}")
    rationale = Column(Text, default="")
    created_by = Column(String, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    __table_args__ = (UniqueConstraint("proposal_id", "version_no", name="uq_academic_proposal_version"),)


class AcademicProposalEvent(Base):
    __tablename__ = "academic_proposal_events"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    proposal_id = Column(String, ForeignKey("academic_proposals.id"), index=True)
    from_state = Column(String, default="")
    to_state = Column(String)
    actor_id = Column(String)
    actor_office_n = Column(Integer, nullable=True)
    reason = Column(Text, default="")
    created_at = Column(DateTime, default=datetime.utcnow)


class DeanScopeAssignment(Base):
    """A time-bound, persisted boundary for a Dean Academics appointment.

    An assignment can represent a whole school, or be narrowed to a department,
    programme, and section.  Multiple active rows compose a Dean's authority;
    an absent assignment never implies institution-wide access in production.
    """
    __tablename__ = "dean_scope_assignments"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True, nullable=False)
    dean_user_id = Column(String, ForeignKey("users.id"), index=True, nullable=False)
    school_id = Column(String, ForeignKey("schools.id"), nullable=True, index=True)
    dept_id = Column(String, ForeignKey("departments.id"), nullable=True, index=True)
    program_id = Column(String, ForeignKey("programs.id"), nullable=True, index=True)
    section_id = Column(String, ForeignKey("sections.id"), nullable=True, index=True)
    active = Column(Boolean, default=True, nullable=False, index=True)
    effective_from = Column(DateTime, default=datetime.utcnow, nullable=False)
    effective_to = Column(DateTime, nullable=True)
    created_by = Column(String, default="")
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class DepartmentHODAppointment(Base):
    """Auditable appointment of a HOD; only an approved appointment changes scope."""
    __tablename__ = "department_hod_appointments"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True, nullable=False)
    department_id = Column(String, ForeignKey("departments.id"), index=True, nullable=False)
    staff_id = Column(String, ForeignKey("staff_members.id"), index=True, nullable=False)
    requested_by = Column(String, ForeignKey("users.id"), nullable=False)
    status = Column(String, default="SUBMITTED", index=True, nullable=False)
    rationale = Column(Text, default="")
    effective_from = Column(DateTime, default=datetime.utcnow, nullable=False)
    decided_by = Column(String, ForeignKey("users.id"), nullable=True)
    decided_at = Column(DateTime, nullable=True)
    decision_reason = Column(Text, default="")
    status_version = Column(Integer, default=1, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class FacultyAllocation(Base):
    __tablename__ = "faculty_allocations"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    offering_id = Column(String, ForeignKey("course_offerings.id"), nullable=True, index=True)
    section_id = Column(String, ForeignKey("sections.id"), index=True)
    faculty_person_id = Column(String, nullable=False, index=True)
    term = Column(String, index=True)
    workload_units = Column(Float, default=0)
    status = Column(String, default="PROPOSED")
    proposal_id = Column(String, ForeignKey("academic_proposals.id"), nullable=True)
    created_by = Column(String, default="")
    approved_by = Column(String, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


class TimetableException(Base):
    __tablename__ = "timetable_exceptions"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    section_id = Column(String, ForeignKey("sections.id"), nullable=True)
    timetable_entry_id = Column(String, ForeignKey("timetable_entries.id"), nullable=True, index=True)
    timetable_plan_id = Column(String, ForeignKey("timetable_plan_workflows.id"), nullable=True, index=True)
    class_session_id = Column(String, ForeignKey("class_sessions.id"), nullable=True, index=True)
    school_id = Column(String, ForeignKey("schools.id"), nullable=True, index=True)
    dept_id = Column(String, ForeignKey("departments.id"), nullable=True, index=True)
    program_id = Column(String, ForeignKey("programs.id"), nullable=True, index=True)
    kind = Column(String, index=True)
    severity = Column(String, default="warning")
    message = Column(Text)
    status = Column(String, default="OPEN", index=True)
    detected_at = Column(DateTime, default=datetime.utcnow)
    resolved_at = Column(DateTime, nullable=True)
    resolved_by = Column(String, default="")
    requested_by = Column(String, default="")
    change_payload_json = Column(Text, default="{}")
    base_version = Column(Integer, default=0)
    workflow_version_no = Column(Integer, default=1, nullable=False)
    # Legacy requests retain the original full governance route until a new
    # server-classified request is created.
    risk_level = Column(String, default="INSTITUTIONAL", nullable=False, index=True)
    risk_reason = Column(Text, default="")
    approval_route = Column(String, default="HOD → Dean Academics → Vice Principal → Academic Coordinator")
    published_at = Column(DateTime, nullable=True)


class AcademicQualityReview(Base):
    __tablename__ = "academic_quality_reviews"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    title = Column(String)
    scope_level = Column(String, default="institution")
    scope_ref = Column(String, default="")
    school_id = Column(String, ForeignKey("schools.id"), nullable=True, index=True)
    dept_id = Column(String, ForeignKey("departments.id"), nullable=True, index=True)
    program_id = Column(String, ForeignKey("programs.id"), nullable=True, index=True)
    section_id = Column(String, ForeignKey("sections.id"), nullable=True, index=True)
    source_key = Column(String, default="", index=True)
    metric_key = Column(String)
    metric_value = Column(Float, nullable=True)
    threshold = Column(Float, nullable=True)
    deviation = Column(Text, default="")
    root_cause = Column(Text, default="")
    state = Column(String, default="OPEN", index=True)
    effectiveness_measure = Column(Text, default="")
    effectiveness_result = Column(Text, default="")
    closed_at = Column(DateTime, nullable=True)
    owner_id = Column(String, default="")
    due_at = Column(DateTime, nullable=True)
    status_version = Column(Integer, default=0, nullable=False)
    created_by = Column(String, default="")
    verified_by = Column(String, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


class QualityEffectivenessMeasurement(Base):
    __tablename__ = "quality_effectiveness_measurements"
    id = Column(String, primary_key=True); tenant_id = Column(String, index=True); review_id = Column(String, ForeignKey("academic_quality_reviews.id"), index=True); measure = Column(Text); result = Column(Text); value = Column(Float, nullable=True); measured_by = Column(String); measured_at = Column(DateTime, default=datetime.utcnow)


class ComplianceRequirement(Base):
    """Campus-owned compliance item visible to the responsible Principal."""
    __tablename__ = "compliance_requirements"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True, nullable=False)
    campus = Column(String, index=True, default="")
    reference_code = Column(String, index=True, unique=True, nullable=False)
    title = Column(String, nullable=False)
    description = Column(Text, default="")
    category = Column(String, default="")
    responsible_department = Column(String, default="")
    priority = Column(String, default="normal")
    status = Column(String, default="OPEN", index=True)
    due_date = Column(Date, nullable=True)
    evidence_reference = Column(Text, default="")
    created_by = Column(String, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class RiskRecord(Base):
    """Campus Head risk register; every row is bound to one campus scope."""
    __tablename__ = "risk_records"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True, nullable=False)
    campus_scope_id = Column(String, ForeignKey("org_scopes.id"), index=True, nullable=False)
    created_by = Column(String, index=True, nullable=False)
    owner_id = Column(String, index=True, nullable=True)
    category = Column(String, index=True, nullable=False)
    title = Column(String, nullable=False)
    description = Column(Text, default="")
    severity = Column(String, index=True, nullable=False)
    likelihood = Column(String, nullable=False)
    impact = Column(String, nullable=False)
    priority = Column(String, index=True, nullable=False)
    status = Column(String, index=True, default="OPEN")
    source_type = Column(String, default="manual")
    source_ref = Column(String, default="")
    due_at = Column(DateTime, nullable=True)
    resolved_at = Column(DateTime, nullable=True)
    closed_at = Column(DateTime, nullable=True)
    resolution_notes = Column(Text, default="")
    escalated_at = Column(DateTime, nullable=True)
    escalated_by = Column(String, nullable=True)
    escalation_destination = Column(String, default="")
    escalation_reason = Column(Text, default="")
    escalation_workflow_id = Column(String, nullable=True)
    version_no = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class RiskCorrectiveAction(Base):
    """A corrective action is independently tracked beneath one campus risk."""
    __tablename__ = "risk_corrective_actions"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True, nullable=False)
    risk_id = Column(String, ForeignKey("risk_records.id"), index=True, nullable=False)
    owner_id = Column(String, index=True, nullable=True)
    description = Column(Text, nullable=False)
    due_at = Column(DateTime, nullable=True)
    status = Column(String, index=True, default="OPEN")
    completion_note = Column(Text, default="")
    completed_at = Column(DateTime, nullable=True)
    verified_at = Column(DateTime, nullable=True)
    verified_by = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class CampusReport(Base):
    __tablename__ = "campus_reports"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True, nullable=False)
    campus_scope_id = Column(String, ForeignKey("org_scopes.id"), index=True, nullable=False)
    created_by = Column(String, index=True, nullable=False)
    report_type = Column(String, index=True, nullable=False)
    period_start = Column(Date, nullable=False)
    period_end = Column(Date, nullable=False)
    title = Column(String, nullable=False)
    status = Column(String, index=True, default="DRAFT")
    version = Column(Integer, nullable=False, default=1)
    submitted_at = Column(DateTime, nullable=True)
    returned_at = Column(DateTime, nullable=True)
    approved_at = Column(DateTime, nullable=True)
    vc_feedback = Column(Text, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class CampusReportSnapshot(Base):
    __tablename__ = "campus_report_snapshots"
    id = Column(String, primary_key=True)
    report_id = Column(String, ForeignKey("campus_reports.id"), index=True, nullable=False)
    version = Column(Integer, nullable=False)
    snapshot_payload = Column(Text, default="{}")
    source_as_of = Column(DateTime, default=datetime.utcnow)
    created_at = Column(DateTime, default=datetime.utcnow)


class CampusReportDecision(Base):
    """An immutable executive decision against one submitted report version."""
    __tablename__ = "campus_report_decisions"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True, nullable=False)
    report_id = Column(String, ForeignKey("campus_reports.id"), index=True, nullable=False)
    report_version = Column(Integer, nullable=False)
    action = Column(String, nullable=False)
    actor_id = Column(String, index=True, nullable=False)
    actor_name = Column(String, nullable=False)
    actor_office_n = Column(Integer, nullable=False)
    reason = Column(Text, default="")
    created_at = Column(DateTime, default=datetime.utcnow)


class EscalationRecord(Base):
    __tablename__ = "escalation_records"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True, nullable=False)
    campus = Column(String, index=True, default="")
    source_type = Column(String, index=True, default="")
    source_ref = Column(String, index=True, default="")
    title = Column(String, nullable=False)
    reason = Column(Text, default="")
    priority = Column(String, default="normal", index=True)
    destination_office_n = Column(Integer, nullable=False)
    status = Column(String, default="DRAFT", index=True)
    created_by = Column(String, index=True, nullable=False)
    received_by = Column(String, default="")
    resolved_by = Column(String, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class EscalationEvent(Base):
    __tablename__ = "escalation_events"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True, nullable=False)
    escalation_id = Column(String, ForeignKey("escalation_records.id"), index=True, nullable=False)
    actor_id = Column(String, nullable=False)
    event_type = Column(String, nullable=False)
    reason = Column(Text, default="")
    previous_status = Column(String, default="")
    new_status = Column(String, default="")
    created_at = Column(DateTime, default=datetime.utcnow)


class CorrectiveAction(Base):
    __tablename__ = "corrective_actions"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    review_id = Column(String, ForeignKey("academic_quality_reviews.id"), index=True)
    school_id = Column(String, ForeignKey("schools.id"), nullable=True, index=True)
    dept_id = Column(String, ForeignKey("departments.id"), nullable=True, index=True)
    program_id = Column(String, ForeignKey("programs.id"), nullable=True, index=True)
    section_id = Column(String, ForeignKey("sections.id"), nullable=True, index=True)
    title = Column(String)
    owner_id = Column(String)
    deadline = Column(DateTime, nullable=True)
    evidence = Column(Text, default="")
    priority = Column(String, default="medium")
    progress = Column(Float, default=0)
    evidence_versions = Column(Text, default="[]")
    owner_acknowledged = Column(Boolean, default=False)
    escalation_target = Column(String, default="")
    verification_result = Column(Text, default="")
    state = Column(String, default="OPEN", index=True)
    status_version = Column(Integer, default=0, nullable=False)
    created_by = Column(String, default="")
    verified_by = Column(String, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


class AcademicCommittee(Base):
    __tablename__ = "academic_committees"
    id = Column(String, primary_key=True); tenant_id = Column(String, index=True); school_id = Column(String, ForeignKey("schools.id"), nullable=True, index=True); dept_id = Column(String, ForeignKey("departments.id"), nullable=True, index=True); name = Column(String); committee_type = Column(String); chair_id = Column(String, default=""); status = Column(String, default="active"); permissions_json = Column(Text, default='["view","record","assign","verify"]')

class CommitteeMember(Base):
    __tablename__ = "committee_members"
    id = Column(String, primary_key=True); tenant_id = Column(String, index=True); committee_id = Column(String, ForeignKey("academic_committees.id")); user_id = Column(String); role = Column(String, default="member"); active = Column(Boolean, default=True)


class CommitteeMeeting(Base):
    __tablename__ = "committee_meetings"
    id = Column(String, primary_key=True); tenant_id = Column(String, index=True); school_id = Column(String, ForeignKey("schools.id"), nullable=True, index=True); dept_id = Column(String, ForeignKey("departments.id"), nullable=True, index=True); committee_id = Column(String, ForeignKey("academic_committees.id")); meeting_at = Column(DateTime); agenda = Column(Text, default=""); minutes = Column(Text, default=""); status = Column(String, default="SCHEDULED"); agenda_status = Column(String, default="DRAFT"); minutes_status = Column(String, default="DRAFT"); created_by = Column(String, default="")


class CommitteeResolution(Base):
    __tablename__ = "committee_resolutions"
    id = Column(String, primary_key=True); tenant_id = Column(String, index=True); school_id = Column(String, ForeignKey("schools.id"), nullable=True, index=True); dept_id = Column(String, ForeignKey("departments.id"), nullable=True, index=True); meeting_id = Column(String, ForeignKey("committee_meetings.id")); title = Column(String); decision = Column(Text); linked_proposal_id = Column(String, nullable=True); linked_quality_action_id = Column(String, nullable=True); linked_planning_item_id = Column(String, nullable=True); status = Column(String, default="DRAFT"); approved_by = Column(String, default=""); approved_at = Column(DateTime, nullable=True); created_at = Column(DateTime, default=datetime.utcnow)

class CommitteeActionItem(Base):
    __tablename__ = "committee_action_items"
    id = Column(String, primary_key=True); tenant_id = Column(String, index=True); school_id = Column(String, ForeignKey("schools.id"), nullable=True, index=True); dept_id = Column(String, ForeignKey("departments.id"), nullable=True, index=True); resolution_id = Column(String, ForeignKey("committee_resolutions.id")); title = Column(String); owner_id = Column(String); deadline = Column(DateTime, nullable=True); status = Column(String, default="OPEN"); evidence = Column(Text, default=""); verification_result = Column(Text, default=""); verified_by = Column(String, default=""); verified_at = Column(DateTime, nullable=True)


class ProgramOutcome(Base):
    __tablename__ = "program_outcomes"
    id = Column(String, primary_key=True); tenant_id = Column(String, index=True); school_id = Column(String, ForeignKey("schools.id"), nullable=True, index=True); dept_id = Column(String, ForeignKey("departments.id"), nullable=True, index=True); program_id = Column(String, ForeignKey("programs.id")); code = Column(String); description = Column(Text); active = Column(Boolean, default=True)


class CourseOutcome(Base):
    __tablename__ = "course_outcomes"
    id = Column(String, primary_key=True); tenant_id = Column(String, index=True); school_id = Column(String, ForeignKey("schools.id"), nullable=True, index=True); dept_id = Column(String, ForeignKey("departments.id"), nullable=True, index=True); program_id = Column(String, ForeignKey("programs.id"), nullable=True, index=True); course_id = Column(String, ForeignKey("courses.id")); code = Column(String); description = Column(Text); active = Column(Boolean, default=True)


class OutcomeMapping(Base):
    __tablename__ = "outcome_mappings"
    id = Column(String, primary_key=True); tenant_id = Column(String, index=True); school_id = Column(String, ForeignKey("schools.id"), nullable=True, index=True); dept_id = Column(String, ForeignKey("departments.id"), nullable=True, index=True); program_id = Column(String, ForeignKey("programs.id"), nullable=True, index=True); course_id = Column(String, ForeignKey("courses.id"), nullable=True, index=True); course_outcome_id = Column(String, ForeignKey("course_outcomes.id")); program_outcome_id = Column(String, ForeignKey("program_outcomes.id")); weight = Column(Float, default=1.0)


class AssessmentOutcomeMapping(Base):
    __tablename__ = "assessment_outcome_mappings"
    id = Column(String, primary_key=True); tenant_id = Column(String, index=True); assessment_id = Column(String, ForeignKey("assessments.id"), index=True); course_outcome_id = Column(String, ForeignKey("course_outcomes.id"), index=True); weight = Column(Float, default=1.0); target = Column(Float, default=60)


class OutcomeAttainmentTarget(Base):
    __tablename__ = "outcome_attainment_targets"
    id = Column(String, primary_key=True); tenant_id = Column(String, index=True); outcome_type = Column(String); outcome_id = Column(String, index=True); aggregation_level = Column(String, default="course"); target = Column(Float, default=60); threshold = Column(Float, default=50); term = Column(String, default="")


class NextSemesterPlan(Base):
    __tablename__ = "next_semester_plans"
    id = Column(String, primary_key=True); tenant_id = Column(String, index=True); school_id = Column(String, ForeignKey("schools.id"), nullable=True, index=True); dept_id = Column(String, ForeignKey("departments.id"), nullable=True, index=True); program_id = Column(String, ForeignKey("programs.id"), nullable=True, index=True); section_id = Column(String, ForeignKey("sections.id"), nullable=True, index=True); source_term = Column(String); target_term = Column(String); summary = Column(Text, default=""); risks_json = Column(Text, default="[]"); actions_json = Column(Text, default="[]"); dependencies_json = Column(Text, default="[]"); evidence_links_json = Column(Text, default="[]"); state = Column(String, default="DRAFT"); created_by = Column(String, default=""); approved_by = Column(String, default=""); created_at = Column(DateTime, default=datetime.utcnow); updated_at = Column(DateTime, default=datetime.utcnow)


class TimetableEntry(Base):
    __tablename__ = "timetable_entries"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    section_id = Column(String, ForeignKey("sections.id"), index=True)
    day_of_week = Column(Integer, default=0)     # Monday = 0
    start_time = Column(String, default="09:00")
    end_time = Column(String, default="10:00")
    room = Column(String, default="")
    building = Column(String, default="")
    effective_from = Column(Date, nullable=True)
    effective_to = Column(Date, nullable=True)
    status = Column(String, default="active")    # active / cancelled / inactive
    version_no = Column(Integer, default=1)
    created_by = Column(String, default="")
    updated_by = Column(String, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)



class CurriculumVersion(Base):
    __tablename__ = "curriculum_versions"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    program_id = Column(String, ForeignKey("programs.id"), nullable=True, index=True)
    regulation = Column(String, index=True)
    effective_term = Column(String, index=True)
    version = Column(Integer, default=1)
    status = Column(String, default="draft", index=True)
    snapshot_json = Column(Text, default="[]")
    source_proposal_id = Column(String, nullable=True, index=True)
    created_by = Column(String)
    created_at = Column(DateTime, default=datetime.utcnow)
    effective_at = Column(DateTime, nullable=True)


class CurriculumSnapshot(Base):
    __tablename__ = "curriculum_snapshots"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    curriculum_version_id = Column(String, ForeignKey("curriculum_versions.id"), index=True)
    course_set_json = Column(Text, default="[]")
    checksum = Column(String, index=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class ProgramAssessment(Base):
    __tablename__ = "program_assessments"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    proposal_id = Column(String, ForeignKey("academic_proposals.id"), index=True)
    capacity = Column(Integer, default=0)
    intake = Column(Integer, default=0)
    faculty_workload = Column(Float, default=0)
    faculty_ready = Column(Boolean, default=False)
    infrastructure_ready = Column(Boolean, default=False)
    infrastructure_requirements_json = Column(Text, default="[]")
    principal_escalation_required = Column(Boolean, default=False)
    assessed_by = Column(String)
    created_at = Column(DateTime, default=datetime.utcnow)


class CalendarVersion(Base):
    __tablename__ = "calendar_versions"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    term = Column(String, index=True)
    version = Column(Integer, default=1)
    status = Column(String, default="draft", index=True)
    snapshot_json = Column(Text, default="[]")
    source_proposal_id = Column(String, nullable=True, index=True)
    effective_at = Column(DateTime, nullable=True)
    created_by = Column(String)
    created_at = Column(DateTime, default=datetime.utcnow)


class CalendarImpactTask(Base):
    __tablename__ = "calendar_impact_tasks"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    calendar_version_id = Column(String, ForeignKey("calendar_versions.id"), index=True)
    downstream = Column(String, index=True)
    status = Column(String, default="pending")
    acknowledged_by = Column(String, default="")
    acknowledged_at = Column(DateTime, nullable=True)
    reason = Column(Text, default="")


class FacultyAvailability(Base):
    __tablename__ = "faculty_availability"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    faculty_id = Column(String, ForeignKey("staff_members.id"), index=True)
    term = Column(String, index=True)
    available_units = Column(Float, default=0)
    unavailable_slots_json = Column(Text, default="[]")
    status = Column(String, default="available")
    updated_by = Column(String)
    updated_at = Column(DateTime, default=datetime.utcnow)


class FacultyWorkloadRule(Base):
    __tablename__ = "faculty_workload_rules"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    term = Column(String, index=True)
    min_units = Column(Float, default=0)
    max_units = Column(Float, default=1)
    overload_threshold = Column(Float, default=1)
    underload_threshold = Column(Float, default=0)
    active = Column(Boolean, default=True)


class FacultyConflictException(Base):
    __tablename__ = "faculty_conflict_exceptions"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    faculty_id = Column(String, index=True)
    assignment_ids_json = Column(Text, default="[]")
    reason = Column(Text, default="")
    evidence_document_ids = Column(Text, default="[]")
    state = Column(String, default="OPEN")
    approved_by = Column(String, default="")
    created_at = Column(DateTime, default=datetime.utcnow)


class TeachingPlan(Base):
    __tablename__ = "teaching_plans"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    section_id = Column(String, ForeignKey("sections.id"), index=True)
    term = Column(String, index=True)
    objectives = Column(Text, default="")
    status = Column(String, default="draft")
    version = Column(Integer, default=1)
    created_by = Column(String)
    updated_at = Column(DateTime, default=datetime.utcnow)


class SyllabusProgress(Base):
    __tablename__ = "syllabus_progress"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    teaching_plan_id = Column(String, ForeignKey("teaching_plans.id"), index=True)
    topic = Column(String)
    planned_date = Column(Date, nullable=True)
    completed_date = Column(Date, nullable=True)
    status = Column(String, default="planned")
    evidence_document_ids = Column(Text, default="[]")


class AcademicMilestone(Base):
    __tablename__ = "academic_milestones"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    term = Column(String, index=True)
    title = Column(String)
    due_at = Column(DateTime)
    status = Column(String, default="planned")
    owner_id = Column(String, default="")
    completed_at = Column(DateTime, nullable=True)


class CourseCompletion(Base):
    __tablename__ = "course_completions"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    section_id = Column(String, ForeignKey("sections.id"), index=True)
    term = Column(String, index=True)
    completion_pct = Column(Float, default=0)
    verified_by = Column(String, default="")
    status = Column(String, default="in_progress")
    updated_at = Column(DateTime, default=datetime.utcnow)


class DeliveryException(Base):
    __tablename__ = "delivery_exceptions"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    section_id = Column(String, ForeignKey("sections.id"), nullable=True, index=True)
    kind = Column(String)
    description = Column(Text, default="")
    state = Column(String, default="OPEN")
    owner_id = Column(String, default="")
    evidence_document_ids = Column(Text, default="[]")
    status_version = Column(Integer, default=0)

class ClassSession(Base):
    __tablename__ = "class_sessions"
    __table_args__ = (
        UniqueConstraint("timetable_entry_id", "session_date", name="uq_class_session_timetable_date"),
        Index("ix_class_sessions_faculty_date", "faculty_id", "session_date"),
        Index("ix_class_sessions_section_date", "section_id", "session_date"),
    )
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    allocation_id = Column(String, ForeignKey("teaching_allocations.id"), nullable=True, index=True)
    timetable_entry_id = Column(String, ForeignKey("timetable_entries.id"), nullable=True, index=True)
    section_id = Column(String, ForeignKey("sections.id"), index=True)
    faculty_id = Column(String, ForeignKey("staff_members.id"), index=True)
    session_date = Column(Date, index=True)
    scheduled_start = Column(DateTime, nullable=True)
    scheduled_end = Column(DateTime, nullable=True)
    actual_start = Column(DateTime, nullable=True)
    actual_end = Column(DateTime, nullable=True)
    room = Column(String, default="")
    topic = Column(String, default="")
    delivery_type = Column(String, default="")
    status = Column(String, default="scheduled", index=True)
    checked_in_at = Column(DateTime, nullable=True)
    checked_in_by = Column(String, default="")
    finalized_at = Column(DateTime, nullable=True)
    finalized_by = Column(String, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


class Assignment(Base):
    __tablename__ = "assignments"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    section_id = Column(String, ForeignKey("sections.id"), index=True)
    title = Column(String)
    description = Column(Text, default="")
    assigned_at = Column(DateTime, default=datetime.utcnow)
    due_at = Column(DateTime, nullable=True)
    status = Column(String, default="published")  # draft / published / closed
    reference_url = Column(String, default="")
    created_by = Column(String, default="")
    updated_by = Column(String, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)
    max_marks = Column(Float, default=100)
    allow_late = Column(Boolean, default=True)
    faculty_id = Column(String, ForeignKey("staff_members.id"), nullable=True)
    teaching_allocation_id = Column(String, ForeignKey("teaching_allocations.id"), nullable=True)
    published_at = Column(DateTime, nullable=True)
    published_by = Column(String, default="")
    closed_at = Column(DateTime, nullable=True)
    closed_by = Column(String, default="")


class AssignmentSubmission(Base):
    __tablename__ = "assignment_submissions"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    assignment_id = Column(String, ForeignKey("assignments.id"), index=True)
    student_id = Column(String, ForeignKey("students.id"), index=True)
    submitted_at = Column(DateTime, default=datetime.utcnow)
    attempt_no = Column(Integer, default=1)
    status = Column(String, default="submitted")
    is_late = Column(Boolean, default=False)
    submission_text = Column(Text, default="")
    file_name = Column(String, default="")
    file_url = Column(String, default="")
    returned_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


class AssignmentEvaluation(Base):
    __tablename__ = "assignment_evaluations"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    submission_id = Column(String, ForeignKey("assignment_submissions.id"), unique=True, index=True)
    evaluator_id = Column(String, ForeignKey("staff_members.id"), nullable=True)
    marks_awarded = Column(Float, nullable=True)
    feedback = Column(Text, default="")
    internal_comment = Column(Text, default="")
    status = Column(String, default="evaluated")
    evaluated_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


class Announcement(Base):
    __tablename__ = "announcements"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    title = Column(String)
    body = Column(Text, default="")
    audience = Column(String, default="all_students")
    campus = Column(String, default="")
    department_id = Column(String, ForeignKey("departments.id"), nullable=True)
    program_id = Column(String, ForeignKey("programs.id"), nullable=True)
    section_id = Column(String, ForeignKey("sections.id"), nullable=True)
    student_id = Column(String, ForeignKey("students.id"), nullable=True)
    published_at = Column(DateTime, nullable=True)
    expires_at = Column(DateTime, nullable=True)
    status = Column(String, default="published")
    created_by = Column(String, default="")
    owner_office_n = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


# --------------------------------------------------------------------------- #
#  Library
# --------------------------------------------------------------------------- #
class Book(Base):
    __tablename__ = "books"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    isbn = Column(String, default="")
    title = Column(String)
    author = Column(String, default="")
    category = Column(String, default="")
    copies_total = Column(Integer, default=1)
    copies_available = Column(Integer, default=1)


class BookLoan(Base):
    __tablename__ = "book_loans"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    book_id = Column(String, ForeignKey("books.id"))
    borrower = Column(String)          # roll_no or emp_id
    student_id = Column(String, ForeignKey("students.id"), nullable=True)
    borrower_name = Column(String, default="")
    issued_on = Column(Date, default=date.today)
    due_on = Column(Date, nullable=True)
    returned = Column(Boolean, default=False)
    fine = Column(Float, default=0)


# --------------------------------------------------------------------------- #
#  HR
# --------------------------------------------------------------------------- #
class LeaveRequest(Base):
    __tablename__ = "leave_requests"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    staff_id = Column(String, ForeignKey("staff_members.id"))
    staff_name = Column(String, default="")
    kind = Column(String, default="Casual")   # Casual/Medical/Earned
    from_date = Column(Date, default=date.today)
    to_date = Column(Date, default=date.today)
    days = Column(Integer, default=1)
    reason = Column(String, default="")
    status = Column(String, default="pending")  # pending/approved/rejected
    decided_by = Column(String, default="")
    workflow_instance_id = Column(String, ForeignKey("workflow_instances.id"), nullable=True, unique=True, index=True)
    requested_by = Column(String, default="", index=True)
    half_day = Column(Boolean, default=False)
    submitted_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow)
    returned_comment = Column(Text, default="")


class JobPosting(Base):
    __tablename__ = "job_postings"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    title = Column(String)
    dept = Column(String, default="")
    kind = Column(String, default="Faculty")   # Faculty/Staff
    openings = Column(Integer, default=1)
    status = Column(String, default="open")


# --------------------------------------------------------------------------- #
#  Hostel · Transport · Facilities
# --------------------------------------------------------------------------- #
class HostelRoom(Base):
    __tablename__ = "hostel_rooms"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    block = Column(String)             # A-Block
    room_no = Column(String)
    capacity = Column(Integer, default=2)
    occupied = Column(Integer, default=0)


class HostelAllocation(Base):
    __tablename__ = "hostel_allocations"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    room_id = Column(String, ForeignKey("hostel_rooms.id"))
    student_id = Column(String, default="")
    student_name = Column(String, default="")
    status = Column(String, default="requested")   # requested/allocated/vacated


class TransportRoute(Base):
    __tablename__ = "transport_routes"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    name = Column(String)
    route_code = Column(String, default="", index=True)
    stops = Column(String, default="")
    vehicle_no = Column(String, default="")
    seats = Column(Integer, default=40)
    seats_taken = Column(Integer, default=0)
    status = Column(String, default="active", index=True)


class TransportStop(Base):
    __tablename__ = "transport_stops"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    route_id = Column(String, ForeignKey("transport_routes.id"), index=True)
    name = Column(String)
    sequence = Column(Integer, default=1)
    address = Column(String, default="")
    pickup_time = Column(String, default="")
    drop_time = Column(String, default="")
    latitude = Column(Float, nullable=True)
    longitude = Column(Float, nullable=True)


class TransportVehicle(Base):
    __tablename__ = "transport_vehicles"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    number = Column(String, unique=True, index=True)
    kind = Column(String, default="Bus")
    capacity = Column(Integer, default=40)
    status = Column(String, default="available")
    driver_id = Column(String, nullable=True)


class TransportDriver(Base):
    __tablename__ = "transport_drivers"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    name = Column(String)
    employee_id = Column(String, default="")
    phone = Column(String, default="")
    license_no = Column(String, default="")
    license_expiry = Column(Date, nullable=True)
    status = Column(String, default="active")
    user_id = Column(String, nullable=True)


class TransportRequest(Base):
    """A transport request raised by a student or during admission."""
    __tablename__ = "transport_requests"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    student_id = Column(String, index=True)
    student_name = Column(String, default="")
    pickup_point = Column(String, default="")
    route_id = Column(String, nullable=True)
    stop_id = Column(String, nullable=True)
    status = Column(String, default="pending")
    created_at = Column(DateTime, default=datetime.utcnow)


class TransportAllocation(Base):
    __tablename__ = "transport_allocations"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    student_id = Column(String, index=True)
    route_id = Column(String)
    stop_id = Column(String)
    vehicle_id = Column(String)
    driver_id = Column(String, nullable=True)
    status = Column(String, default="active")
    assigned_at = Column(DateTime, default=datetime.utcnow)


class TransportTrip(Base):
    __tablename__ = "transport_trips"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    vehicle_id = Column(String)
    driver_id = Column(String)
    trip_type = Column(String)
    status = Column(String, default="running")
    started_at = Column(DateTime, default=datetime.utcnow)
    ended_at = Column(DateTime, nullable=True)
    latitude = Column(Float, nullable=True)
    longitude = Column(Float, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class AdmissionServiceRequest(Base):
    """Hostel/Transport work raised when an offer is accepted, before enrollment."""
    __tablename__ = "admission_service_requests"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    application_id = Column(String, ForeignKey("applications.id"), index=True)
    student_id = Column(String, ForeignKey("students.id"), nullable=True, index=True)
    department = Column(String, index=True)  # HOSTEL / TRANSPORT
    applicant_name = Column(String, default="")
    pickup_point = Column(String, default="")
    program_id = Column(String, ForeignKey("programs.id"), nullable=True)
    campus = Column(String, default="")
    section_code = Column(String, default="")
    group_name = Column(String, default="")
    status = Column(String, default="requested")  # requested/allocated/cancelled


class AdmissionClassAllocation(Base):
    """The final academic placement selected by the Admission Office."""
    __tablename__ = "admission_class_allocations"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    application_id = Column(String, ForeignKey("applications.id"), unique=True, index=True)
    program_id = Column(String, ForeignKey("programs.id"))
    campus = Column(String, default="")
    section_id = Column(String, ForeignKey("sections.id"))
    group_name = Column(String, default="")
    assigned_by_user_id = Column(String, ForeignKey("users.id"), nullable=True)
    assigned_at = Column(DateTime, default=datetime.utcnow)


class Asset(Base):
    __tablename__ = "assets"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    campus_scope_id = Column(String, ForeignKey("org_scopes.id"), nullable=True, index=True)
    tag = Column(String)
    name = Column(String)
    category = Column(String, default="")
    location = Column(String, default="")
    status = Column(String, default="in-service")   # in-service/maintenance/retired
    value = Column(Float, default=0)


# --------------------------------------------------------------------------- #
#  Research · Placements
# --------------------------------------------------------------------------- #
class ResearchProject(Base):
    __tablename__ = "research_projects"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    title = Column(String)
    pi_name = Column(String, default="")     # principal investigator
    dept = Column(String, default="")
    agency = Column(String, default="")
    grant_amount = Column(Float, default=0)
    status = Column(String, default="ongoing")  # proposed/ongoing/completed
    owner_id = Column(String, ForeignKey("staff_members.id"), nullable=True, index=True)
    category = Column(String, default="")
    summary = Column(Text, default="")
    start_date = Column(Date, nullable=True)
    expected_end_date = Column(Date, nullable=True)
    completed_at = Column(DateTime, nullable=True)
    closed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


class ResearchProgress(Base):
    __tablename__ = "research_progress"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    project_id = Column(String, ForeignKey("research_projects.id"), index=True)
    author_id = Column(String, ForeignKey("users.id"), index=True)
    author_name = Column(String, default="")
    content = Column(Text, default="")
    created_at = Column(DateTime, default=datetime.utcnow)


class ResearchMilestone(Base):
    __tablename__ = "research_milestones"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    project_id = Column(String, ForeignKey("research_projects.id"), index=True)
    title = Column(String)
    due_date = Column(Date, nullable=True)
    completed_at = Column(DateTime, nullable=True)
    completed_by = Column(String, default="")
    created_at = Column(DateTime, default=datetime.utcnow)


class ResearchPublication(Base):
    __tablename__ = "research_publications"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    owner_id = Column(String, ForeignKey("staff_members.id"), index=True)
    title = Column(String)
    publication_type = Column(String, default="journal")
    venue = Column(String, default="")
    authors = Column(Text, default="")
    publication_date = Column(Date, nullable=True)
    doi_url = Column(String, default="")
    volume_issue_pages = Column(String, default="")
    status = Column(String, default="draft")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


class Accreditation(Base):
    __tablename__ = "accreditations"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    title = Column(String)
    agency = Column(String, default="")
    entity_name = Column(String, default="")
    status = Column(String, default="active")
    awarded_on = Column(Date, nullable=True)
    valid_until = Column(Date, nullable=True)


class Partner(Base):
    __tablename__ = "partners"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    name = Column(String)
    kind = Column(String, default="")
    scope = Column(String, default="")
    status = Column(String, default="active")
    started_on = Column(Date, nullable=True)


class PlacementDrive(Base):
    __tablename__ = "placement_drives"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    campus_scope_id = Column(String, ForeignKey("org_scopes.id"), nullable=True, index=True)
    company = Column(String)
    role = Column(String, default="")
    ctc = Column(Float, default=0)           # in LPA
    date = Column(Date, nullable=True)
    eligible_cgpa = Column(Float, default=6.0)
    status = Column(String, default="scheduled")
    offers = Column(Integer, default=0)


# --------------------------------------------------------------------------- #
#  Student affairs: grievance · discipline
# --------------------------------------------------------------------------- #
class Complaint(Base):
    __tablename__ = "complaints"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    kind = Column(String, default="Grievance")   # Grievance/Ragging/Discipline
    raised_by = Column(String, default="")
    student_id = Column(String, ForeignKey("students.id"), nullable=True, index=True)
    subject = Column(String)
    detail = Column(Text, default="")
    status = Column(String, default="open")      # open/investigating/resolved
    severity = Column(String, default="normal")
    decision = Column(String, default="")
    decided_by = Column(String, default="")
    decided_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class StudentIdentityCard(Base):
    __tablename__ = "student_identity_cards"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    student_id = Column(String, ForeignKey("students.id"), index=True)
    card_number = Column(String, unique=True, index=True)
    blood_group = Column(String, default="")
    issued_on = Column(Date, default=date.today)
    valid_until = Column(Date, nullable=True)
    status = Column(String, default="active")
    verification_token = Column(String, unique=True, index=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


class CampusBuilding(Base):
    __tablename__ = 'campus_buildings'
    __table_args__ = (UniqueConstraint('tenant_id', 'campus_id', 'code'),)
    id = Column(String, primary_key=True)
    tenant_id = Column(String, nullable=False, index=True)
    campus_id = Column(String, ForeignKey('org_scopes.id'), nullable=False, index=True)
    code = Column(String(30), nullable=False)
    name = Column(String(120), nullable=False)
    floors = Column(Integer, nullable=False, default=1)


class CampusBuildingRoom(Base):
    __tablename__ = 'campus_building_rooms'
    __table_args__ = (UniqueConstraint('building_id', 'number'),)
    id = Column(String, primary_key=True)
    tenant_id = Column(String, nullable=False, index=True)
    building_id = Column(String, ForeignKey('campus_buildings.id'), nullable=False, index=True)
    number = Column(String(30), nullable=False)
    floor = Column(Integer, nullable=False, default=0)
    kind = Column(String(30), nullable=False, default='Classroom')
    capacity = Column(Integer, nullable=False, default=0)
    department_id = Column(String, ForeignKey('departments.id'), nullable=True, index=True)
