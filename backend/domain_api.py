# -*- coding: utf-8 -*-
"""
Domain API — the functional modules that let every office do its job.

Every read is scope-filtered; every mutation passes through the authority engine
(authorize()) using the office's RBAC authority for the verb the action maps to,
and is written to the hash-chained audit log. Actions the office may not perform
return 403 with the engine's reason — the same verdict the UI uses to disable
the control.
"""
from datetime import date, datetime, timedelta
import hashlib
import json
import csv
import io
import zipfile
from decimal import Decimal
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import and_, case, desc, false, func, or_, select, text
from sqlalchemy.exc import IntegrityError

from core import db, auth, uid, write_audit, notify, active_delegation_for
from database import office, TENANT, slug, SUPER_ADMIN_ROLE
from authority import authorize, ALLOW, DENY, Decision, pwhash
from matrices import rbac_for, scope_for, approval_limit_for, APPROVAL_LIMITS
from capabilities import (modules_for_office, module_meta, MODULE_ACTIONS,
                          MODULES, action_allowed_for_office)
import domain_models as D
from academic_scope import authorize_object, dean_scope_assignments, hierarchy
from governance_engine import validate_transition
from teaching import (active_allocation_for_section, active_allocations_for_faculty,
                      class_session_for_timetable, faculty_owns_section)
from models import User, Person, OrgScope, WorkflowInstance, Notification, Approval, AuditLog, AuthorityMembership

router = APIRouter(prefix="/api")


def is_operational_superadmin(ctx) -> bool:
    """True only for a verified Super Admin session opened for one institute."""
    from tenancy_context import database_id
    return bool(database_id.get() and ctx.get("office_n") == 28 and ctx.get("role") == SUPER_ADMIN_ROLE)

REPORTS = {
    "approval-aging": ("Approval aging", ["entity", "state", "updated_at"]),
    "curriculum-version-history": ("Curriculum version history", ["id", "program_id", "effective_term", "version", "status"]),
    "program-feasibility": ("Program feasibility", ["program_id", "capacity", "intake", "faculty_ready", "infrastructure_ready"]),
    "faculty-workload": ("Faculty workload", ["faculty_id", "term", "workload_units"]),
    "timetable-readiness": ("Timetable readiness", ["id", "kind", "severity", "status"]),
    "delivery-status": ("Delivery status", ["section_id", "term", "completion_pct", "status"]),
    "quality-action-aging": ("Quality action aging", ["id", "review_id", "priority", "state", "deadline"]),
    "co-po-attainment": ("CO/PO attainment", ["outcome", "code", "attainment"]),
    "semester-comparison": ("Semester comparison", ["term", "metric", "value"]),
}


@router.get("/academics/dean-dashboard")
def dean_dashboard(
    academic_year: str = "",
    semester: int | None = None,
    school_id: str = "",
    dept_id: str = "",
    program_id: str = "",
    ctx=Depends(auth),
    s=Depends(db),
):
    """Return the Dean's filtered executive view from authorized academic rows."""
    require(gate(s, ctx, "academics", "view", governance=True)[0])
    academic_year_options = [
        row.name for row in s.query(D.AcademicYear)
        .filter(D.AcademicYear.tenant_id == ctx["tenant_id"], D.AcademicYear.is_active == True)
        .order_by(D.AcademicYear.start_date.desc(), D.AcademicYear.name.desc()).all()
    ]
    semester_options = [
        row[0] for row in s.query(D.Semester.sequence)
        .join(D.AcademicYear, D.Semester.academic_year_id == D.AcademicYear.id)
        .filter(D.AcademicYear.tenant_id == ctx["tenant_id"], D.Semester.is_active == True)
        .distinct().order_by(D.Semester.sequence).all()
    ]
    courses = scoped_academic_query(s, D.Course, ctx)
    # Archived/inactive catalogue rows are not current academic delivery.
    courses = courses.filter(~D.Course.status.in_(["Archived", "Inactive", "Deleted"]))
    if school_id:
        courses = courses.filter(D.Course.school_id == school_id)
    if dept_id:
        courses = courses.filter(D.Course.dept_id == dept_id)
    if program_id:
        courses = courses.filter(D.Course.program_id == program_id)
    course_rows = courses.all()
    course_ids = {row.id for row in course_rows}
    schools = scoped_academic_query(s, D.School, ctx)
    if school_id:
        schools = schools.filter(D.School.id == school_id)
    school_rows = schools.all()
    departments = scoped_academic_query(s, D.Department, ctx)
    if school_id:
        departments = departments.filter(or_(D.Department.school_id == school_id, D.Department.campus == school_id))
    if dept_id:
        departments = departments.filter(D.Department.id == dept_id)
    department_rows = departments.all()
    department_ids = {row.id for row in department_rows}
    programs = scoped_academic_query(s, D.Program, ctx)
    if school_id:
        programs = programs.filter(D.Program.school_id == school_id)
    if dept_id:
        programs = programs.filter(D.Program.dept_id == dept_id)
    if program_id:
        programs = programs.filter(D.Program.id == program_id)
    program_rows = programs.all()
    program_ids = {row.id for row in program_rows}

    sections = scoped_academic_query(s, D.Section, ctx)
    if course_ids:
        sections = sections.filter(D.Section.course_id.in_(course_ids))
    else:
        sections = sections.filter(text("1=0"))
    if semester is not None:
        sections = sections.filter(D.Section.term.like(f"%{semester}%"))
    section_rows = sections.all()
    section_ids = {row.id for row in section_rows}

    # Timetable readiness is an operational state owned by the Academic
    # Coordinator workflow.  Do not infer it from course-completion rows:
    # completion tracks delivery after teaching begins, whereas these plans
    # record whether a section can actually be released for delivery.
    offering_query = s.query(D.CourseOffering).filter(
        D.CourseOffering.tenant_id == ctx["tenant_id"],
        D.CourseOffering.course_id.in_(course_ids) if course_ids else text("1=0"),
    )
    if program_id:
        offering_query = offering_query.filter(D.CourseOffering.program_id == program_id)
    if academic_year:
        offering_query = offering_query.filter(D.CourseOffering.academic_year == academic_year)
    if semester is not None:
        offering_query = offering_query.filter(D.CourseOffering.semester == semester)
    offering_rows = offering_query.all()
    offering_ids = {row.id for row in offering_rows}
    # A legacy section without an offering is still valid historical data for
    # delivery/attendance analytics, but it is not a Coordinator planning
    # work item.  Restrict the readiness pipeline to sections with a matching
    # operational offering so old records cannot inflate "Not Submitted".
    coordinator_section_ids = {
        row.id for row in section_rows if row.offering_id and row.offering_id in offering_ids
    }
    timetable_plans = s.query(D.TimetablePlanWorkflow).filter(
        D.TimetablePlanWorkflow.tenant_id == ctx["tenant_id"],
        D.TimetablePlanWorkflow.section_id.in_(coordinator_section_ids) if coordinator_section_ids else text("1=0"),
        D.TimetablePlanWorkflow.offering_id.in_(offering_ids) if offering_ids else text("1=0"),
    ).all()
    plan_by_section = {}
    plan_priority = {"Published": 7, "Approved": 6, "VP Review": 5, "Dean Review": 4, "HOD Review": 3,
                     "VP Returned": 2, "Dean Returned": 2, "HOD Returned": 2, "Draft": 0, "Closed": 0}
    for plan in timetable_plans:
        current = plan_by_section.get(plan.section_id)
        if current is None or plan_priority.get(plan.status, -1) >= plan_priority.get(current.status, -1):
            plan_by_section[plan.section_id] = plan
    published_sections = {section_id for section_id, plan in plan_by_section.items() if plan.status == "Published"}
    review_sections = {section_id for section_id, plan in plan_by_section.items() if plan.status in {"HOD Review", "Dean Review", "VP Review", "Approved"}}
    returned_sections = {section_id for section_id, plan in plan_by_section.items() if plan.status in {"HOD Returned", "Dean Returned", "VP Returned"}}
    active_entry_ids = {
        row[0] for row in s.query(D.TimetableEntry.id).filter(
            D.TimetableEntry.tenant_id == ctx["tenant_id"],
            D.TimetableEntry.section_id.in_(coordinator_section_ids) if coordinator_section_ids else text("1=0"),
            D.TimetableEntry.status == "active",
        ).all()
    }
    timetable_conflicts = s.query(D.TimetableConflict).filter(
        D.TimetableConflict.tenant_id == ctx["tenant_id"],
        D.TimetableConflict.status != "Resolved",
        or_(D.TimetableConflict.left_entry_id.in_(active_entry_ids), D.TimetableConflict.right_entry_id.in_(active_entry_ids)) if active_entry_ids else text("1=0"),
    ).all()

    proposals = s.query(D.AcademicProposal).filter(
        D.AcademicProposal.tenant_id == ctx["tenant_id"],
        D.AcademicProposal.assigned_to_office_n == ctx["office_n"],
        D.AcademicProposal.state.in_(["SUBMITTED", "RESUBMITTED"]),
    ).all()
    scoped_proposals = [row for row in proposals if not row.dept_id or row.dept_id in department_ids]
    curriculum_proposals = s.query(D.AcademicProposal).filter(
        D.AcademicProposal.tenant_id == ctx["tenant_id"],
        D.AcademicProposal.proposal_type == "curriculum",
        D.AcademicProposal.assigned_to_office_n == ctx["office_n"],
    ).all()
    scoped_curriculum_proposals = [row for row in curriculum_proposals if not row.dept_id or row.dept_id in department_ids]
    reviews = scoped_academic_query(s, D.AcademicQualityReview, ctx).all()
    actions = scoped_academic_query(s, D.CorrectiveAction, ctx).all()
    exceptions = scoped_academic_query(s, D.TimetableException, ctx).all()
    # Official Dean metrics use only Exam Controller-published result sheets.
    # Faculty draft marks and development samples are intentionally excluded.
    published_sheet_ids = [row[0] for row in s.query(D.ResultSheet.id).filter(
        D.ResultSheet.tenant_id == ctx["tenant_id"], D.ResultSheet.status == "published",
    ).all()]
    all_results = s.query(D.StudentSubjectResult).filter(
        D.StudentSubjectResult.tenant_id == ctx["tenant_id"],
        D.StudentSubjectResult.course_id.in_(course_ids) if course_ids else text("1=0"),
        D.StudentSubjectResult.source == "examination",
        D.StudentSubjectResult.published_at != None,
        D.StudentSubjectResult.result_sheet_id.in_(published_sheet_ids) if published_sheet_ids else text("1=0"),
    ).all()
    results = all_results
    if academic_year:
        results = [row for row in results if row.academic_year == academic_year]
    if semester is not None:
        results = [row for row in results if row.semester == semester]
    student_scope = scoped_academic_query(s, D.Student, ctx)
    if school_id:
        student_scope = student_scope.filter(D.Student.dept_id.in_([r.id for r in department_rows])) if department_rows else student_scope.filter(text("1=0"))
    if dept_id:
        student_scope = student_scope.filter(D.Student.dept_id == dept_id)
    if program_id:
        student_scope = student_scope.filter(D.Student.program_id == program_id)
    student_rows = student_scope.all()
    attendance = s.query(D.AttendanceRecord).filter(
        D.AttendanceRecord.tenant_id == ctx["tenant_id"],
        D.AttendanceRecord.section_id.in_(section_ids) if section_ids else text("1=0"),
    ).all()
    completions = s.query(D.CourseCompletion).filter(
        D.CourseCompletion.tenant_id == ctx["tenant_id"],
        D.CourseCompletion.section_id.in_(section_ids) if section_ids else text("1=0"),
    ).all()
    allocations = s.query(D.FacultyAllocation).filter(
        D.FacultyAllocation.tenant_id == ctx["tenant_id"],
        D.FacultyAllocation.section_id.in_(section_ids) if section_ids else text("1=0"),
    ).all()
    calendar = s.query(D.AcademicCalendarEntry).filter(
        D.AcademicCalendarEntry.tenant_id == ctx["tenant_id"],
        D.AcademicCalendarEntry.status == "Published",
        D.AcademicCalendarEntry.start_date >= date.today(),
    ).order_by(D.AcademicCalendarEntry.start_date).limit(8).all()

    passed = sum(1 for row in results if row.outcome == "passed")
    attendance_rate = round(100 * sum(1 for row in attendance if row.present) / len(attendance), 1) if attendance else None
    pass_rate = round(100 * passed / len(results), 1) if results else None
    cgpa_values = [row.cgpa for row in student_rows if row.cgpa is not None]
    avg_cgpa = round(sum(cgpa_values) / len(cgpa_values), 2) if cgpa_values else None
    active_backlogs = sum(1 for row in results if row.outcome == "failed")
    at_risk_students = sum(1 for row in student_rows if row.cgpa is not None and row.cgpa < 6)
    department_map = {row.id: row.name for row in department_rows}
    course_map = {row.id: row for row in course_rows}
    department_scores = {}
    for row in results:
        course = course_map.get(row.course_id)
        if course:
            bucket = department_scores.setdefault(course.dept_id, [0, 0])
            bucket[0] += 1
            bucket[1] += row.outcome == "passed"
    department_performance = [
        {"id": key, "name": department_map.get(key, key), "pass_rate": round(100 * values[1] / values[0], 1)}
        for key, values in department_scores.items()
    ]
    curriculum_states = {}
    for row in scoped_curriculum_proposals:
        if row.state == "APPROVED":
            label = "Approved"
        elif row.state in {"SUBMITTED", "RESUBMITTED", "UNDER_REVIEW"}:
            label = "Overdue" if row.due_at and row.due_at < datetime.utcnow() else "In Review"
        elif row.state == "RETURNED":
            label = "Returned"
        else:
            continue
        curriculum_states[label] = curriculum_states.get(label, 0) + 1
    workload = {}
    for row in allocations:
        workload[row.faculty_person_id] = workload.get(row.faculty_person_id, 0) + float(row.workload_units or 0)
    average_workload_units = sum(workload.values()) / len(workload) if workload else 0
    workload_status = "Underloaded" if average_workload_units < 2 else "Balanced" if average_workload_units <= 4 else "Overloaded"
    workload_summary = {
        "underloaded": sum(1 for value in workload.values() if value < 2),
        "balanced": sum(1 for value in workload.values() if 2 <= value <= 4),
        "overloaded": sum(1 for value in workload.values() if value > 4),
        "avg_load": round(min(100, max(0, average_workload_units / 4 * 100)), 1),
        "status": workload_status if workload else None,
    }
    # Report pending work by proposal type.  Programme inventory is not the
    # same as programme changes awaiting a Dean decision.
    calendar_review_rows = ((s.query(D.AcademicCalendarEntry)
                             .filter(D.AcademicCalendarEntry.tenant_id == ctx["tenant_id"],
                                     D.AcademicCalendarEntry.status == "Dean Review")
                             .order_by(desc(D.AcademicCalendarEntry.updated_at)).all())
                            if ctx["office_n"] == 6 else [])
    approval_counts = {
        proposal_type: sum(1 for row in scoped_proposals if row.proposal_type == proposal_type)
        for proposal_type in ("program", "curriculum", "calendar", "allocation")
    }
    approval_counts["calendar"] += len(calendar_review_rows)
    faculty_query = scoped_academic_query(s, D.StaffMember, ctx).filter(D.StaffMember.status == "active")
    if school_id:
        faculty_query = faculty_query.filter(D.StaffMember.school_id == school_id)
    if dept_id:
        faculty_query = faculty_query.filter(D.StaffMember.dept_id == dept_id)
    if program_id:
        faculty_query = faculty_query.filter(D.StaffMember.program_id == program_id)
    # Include active faculty with no allocation in the denominator so the
    # average is representative and the gauge has a useful empty state.
    faculty_rows = faculty_query.all()
    faculty_ids = {row.id for row in faculty_rows}
    scoped_loads = {faculty_id: units for faculty_id, units in workload.items() if faculty_id in faculty_ids}
    average_workload_units = sum(scoped_loads.values()) / len(faculty_ids) if faculty_ids else 0
    max_units = 4.0
    workload_summary = {
        "underloaded": sum(1 for faculty_id in faculty_ids if scoped_loads.get(faculty_id, 0) < 2),
        "balanced": sum(1 for faculty_id in faculty_ids if 2 <= scoped_loads.get(faculty_id, 0) <= max_units),
        "overloaded": sum(1 for faculty_id in faculty_ids if scoped_loads.get(faculty_id, 0) > max_units),
        "assigned": sum(1 for faculty_id in faculty_ids if scoped_loads.get(faculty_id, 0) > 0),
        "unassigned": sum(1 for faculty_id in faculty_ids if scoped_loads.get(faculty_id, 0) <= 0),
        "faculty_count": len(faculty_ids), "total_units": round(sum(scoped_loads.values()), 1),
        "avg_units": round(average_workload_units, 2), "capacity_units": max_units,
        "avg_load": round(min(100, max(0, average_workload_units / max_units * 100)), 1),
        "status": "No allocation data" if not faculty_ids or not scoped_loads else "Underloaded" if average_workload_units < 2 else "Balanced" if average_workload_units <= max_units else "Overloaded",
    }
    def comparison(current, previous, unit, label):
        if current is None or previous is None:
            return None
        return {"change": round(current - previous, 1), "unit": unit, "label": label}

    result_years = sorted({row.academic_year for row in all_results if row.academic_year})
    previous_year = result_years[result_years.index(academic_year) - 1] if academic_year in result_years and result_years.index(academic_year) else None
    previous_results = [row for row in all_results if row.academic_year == previous_year] if previous_year else []
    previous_pass_rate = round(100 * sum(1 for row in previous_results if row.outcome == "passed") / len(previous_results), 1) if previous_results else None
    previous_backlogs = sum(1 for row in previous_results if row.outcome == "failed") if previous_results else None
    recent_start, prior_start = date.today() - timedelta(days=29), date.today() - timedelta(days=59)
    recent_attendance = [row for row in attendance if row.on_date and row.on_date >= recent_start]
    prior_attendance = [row for row in attendance if row.on_date and prior_start <= row.on_date < recent_start]
    recent_rate = round(100 * sum(1 for row in recent_attendance if row.present) / len(recent_attendance), 1) if recent_attendance else None
    prior_rate = round(100 * sum(1 for row in prior_attendance if row.present) / len(prior_attendance), 1) if prior_attendance else None
    backlog_rate = active_backlogs / max(1, len(student_rows))
    risk_rate = at_risk_students / max(1, len(cgpa_values))

    def health_status(key, value):
        if value is None:
            return "unavailable"
        if key == "avg_cgpa":
            return "on_track" if value >= 7 else "watch" if value >= 6 else "action"
        if key in {"pass_rate", "attendance"}:
            return "on_track" if value >= 75 else "watch" if value >= 60 else "action"
        rate = backlog_rate if key == "active_backlogs" else risk_rate
        return "on_track" if rate <= .03 else "watch" if rate <= .10 else "action"

    health_scorecard = [
        {"key": "avg_cgpa", "label": "Average CGPA", "value": avg_cgpa, "target": "Target ≥ 7.00", "status": health_status("avg_cgpa", avg_cgpa), "comparison": None, "route": "analytics"},
        {"key": "pass_rate", "label": "Pass rate", "value": pass_rate, "target": "Target ≥ 75%", "status": health_status("pass_rate", pass_rate), "comparison": comparison(pass_rate, previous_pass_rate, "points", f"vs {previous_year}") if academic_year else None, "route": "analytics"},
        {"key": "attendance", "label": "Attendance", "value": attendance_rate, "target": "Target ≥ 75%", "status": health_status("attendance", attendance_rate), "comparison": comparison(recent_rate, prior_rate, "points", "vs prior 30 days"), "route": "attendance"},
        {"key": "active_backlogs", "label": "Active backlogs", "value": active_backlogs, "target": "Target ≤ 3% of students", "status": health_status("active_backlogs", active_backlogs), "comparison": comparison(active_backlogs, previous_backlogs, "count", f"vs {previous_year}") if academic_year else None, "route": "students"},
        {"key": "at_risk_students", "label": "At-risk students", "value": at_risk_students, "target": "Target ≤ 3% of assessed students", "status": health_status("at_risk_students", at_risk_students), "comparison": None, "route": "students"},
    ]
    priority_metric = next((row for status in ("action", "watch") for row in health_scorecard if row["status"] == status), None)
    priority_messages = {
        "attendance": "Attendance is below the operating target. Review affected sections.",
        "pass_rate": "Pass rate needs attention. Review result and intervention data.",
        "avg_cgpa": "Average CGPA is below target. Review academic support actions.",
        "active_backlogs": "Backlogs exceed the operating threshold. Open the student risk list.",
        "at_risk_students": "At-risk student volume needs review. Open the intervention list.",
    }
    health_priority = {"status": priority_metric["status"], "metric": priority_metric["label"], "message": priority_messages[priority_metric["key"]], "route": priority_metric["route"]} if priority_metric else {"status": "on_track", "metric": "Academic health", "message": "All tracked academic health measures are on target.", "route": "analytics"}
    return {
        "filters": {"academic_year": academic_year, "semester": semester, "school_id": school_id, "dept_id": dept_id, "program_id": program_id},
        "options": {
            "academic_years": academic_year_options,
            "semesters": semester_options,
            "schools": [{"id": row.id, "name": row.name} for row in school_rows],
            "departments": [{"id": row.id, "name": row.name} for row in department_rows],
            "programs": [{"id": row.id, "name": row.name} for row in program_rows],
        },
        "kpis": {
            "programs": len(program_rows), "departments": len(department_rows), "courses": len(course_rows),
            "faculty": len(faculty_rows), "curriculum_reviews": approval_counts["curriculum"],
            "timetable_conflicts": len(timetable_conflicts) + sum(1 for row in exceptions if row.status != "RESOLVED"), "academic_actions": sum(1 for row in actions if row.state != "VERIFIED"),
            "academic_risks": len(reviews), "needs_my_decision": len(scoped_proposals) + len(calendar_review_rows),
        },
        "approvals": approval_counts,
        "calendar_review_queue": [_calendar_entry_payload(row, ctx) for row in calendar_review_rows],
        "health": {
            "attendance": attendance_rate,
            "pass_rate": pass_rate,
            "avg_cgpa": avg_cgpa,
            "active_backlogs": active_backlogs,
            "at_risk_students": at_risk_students,
            "active_actions": sum(1 for row in actions if row.state != "VERIFIED"),
            "risk_indicators": len(reviews),
        },
        "health_scorecard": health_scorecard,
        "health_priority": health_priority,
        "data_as_of": datetime.utcnow().isoformat(),
        "department_performance": department_performance,
        "curriculum_status": curriculum_states,
        "timetable_readiness": {
            "completed": len(published_sections),
            "in_progress": len(review_sections),
            "pending": max(0, len(coordinator_section_ids - published_sections - review_sections)),
            "returned": len(returned_sections),
            "conflicts": len(timetable_conflicts) + sum(1 for row in exceptions if row.status != "RESOLVED"),
        },
        "coordinator_workflow": {
            "offerings": len(offering_rows), "sections": len(coordinator_section_ids),
            "plans": len(timetable_plans), "published": len(published_sections),
            "hod_review": sum(1 for row in timetable_plans if row.status == "HOD Review"),
            "vp_review": sum(1 for row in timetable_plans if row.status == "VP Review"),
            "approved": sum(1 for row in timetable_plans if row.status == "Approved"),
            "returned": len(returned_sections), "open_conflicts": len(timetable_conflicts),
        },
        "faculty_workload": workload_summary,
        "result_trends": [{"academic_year": year, "pass_rate": round(100 * sum(1 for row in rows if row.outcome == "passed") / len(rows), 1)} for year in sorted({row.academic_year for row in results}) for rows in [[item for item in results if item.academic_year == year]] if rows],
        "milestones": [{"id": row.id, "title": row.title, "category": row.category, "start_date": row.start_date.isoformat(), "end_date": row.end_date.isoformat() if row.end_date else None} for row in calendar],
    }


@router.post("/jobs")
def enqueue_job(body: dict, ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "academics", "export")[0])
    if ctx.get("office_n") not in {6, 10, 17, 28, 40}: raise HTTPException(403, "Worker operations access denied")
    key=(body.get("idempotency_key") or "").strip()
    operation=(body.get("operation") or "").strip()
    if not key or not operation: raise HTTPException(422, "operation and idempotency_key are required")
    existing=s.execute(text("SELECT id, status FROM icms_jobs WHERE idempotency_key=:key"), {"key":key}).first()
    if existing: return {"id":existing.id,"status":existing.status,"duplicate":True}
    job_id=uid(); s.execute(text("INSERT INTO icms_jobs (id,queue,payload,idempotency_key) VALUES (:id,:queue,:payload,:key)"), {"id":job_id,"queue":body.get("queue","default"),"payload":json.dumps({"operation":operation,"payload":body.get("payload",{})}),"key":key}); s.commit()
    return {"id":job_id,"status":"queued","duplicate":False}


@router.get("/jobs")
def job_monitor(ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "academics", "view")[0])
    if ctx.get("office_n") not in {6, 10, 17, 28, 40}: raise HTTPException(403, "Worker monitoring access denied")
    try: rows=s.execute(text("SELECT id,queue,status,attempts,last_error,created_at FROM icms_jobs ORDER BY created_at DESC LIMIT 100")).all(); workers=s.execute(text("SELECT worker_id,status,processed,failed,last_error,updated_at FROM icms_worker_heartbeats ORDER BY updated_at DESC")).all()
    except Exception: return {"jobs":[]}
    return {"jobs":[dict(row._mapping) for row in rows],"dead_letter":sum(1 for row in rows if row.status=="dead_letter"),"workers":[dict(row._mapping) for row in workers]}


@router.get("/academics/reports/{report_type}.csv")
def academic_report(report_type: str, ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "academics", "export", governance=True)[0])
    if report_type not in REPORTS: raise HTTPException(404, "Unknown academic report")
    _, headers=REPORTS[report_type]; rows=[]
    if report_type == "quality-action-aging":
        rows=[[x.id,x.review_id,x.priority,x.state,x.deadline.isoformat() if x.deadline else ""] for x in scoped_academic_query(s,D.CorrectiveAction,ctx).all()]
    elif report_type == "approval-aging":
        rows=[[x.id,x.state,x.updated_at.isoformat() if x.updated_at else ""] for x in s.query(D.AcademicProposal).filter(D.AcademicProposal.tenant_id==TENANT).all()]
    elif report_type == "timetable-readiness":
        rows=[[x.id,x.kind,x.severity,x.status] for x in scoped_academic_query(s,D.TimetableException,ctx).all()]
    elif report_type == "delivery-status":
        rows=[[x.section_id,x.term,x.completion_pct,x.status] for x in s.query(D.CourseCompletion).filter(D.CourseCompletion.tenant_id==TENANT).all()]
    elif report_type == "curriculum-version-history":
        rows=[[x.id,x.program_id,x.effective_term,x.version,x.status] for x in s.query(D.CurriculumVersion).filter(D.CurriculumVersion.tenant_id==TENANT).all()]
    elif report_type == "program-feasibility":
        rows=[[x.proposal_id,x.capacity,x.intake,x.faculty_ready,x.infrastructure_ready] for x in s.query(D.ProgramAssessment).filter(D.ProgramAssessment.tenant_id==TENANT).all()]
    elif report_type == "faculty-workload":
        rows=[[x.faculty_person_id,x.term,x.workload_units] for x in s.query(D.FacultyAllocation).filter(D.FacultyAllocation.tenant_id==TENANT).all()]
    elif report_type == "co-po-attainment":
        data=attainment("","",ctx,s); rows=[["CO",x["code"],x["attainment"]] for x in data["course_outcomes"]]+[["PO",x["code"],x["attainment"]] for x in data["program_outcomes"]]
    elif report_type == "semester-comparison":
        rows=[[x.academic_year,"results",x.percentage] for x in s.query(D.StudentSubjectResult).filter(D.StudentSubjectResult.tenant_id==TENANT,D.StudentSubjectResult.percentage!=None).all()]
    output=io.StringIO(); csv.writer(output).writerows([headers,*rows])
    return Response(output.getvalue(), media_type="text/csv", headers={"Content-Disposition":f'attachment; filename="icms-{report_type}.csv"'})


@router.get("/academics/reports/{report_type}.{file_format}")
def academic_report_file(report_type: str, file_format: str, ctx=Depends(auth), s=Depends(db)):
    if file_format not in {"pdf", "xlsx"}: raise HTTPException(404, "Unsupported report format")
    csv_response=academic_report(report_type,ctx,s)
    rows=list(csv.reader(io.StringIO(csv_response.body.decode())))
    if file_format == "pdf":
        from reportlab.lib.pagesizes import letter
        from reportlab.pdfgen import canvas
        stream=io.BytesIO(); page=canvas.Canvas(stream,pagesize=letter); y=760
        for row in rows:
            page.drawString(36,y," | ".join(str(item)[:35] for item in row)); y-=16
            if y < 40: page.showPage(); y=760
        page.save(); content=stream.getvalue(); media="application/pdf"
    else:
        stream=io.BytesIO()
        with zipfile.ZipFile(stream,"w",zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("[Content_Types].xml", "<Types xmlns=\"http://schemas.openxmlformats.org/package/2006/content-types\"><Override PartName=\"/xl/workbook.xml\" ContentType=\"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml\"/><Override PartName=\"/xl/worksheets/sheet1.xml\" ContentType=\"application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml\"/></Types>")
            archive.writestr("_rels/.rels", "<Relationships xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\"><Relationship Id=\"rId1\" Type=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument\" Target=\"xl/workbook.xml\"/></Relationships>")
            archive.writestr("xl/_rels/workbook.xml.rels", "<Relationships xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\"><Relationship Id=\"rId1\" Type=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet\" Target=\"worksheets/sheet1.xml\"/></Relationships>")
            archive.writestr("xl/workbook.xml", "<workbook xmlns=\"http://schemas.openxmlformats.org/spreadsheetml/2006/main\" xmlns:r=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships\"><sheets><sheet name=\"Report\" sheetId=\"1\" r:id=\"rId1\"/></sheets></workbook>")
            cells=[]
            for row_no,row in enumerate(rows,1):
                cells.append(f"<row r=\"{row_no}\">"+"".join(f"<c t=\"inlineStr\"><is><t>{str(value).replace('&','&amp;').replace('<','&lt;')}</t></is></c>" for value in row)+"</row>")
            archive.writestr("xl/worksheets/sheet1.xml", "<worksheet xmlns=\"http://schemas.openxmlformats.org/spreadsheetml/2006/main\"><sheetData>"+"".join(cells)+"</sheetData></worksheet>")
        content=stream.getvalue(); media="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    return Response(content,media_type=media,headers={"Content-Disposition":f'attachment; filename="icms-{report_type}.{file_format}"'})


def _ensure_student_portal_account(s, student):
    """Give an invoiced student a portal account, without duplicating existing users."""
    if student.user_id and s.get(User, student.user_id):
        return False
    from tenancy_context import database_id
    if database_id.get():
        # Institute accounts are provisioned by Admissions, not by billing.
        return False
    username = (student.roll_no or "").strip().lower()
    if not username:
        return False
    user = s.query(User).filter(func.lower(User.username) == username).first()
    if user:
        if student.user_id != user.id:
            student.user_id = user.id
        return False

    person_id = f"person_student_{username}"
    if not s.get(Person, person_id):
        s.add(Person(id=person_id, tenant_id=TENANT, name=student.name,
                     email=student.email or f"{username}@icms.edu", contact=""))
    user = User(id=f"user_student_{username}", tenant_id=TENANT, person_id=person_id,
                username=username, password_hash=pwhash("demo123"), status="active",
                mfa_enabled=False, office_n=36, role="Student", scope_level="individual",
                scope_ref=student.id)
    s.add(user)
    student.user_id = user.id
    return True

# Which module actions are monetary approvals (limit-checked & escalatable).
MONETARY = {("finance", "waive"): ("fee_waiver", "Vice-Chancellor"),
            ("finance", "approve_budget"): ("purchase_request", "CFO"),
            ("procurement", "approve"): ("purchase_request", "CFO")}


# --------------------------------------------------------------------------- #
#  Authority gate for a module action                                         #
# --------------------------------------------------------------------------- #
# Programme Coordinators prepare programme-scoped proposals.  They belong in
# the governed *source* set so their explicitly authorised endpoints are
# reachable; approval remains restricted by each workflow's stage policy.
ACADEMIC_GOVERNANCE_OFFICES = {6, 10, 17, 41}


def academic_scope_allows(ctx, *, dept_id=None, program_id=None, section_id=None) -> bool:
    """Central academic-object scope policy used by governance endpoints."""
    office_n = ctx.get("office_n")
    if office_n == 6:
        return True
    if office_n not in ACADEMIC_GOVERNANCE_OFFICES:
        return False
    scope_ref = (ctx.get("scope_ref") or "").strip()
    # HOD/coordinator tokens carry department scope; tolerate legacy tokens
    # whose scope is represented by the staff profile (checked by callers).
    if dept_id and scope_ref and scope_ref not in {dept_id, f"dept_{dept_id}", f"scope_{dept_id}"}:
        return False
    return True


def actor_department_id(s, ctx):
    staff = _staff_profile(s, ctx)
    if staff and staff.dept_id:
        return staff.dept_id
    scope_ref = (ctx.get("scope_ref") or "").strip()
    # Department identifiers are commonly named ``dept_*``.  Resolve the
    # persisted identifier before treating that prefix as a scope wrapper.
    if scope_ref and s.get(D.Department, scope_ref):
        return scope_ref
    ref = scope_ref.removeprefix("dept_").removeprefix("scope_")
    return ref if s.get(D.Department, ref) else None


def scoped_academic_query(s, model, ctx):
    """Build a database-scoped query for academic models (never frontend-filtered)."""
    q = s.query(model).filter(getattr(model, "tenant_id") == ctx.get("tenant_id", TENANT))
    # A platform Super Admin only operates after selecting one institute. At
    # that point the database itself is the tenant boundary, so applying its
    # platform scope_ref would incorrectly hide department/section records.
    if is_operational_superadmin(ctx):
        return q
    if ctx.get("office_n") == 6:
        assignments = dean_scope_assignments(ctx, s)
        # Development compatibility is intentionally temporary: a local legacy
        # database without assignments remains readable.  Production has no
        # equivalent fallback and fails closed.
        from database import demo_data_enabled
        if not assignments:
            return q if demo_data_enabled() else q.filter(false())
        clauses = []
        for assignment in assignments:
            filters = []
            unsupported_narrow_scope = False
            if assignment.school_id:
                if hasattr(model, "school_id"):
                    filters.append(getattr(model, "school_id") == assignment.school_id)
                elif getattr(model, "__tablename__", "") == "departments":
                    filters.append(or_(D.Department.school_id == assignment.school_id, D.Department.campus == assignment.school_id))
                elif getattr(model, "__tablename__", "") == "schools":
                    filters.append(D.School.id == assignment.school_id)
                else:
                    unsupported_narrow_scope = True
            if assignment.dept_id:
                if hasattr(model, "dept_id"):
                    filters.append(getattr(model, "dept_id") == assignment.dept_id)
                elif getattr(model, "__tablename__", "") == "departments":
                    filters.append(D.Department.id == assignment.dept_id)
                elif getattr(model, "__tablename__", "") == "schools":
                    filters.append(D.School.id == s.query(D.Department.school_id).filter(
                        D.Department.id == assignment.dept_id,
                        D.Department.tenant_id == ctx.get("tenant_id", TENANT),
                    ).scalar_subquery())
                else:
                    unsupported_narrow_scope = True
            if assignment.program_id:
                if hasattr(model, "program_id"):
                    filters.append(getattr(model, "program_id") == assignment.program_id)
                elif getattr(model, "__tablename__", "") == "programs":
                    filters.append(D.Program.id == assignment.program_id)
                elif getattr(model, "__tablename__", "") == "departments":
                    filters.append(D.Department.id == s.query(D.Program.dept_id).filter(
                        D.Program.id == assignment.program_id,
                        D.Program.tenant_id == ctx.get("tenant_id", TENANT),
                    ).scalar_subquery())
                elif getattr(model, "__tablename__", "") == "schools":
                    filters.append(D.School.id == s.query(D.Department.school_id).join(
                        D.Program, D.Program.dept_id == D.Department.id,
                    ).filter(
                        D.Program.id == assignment.program_id,
                        D.Program.tenant_id == ctx.get("tenant_id", TENANT),
                        D.Department.tenant_id == ctx.get("tenant_id", TENANT),
                    ).scalar_subquery())
                else:
                    unsupported_narrow_scope = True
            if assignment.section_id:
                if hasattr(model, "section_id"):
                    filters.append(getattr(model, "section_id") == assignment.section_id)
                elif getattr(model, "__tablename__", "") == "sections":
                    filters.append(D.Section.id == assignment.section_id)
                elif getattr(model, "__tablename__", "") == "departments":
                    filters.append(D.Department.id == s.query(D.Section.dept_id).filter(
                        D.Section.id == assignment.section_id,
                        D.Section.tenant_id == ctx.get("tenant_id", TENANT),
                    ).scalar_subquery())
                elif getattr(model, "__tablename__", "") == "schools":
                    filters.append(D.School.id == s.query(D.Department.school_id).join(
                        D.Section, D.Section.dept_id == D.Department.id,
                    ).filter(
                        D.Section.id == assignment.section_id,
                        D.Section.tenant_id == ctx.get("tenant_id", TENANT),
                        D.Department.tenant_id == ctx.get("tenant_id", TENANT),
                    ).scalar_subquery())
                else:
                    unsupported_narrow_scope = True
            if not unsupported_narrow_scope:
                clauses.append(and_(*filters) if filters else false())
        return q.filter(or_(*clauses)) if clauses else q.filter(false())
    ref = (ctx.get("scope_ref") or "").strip()
    school_ref = ref if ref.startswith("school_") else None
    ref = actor_department_id(s, ctx) or ref.removeprefix("dept_").removeprefix("scope_")
    if school_ref and hasattr(model, "school_id"):
        return q.filter(getattr(model, "school_id") == school_ref)
    if ref and getattr(model, "__tablename__", "") == "departments":
        return q.filter(getattr(model, "id") == ref)
    if ref and hasattr(model, "dept_id"):
        q = q.filter(getattr(model, "dept_id") == ref)
    elif ref and hasattr(model, "scope_ref"):
        q = q.filter(getattr(model, "scope_ref") == ref)
    return q


def require_academic_object(s, ctx, obj, action="read", label="academic object", allow_dean=True):
    if not obj:
        raise HTTPException(404, f"{label} not found")
    if is_operational_superadmin(ctx):
        return obj
    authorize_object(ctx, s, obj, action, allow_dean=allow_dean)
    return obj


def gate(s, ctx, module: str, action: str, amount=None, governance: bool = False):
    """Return the Decision for (module, action); raise 403 if not ALLOW/ESCALATE."""
    verb = MODULE_ACTIONS.get(module, {}).get(action, "view")
    if is_operational_superadmin(ctx):
        return Decision(ALLOW, "Platform Super Admin access", "Allowed"), verb
    o = office(ctx["office_n"])
    if governance and ctx.get("office_n") not in ACADEMIC_GOVERNANCE_OFFICES:
        return Decision(DENY, "Only Dean Academics, HOD, Academic Coordinator, or Programme Coordinator may access academic governance", "Not Allowed"), "view"
    rbac = rbac_for(ctx["office_n"], o["level"], verb)
    # Front Office cleanup is enforced server-side. Hiding its sidebar alone
    # must never leave shared domain APIs reachable with a copied URL/token.
    if ctx["office_n"] == 35 and module not in modules_for_office(35):
        return Decision(DENY, f"{module} is not available to Front Office", rbac), verb
    # Office-level reservation of sensitive actions (Document §9 invariants, §10).
    if action != "view" and not action_allowed_for_office(module, action, ctx["office_n"]):
        return Decision(DENY, f"This office is not authorized to perform '{action}' in {module}", rbac), verb
    approval_limit = None
    escalate_to = None
    if amount is not None and (module, action) in MONETARY:
        proc, esc = MONETARY[(module, action)]
        escalate_to = esc
        scope_level = ctx.get("scope_level", "individual")
        if proc:
            approval_limit = approval_limit_for(scope_level, proc)
    dec = authorize(ctx=ctx, action=verb, resource=module, rbac_authority=rbac,
                    amount=amount, approval_limit=approval_limit,
                    active_delegation=active_delegation_for(s, ctx["sub"]),
                    target_scope_level=ctx.get("scope_level", "individual"),
                    escalate_to=escalate_to)
    return dec, verb


def can(s, ctx, module: str, action: str) -> bool:
    if is_operational_superadmin(ctx):
        return True
    verb = MODULE_ACTIONS.get(module, {}).get(action, "view")
    o = office(ctx["office_n"])
    if ctx["office_n"] == 35 and module not in modules_for_office(35):
        return False
    if action != "view" and not action_allowed_for_office(module, action, ctx["office_n"]):
        return False
    return rbac_for(ctx["office_n"], o["level"], verb) not in ("Not Allowed",)


def require(dec):
    if dec.outcome not in ("ALLOW", "ESCALATE"):
        raise HTTPException(403, dec.reason)


def require_tenant(row, ctx, label="record"):
    if not row or getattr(row, "tenant_id", None) != ctx.get("tenant_id", TENANT):
           raise HTTPException(404, f"{label} not found")
    return row


class DeanScopeAssignmentIn(BaseModel):
    dean_user_id: str
    school_id: str = ""
    dept_id: str = ""
    program_id: str = ""
    section_id: str = ""
    effective_from: datetime | None = None
    effective_to: datetime | None = None


class HODAppointmentIn(BaseModel):
    department_id: str
    staff_id: str
    rationale: str = Field(min_length=10, max_length=1000)
    effective_from: datetime | None = None


class HODAppointmentDecisionIn(BaseModel):
    expected_status_version: int = Field(ge=1)
    reason: str = Field(default="", max_length=1000)


def _hod_appointment_payload(s, row):
    dept, staff = s.get(D.Department, row.department_id), s.get(D.StaffMember, row.staff_id)
    return {"id": row.id, "department_id": row.department_id, "department": dept.name if dept else "", "staff_id": row.staff_id, "staff": staff.name if staff else "", "status": row.status, "rationale": row.rationale, "effective_from": row.effective_from.isoformat() if row.effective_from else None, "status_version": row.status_version, "decision_reason": row.decision_reason or ""}


def _dean_scope_payload(row):
    return {
        "id": row.id, "dean_user_id": row.dean_user_id, "school_id": row.school_id,
        "dept_id": row.dept_id, "program_id": row.program_id, "section_id": row.section_id,
        "active": row.active, "effective_from": row.effective_from.isoformat() if row.effective_from else None,
        "effective_to": row.effective_to.isoformat() if row.effective_to else None,
    }


def _validate_dean_scope(s, ctx, body: DeanScopeAssignmentIn):
    dean = s.get(User, body.dean_user_id)
    if not dean or dean.tenant_id != ctx["tenant_id"] or dean.office_n != 6:
        raise HTTPException(422, "dean_user_id must identify an active Dean Academics user in this tenant")
    school = s.get(D.School, body.school_id) if body.school_id else None
    dept = s.get(D.Department, body.dept_id) if body.dept_id else None
    program = s.get(D.Program, body.program_id) if body.program_id else None
    section = s.get(D.Section, body.section_id) if body.section_id else None
    for label, row in (("school", school), ("department", dept), ("program", program), ("section", section)):
        if (getattr(body, f"{label}_id", "") if label != "department" else body.dept_id) and (not row or row.tenant_id != ctx["tenant_id"]):
            raise HTTPException(422, f"{label} is not in this tenant")
    if dept and school and dept.school_id and dept.school_id != school.id:
        raise HTTPException(422, "Department is not in the selected school")
    if program and dept and program.dept_id != dept.id:
        raise HTTPException(422, "Program is not in the selected department")
    if section and dept and section.dept_id != dept.id:
        raise HTTPException(422, "Section is not in the selected department")
    if section and program:
        course = s.get(D.Course, section.course_id)
        if not course or course.program_id != program.id:
            raise HTTPException(422, "Section is not in the selected program")
    if body.effective_to and body.effective_from and body.effective_to < body.effective_from:
        raise HTTPException(422, "effective_to cannot precede effective_from")


@router.get("/academics/dean-scope-assignments")
def list_dean_scope_assignments(ctx=Depends(auth), s=Depends(db)):
    if ctx["office_n"] not in {6, 28}:
        raise HTTPException(403, "Only Dean Academics or System Administration may view Dean scope assignments")
    query = s.query(D.DeanScopeAssignment).filter(D.DeanScopeAssignment.tenant_id == ctx["tenant_id"])
    if ctx["office_n"] == 6:
        query = query.filter(D.DeanScopeAssignment.dean_user_id == ctx["sub"])
    rows = query.order_by(D.DeanScopeAssignment.created_at.desc()).all()
    result = {"assignments": [_dean_scope_payload(row) for row in rows]}
    if ctx["office_n"] == 28:
        schools = s.query(D.School).filter(D.School.tenant_id == ctx["tenant_id"], D.School.status == "active").order_by(D.School.name).all()
        departments = s.query(D.Department).filter(D.Department.tenant_id == ctx["tenant_id"]).order_by(D.Department.name).all()
        programmes = s.query(D.Program).filter(D.Program.tenant_id == ctx["tenant_id"]).order_by(D.Program.name).all()
        sections = s.query(D.Section).filter(D.Section.tenant_id == ctx["tenant_id"]).order_by(D.Section.section_code).all()
        deans = s.query(User).filter(User.tenant_id == ctx["tenant_id"], User.office_n == 6, User.status == "active").order_by(User.username).all()
        result["form_options"] = {
            "deans": [{"id": u.id, "username": u.username, "role": u.role} for u in deans],
            "schools": [{"id": x.id, "code": x.code, "name": x.name} for x in schools],
            "departments": [{"id": x.id, "code": x.code, "name": x.name, "school_id": x.school_id or ""} for x in departments],
            "programmes": [{"id": x.id, "code": x.code, "name": x.name, "department_id": x.dept_id, "school_id": x.school_id or ""} for x in programmes],
            "sections": [{"id": x.id, "code": x.section_code, "department_id": x.dept_id or ""} for x in sections],
        }
    return result


@router.post("/academics/dean-scope-assignments")
def create_dean_scope_assignment(body: DeanScopeAssignmentIn, ctx=Depends(auth), s=Depends(db)):
    if ctx["office_n"] != 28:
        raise HTTPException(403, "Only System Administration may assign Dean academic scope")
    _validate_dean_scope(s, ctx, body)
    now = datetime.utcnow()
    row = D.DeanScopeAssignment(
        id=uid(), tenant_id=ctx["tenant_id"], dean_user_id=body.dean_user_id,
        school_id=body.school_id or None, dept_id=body.dept_id or None,
        program_id=body.program_id or None, section_id=body.section_id or None,
        active=True, effective_from=body.effective_from or now, effective_to=body.effective_to,
        created_by=ctx["sub"], created_at=now, updated_at=now,
    )
    s.add(row)
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "academic.dean_scope.assign",
                f"dean_scope_assignment:{row.id}", "", "active", json.dumps(_dean_scope_payload(row)), commit=False)
    s.commit()
    return {"assignment": _dean_scope_payload(row)}


@router.get("/admin/academic-appointments")
def academic_appointments(ctx=Depends(auth), s=Depends(db)):
    if ctx["office_n"] not in {4, 28, 6}: raise HTTPException(403, "Academic appointment access is restricted")
    rows = s.query(D.DepartmentHODAppointment).filter(D.DepartmentHODAppointment.tenant_id == ctx["tenant_id"]).order_by(D.DepartmentHODAppointment.created_at.desc()).all()
    if ctx["office_n"] == 6:
        allowed = {d.id for d in scoped_academic_query(s, D.Department, ctx).all()}; rows = [r for r in rows if r.department_id in allowed]
    result = {"appointments": [_hod_appointment_payload(s, r) for r in rows]}
    if ctx["office_n"] in {6, 28}:
        department_query = s.query(D.Department).filter(
            D.Department.tenant_id == ctx["tenant_id"],
            D.Department.status != "archived",
        )
        if ctx["office_n"] == 6:
            department_query = department_query.filter(D.Department.id.in_(allowed)) if allowed else department_query.filter(false())
        result["departments"] = [{"id": d.id, "code": d.code, "name": d.name, "school_id": d.school_id or "", "hod_person_id": d.hod_person_id or ""} for d in department_query.order_by(D.Department.name).all()]
        candidate_query = s.query(D.StaffMember).filter(
            D.StaffMember.tenant_id == ctx["tenant_id"], D.StaffMember.status == "active",
            D.StaffMember.user_id.isnot(None),
        )
        candidate_query = candidate_query.filter(D.StaffMember.office_n.in_({10, 11, 12, 13, 14}))
        if ctx["office_n"] == 6:
            candidate_query = candidate_query.filter(or_(D.StaffMember.dept_id.in_(allowed), D.StaffMember.dept_id.is_(None), D.StaffMember.dept_id == ""))
        departments = {d.id: d for d in department_query.all()}
        result["candidates"] = [{"id": f.id, "name": f.name, "designation": f.designation or "", "department_id": f.dept_id or "", "department": departments[f.dept_id].name if f.dept_id in departments else "Unassigned"} for f in candidate_query.order_by(D.StaffMember.name).all()]
    return result


@router.post("/academics/hod-appointments")
def request_hod_appointment(body: HODAppointmentIn, ctx=Depends(auth), s=Depends(db)):
    if ctx["office_n"] not in {6, 28}: raise HTTPException(403, "Only Dean Academics or System Administration can submit a HOD appointment")
    dept, staff = require_tenant(s.get(D.Department, body.department_id), ctx, "Department"), require_tenant(s.get(D.StaffMember, body.staff_id), ctx, "Staff member")
    if dept.status == "archived": raise HTTPException(409, "Archived departments cannot receive appointments")
    if ctx["office_n"] == 6 and not scoped_academic_query(s, D.Department, ctx).filter(D.Department.id == dept.id).first():
        raise HTTPException(403, "The department is outside the Dean's assigned scope")
    user = s.get(User, staff.user_id)
    if not user or user.tenant_id != ctx["tenant_id"] or user.status != "active": raise HTTPException(422, "The proposed HOD needs an active application identity")
    if staff.office_n not in {10, 11, 12, 13, 14} and "professor" not in (staff.designation or "").lower():
        raise HTTPException(422, "Only an eligible teaching faculty member can be appointed as HOD")
    if staff.status != "active": raise HTTPException(422, "The proposed HOD must be active")
    if ctx["office_n"] == 6 and staff.dept_id and not scoped_academic_query(s, D.Department, ctx).filter(D.Department.id == staff.dept_id).first():
        raise HTTPException(403, "The faculty member is outside the Dean's assigned scope")
    if s.query(D.Department).filter(D.Department.tenant_id == ctx["tenant_id"], D.Department.hod_person_id == staff.id, D.Department.id != dept.id).first():
        raise HTTPException(409, "The faculty member already heads another department; release that HOD assignment first")
    if dept.hod_person_id and dept.hod_person_id != staff.id:
        raise HTTPException(409, "This department already has a HOD; use a replacement appointment workflow")
    if s.query(D.DepartmentHODAppointment).filter(D.DepartmentHODAppointment.tenant_id == ctx["tenant_id"], D.DepartmentHODAppointment.department_id == dept.id, D.DepartmentHODAppointment.status == "SUBMITTED").first(): raise HTTPException(409, "This department already has a HOD appointment awaiting Principal decision")
    row = D.DepartmentHODAppointment(id=uid(), tenant_id=ctx["tenant_id"], department_id=dept.id, staff_id=staff.id, requested_by=ctx["sub"], rationale=body.rationale.strip(), effective_from=body.effective_from or datetime.utcnow()); s.add(row)
    principal=s.query(User).filter(User.tenant_id == ctx["tenant_id"], User.office_n == 4, User.status == "active").first()
    if principal: notify(s, principal.id, "HOD appointment awaiting decision", f"{staff.name} is proposed as HOD for {dept.name}.", "action")
    write_audit(s, ctx["sub"], actor_name(s,ctx), ctx["office_n"], "academics.hod_appointment.submit", f"hod_appointment:{row.id}", "", "SUBMITTED", row.rationale, commit=False); s.commit(); return {"appointment": _hod_appointment_payload(s,row)}


@router.post("/academics/hod-appointments/{appointment_id}/decision/{decision}")
def decide_hod_appointment(appointment_id: str, decision: str, body: HODAppointmentDecisionIn, ctx=Depends(auth), s=Depends(db)):
    if ctx["office_n"] != 4: raise HTTPException(403, "Only the Principal may decide a HOD appointment")
    row = require_tenant(s.get(D.DepartmentHODAppointment, appointment_id), ctx, "HOD appointment"); action = decision.lower()
    if action not in {"approve", "return", "reject"}: raise HTTPException(422, "Unsupported appointment decision")
    if row.status != "SUBMITTED" or row.status_version != body.expected_status_version: raise HTTPException(409, "Appointment changed or is no longer awaiting decision")
    if action != "approve" and not body.reason.strip(): raise HTTPException(422, "A return or rejection reason is required")
    previous=row.status; row.status={"approve":"APPROVED", "return":"RETURNED", "reject":"REJECTED"}[action]; row.status_version+=1; row.decided_by=ctx["sub"]; row.decided_at=datetime.utcnow(); row.decision_reason=body.reason.strip(); row.updated_at=datetime.utcnow(); dept,staff=s.get(D.Department,row.department_id),s.get(D.StaffMember,row.staff_id)
    if action == "approve":
        if s.query(D.Department).filter(D.Department.tenant_id == ctx["tenant_id"], D.Department.hod_person_id == staff.id, D.Department.id != dept.id).first():
            raise HTTPException(409, "The faculty member already heads another department; release that HOD assignment first")
        if staff.status != "active": raise HTTPException(422, "The proposed HOD must be active")
        if dept.hod_person_id and dept.hod_person_id != staff.id: raise HTTPException(409, "Department already has a HOD; submit a replacement appointment instead")
        staff.dept_id=dept.id; staff.school_id=dept.school_id; staff.office_n=10; dept.hod_person_id=staff.id; user=s.get(User,staff.user_id); user.office_n=10; user.role="Head of Department"; user.scope_level="department"; user.scope_ref=dept.id; notify(s,user.id,"HOD appointment approved",f"You are now the HOD for {dept.name}.","action")
    write_audit(s, ctx["sub"], actor_name(s,ctx), ctx["office_n"], "academics.hod_appointment.decision", f"hod_appointment:{row.id}", previous, row.status, row.decision_reason, commit=False); s.commit(); return {"appointment": _hod_appointment_payload(s,row)}


def prevent_self_approval(proposal, ctx):
    if proposal.submitted_by == ctx.get("sub"):
        raise HTTPException(403, "Proposal submitter cannot approve or reject their own proposal")


def claim_proposal_transition(s, proposal, expected_version, valid_states):
    updated = (s.query(D.AcademicProposal)
               .filter(D.AcademicProposal.id == proposal.id,
                       D.AcademicProposal.status_version == expected_version,
                       D.AcademicProposal.state.in_(valid_states))
               .update({D.AcademicProposal.status_version: D.AcademicProposal.status_version + 1},
                       synchronize_session=False))
    if updated != 1:
        raise HTTPException(409, "Proposal changed or is no longer awaiting this transition")
    s.refresh(proposal)


def actor_name(s, ctx):
    u = s.query(User).get(ctx["sub"])
    if not u:
        return ctx["sub"]
    p = s.query(Person).get(u.person_id)
    return p.name if p else u.username


def _staff_profile(s, ctx):
    return s.query(D.StaffMember).filter(D.StaffMember.user_id == ctx["sub"]).first()


def _faculty_or_403(s, ctx):
    staff = _staff_profile(s, ctx)
    if not staff or ctx["office_n"] not in {11, 12, 13, 14}:
        raise HTTPException(403, "Teaching faculty access required")
    return staff


def _session_or_404(s, session_id):
    session = s.query(D.ClassSession).get(session_id)
    if not session:
        raise HTTPException(404, "Class session not found")
    return session


def _checkin_window_open(session, now):
    # Demo walkthroughs can run an assigned session outside its scheduled hour.
    # Both check-in and attendance saving must apply the same demo policy.
    from database import demo_data_enabled
    if demo_data_enabled():
        return True

    if not session.scheduled_start or not session.scheduled_end:
        return True
    return session.scheduled_start - timedelta(minutes=30) <= now <= session.scheduled_end + timedelta(minutes=30)


def _section_or_404(s, section_id: str):
    row = s.query(D.Section).get(section_id)
    if not row:
        raise HTTPException(404, "Section not found")
    return row


def _section_course_payloads(s):
    return {c.id: c for c in s.query(D.Course).all()}


def _section_faculty_names(s):
    return {f.id: f.name for f in s.query(D.StaffMember).all()}


def _can_manage_section_for_timetable(s, ctx, section):
    if is_operational_superadmin(ctx):
        return True
    if ctx["office_n"] == 6:
        try:
            authorize_object(ctx, s, section, "edit")
            return True
        except HTTPException:
            return False
    if ctx["office_n"] in {17, 43}:
        actor_dept = actor_department_id(s, ctx)
        return bool(actor_dept and actor_dept == section.dept_id)
    staff = _staff_profile(s, ctx)
    return False


def _can_manage_section_for_tasks(s, ctx, section):
    staff = _staff_profile(s, ctx)
    if ctx["office_n"] in {11, 12, 13, 14}:
           return bool(staff and section.faculty_person_id == staff.id)
    if ctx["office_n"] in {10, 17}:
        return bool(staff and staff.dept_id == section.dept_id)
    return ctx["office_n"] == 6


def _can_manage_section_for_assessments(s, ctx, section):
    if is_operational_superadmin(ctx):
        return bool(section and section.tenant_id == ctx.get('tenant_id'))
    staff = _staff_profile(s, ctx)
    if ctx["office_n"] == 16:
        return True
    if ctx["office_n"] in {11, 12, 13, 14}:
           return bool(staff and section.faculty_person_id == staff.id)
    return bool(ctx["office_n"] in {10, 17} and staff and staff.dept_id == section.dept_id)


def _format_time_label(start_time: str, end_time: str) -> str:
    return f"{start_time} - {end_time}"


# --------------------------------------------------------------------------- #
#  Capabilities: what modules + actions this session has                       #
# --------------------------------------------------------------------------- #
@router.get("/workspace")
def workspace(ctx=Depends(auth), s=Depends(db)):
    """Modules + per-module allowed actions for the signed-in office/role."""
    o = office(ctx["office_n"])
    mods = []
    from tenancy_context import database_id
    user = s.get(User, ctx["sub"])
    is_superadmin = (ctx["office_n"] == 28 and user and user.role == SUPER_ADMIN_ROLE
                     and database_id.get() is None)
    operational_superadmin = is_operational_superadmin(ctx)
    if is_superadmin:
        mods.extend([
            {"key": "campus_groups", "label": "Campus & Colleges", "icon": "Office", "group": "Institute Management", "actions": {"view": True, "create": True}},
            {"key": "institutes", "label": "Institutes", "icon": "Office", "group": "Institute Management", "actions": {"view": True, "create": True}},
            {"key": "institute_departments", "label": "Departments", "icon": "Office", "group": "Institute Management", "actions": {"view": True, "create": True}},
            {"key": "institute_add_employee", "label": "Add Employee", "icon": "Office", "group": "Institute Management", "actions": {"view": True, "create": True}},
            {"key": "institute_employees", "label": "Employees", "icon": "Office", "group": "Institute Management", "actions": {"view": True, "create": True}},
        ])
    if ctx.get('office_n') == 3:
        mods.append({'key': 'campus_groups', 'label': 'Campus & Colleges', 'icon': 'Office', 'group': 'Workspace', 'actions': {'view': True}})
    if operational_superadmin:
        # Combine the workspaces of all institution roles. The Super Admin
        # deliberately receives this list only after choosing one institute.
        keys = []
        for office_n in list(range(1, 36)) + [39, 40, 44]:
            for key in modules_for_office(office_n):
                if key not in keys:
                    keys.append(key)
    else:
        keys = [] if is_superadmin else modules_for_office(ctx["office_n"])
    for key in keys:
        meta = module_meta(key)
        actions = {}
        for act in MODULE_ACTIONS.get(key, {}):
            actions[act] = True if operational_superadmin else can(s, ctx, key, act)
        mods.append({**meta, "actions": actions})
    staff = s.query(D.StaffMember).filter(D.StaffMember.user_id == ctx["sub"]).first()
    if staff and staff.status == "active":
        payroll = (
            s.query(D.PayrollEmployee)
            .filter(D.PayrollEmployee.staff_member_id == staff.id, D.PayrollEmployee.status == "active")
            .first()
        )
        if ctx["office_n"] not in {31, 35} and payroll and not any(item["key"] == "my_payroll" for item in mods):
            mods.append({
                "key": "my_payroll",
                "label": "My Payroll",
                "icon": "Pay",
                "group": "Self Service",
                "actions": {"view": True},
            })
    return {"office_n": ctx["office_n"], "office": o.get("name"),
            "level": o.get("level"), "scope_level": ctx.get("scope_level"),
            "modules": mods}


# --------------------------------------------------------------------------- #
#  Overview / analytics counters                                              #
# --------------------------------------------------------------------------- #
@router.get("/overview")
def overview(ctx=Depends(auth), s=Depends(db)):
    if ctx["office_n"] == 35:
           raise HTTPException(403, "The generic institutional overview is not available to Front Office.")
    if ctx.get("office_n") == 3:
        # Campus Head overview is intentionally a separate, fail-closed branch.
        # The generic institutional counters below are never safe to reuse for
        # a campus executive.
        require(gate(s, ctx, "analytics", "view")[0])
        campus_scope = _campus_head_scope(s, ctx)
        tenant_id = ctx["tenant_id"]
        departments = (s.query(D.Department)
                       .filter(D.Department.tenant_id == tenant_id,
                               D.Department.campus == campus_scope.name)
                       .order_by(D.Department.code).all())
        department_ids = [department.id for department in departments]
        student_counts = (dict(s.query(D.Student.dept_id, func.count(D.Student.id))
                               .filter(D.Student.tenant_id == tenant_id,
                                       D.Student.campus_scope_id == campus_scope.id,
                                       D.Student.dept_id.in_(department_ids))
                               .group_by(D.Student.dept_id).all()) if department_ids else {})
        program_counts = (dict(s.query(D.Program.dept_id, func.count(D.Program.id))
                               .filter(D.Program.tenant_id == tenant_id,
                                       D.Program.dept_id.in_(department_ids))
                               .group_by(D.Program.dept_id).all()) if department_ids else {})
        department_programs = [{
            "id": department.id, "code": department.code or "", "name": department.name or "",
            "students": int(student_counts.get(department.id, 0)),
            "programs": int(program_counts.get(department.id, 0)),
        } for department in departments]
        total_students = sum(row["students"] for row in department_programs)
        # Courses and sections are safely department-bound. Other institutional
        # aggregates have no trustworthy campus ownership in this schema, so
        # they are explicitly unavailable rather than presented as zeros.
        courses, sections = None, None
        return {"stats": {
            "students": total_students, "faculty": None, "courses": courses, "sections": sections,
            "applications": None, "fees_due": None, "books": None, "projects": None,
            "open_complaints": None, "pending_leave": None, "placement_offers": None,
        }, "dept_distribution": {row["code"]: row["students"] for row in department_programs},
            "department_programs": department_programs,
            "program_mix": {row["code"]: row["programs"] for row in department_programs},
            "campus_scope_id": campus_scope.id, "data_status": "partial"}
    # Keep the dashboard fully live while reducing WAN latency. The former
    # version issued more than a dozen sequential aggregate queries (and
    # counted students twice); remote PostgreSQL round trips dominated load
    # time. All headline counters now arrive in one statement, followed by one
    # grouped statement for the chart.
    tenant_id = ctx["tenant_id"]
    real_student = and_(D.Student.tenant_id == tenant_id, D.Student.roll_no.notlike("DEMO-%"))
    stats_row = s.execute(select(
        select(func.count(D.Student.id)).where(real_student).scalar_subquery().label("students"),
        select(func.count(D.Student.id)).where(real_student, D.Student.status == "provisional").scalar_subquery().label("provisional_students"),
        select(func.count(D.Student.id)).where(real_student, D.Student.status == "active").scalar_subquery().label("active_students"),
        select(func.count(D.StaffMember.id)).where(D.StaffMember.tenant_id == tenant_id).scalar_subquery().label("faculty"),
        select(func.count(D.Course.id)).where(D.Course.tenant_id == tenant_id).scalar_subquery().label("courses"),
        select(func.count(D.Section.id)).where(D.Section.tenant_id == tenant_id).scalar_subquery().label("sections"),
        select(func.count(D.Application.id)).where(D.Application.tenant_id == tenant_id, D.Application.status.in_(["submitted", "verified"])).scalar_subquery().label("applications"),
        select(func.coalesce(func.sum(D.FeeInvoice.amount - D.FeeInvoice.paid), 0)).where(D.FeeInvoice.tenant_id == tenant_id, D.FeeInvoice.status != "paid").scalar_subquery().label("fees_due"),
        select(func.count(D.Book.id)).where(D.Book.tenant_id == tenant_id).scalar_subquery().label("books"),
        select(func.count(D.ResearchProject.id)).where(D.ResearchProject.tenant_id == tenant_id, D.ResearchProject.status == "ongoing").scalar_subquery().label("projects"),
        select(func.count(D.Complaint.id)).where(D.Complaint.tenant_id == tenant_id, D.Complaint.status != "resolved").scalar_subquery().label("open_complaints"),
        select(func.count(D.LeaveRequest.id)).where(D.LeaveRequest.tenant_id == tenant_id, D.LeaveRequest.status == "pending").scalar_subquery().label("pending_leave"),
        select(func.coalesce(func.sum(D.PlacementDrive.offers), 0)).where(D.PlacementDrive.tenant_id == tenant_id).scalar_subquery().label("placement_offers"),
    )).mappings().one()
    stats = {key: (float(value) if key == "fees_due" and value is not None else int(value or 0)) for key, value in stats_row.items()}
    department_rows = s.execute(
        select(D.Department.code, func.count(D.Student.id))
        .join(D.Student, D.Student.dept_id == D.Department.id)
        .where(D.Student.tenant_id == tenant_id, D.Student.roll_no.notlike("DEMO-%"))
        .group_by(D.Department.code)
    ).all()
    dept_counts = {code: int(count) for code, count in department_rows}
    return {"stats": stats, "dept_distribution": dept_counts}


@router.get("/overview/principal")
def principal_overview(academic_year: str = "", student_semester: str = "", ctx=Depends(auth), s=Depends(db)):
    """Branch-leadership dashboard aggregates, calculated only from domain records."""
    require(gate(s, ctx, "analytics", "view")[0])
    if ctx.get("office_n") != 4 or ctx.get("scope_level") != "campus" or not ctx.get("scope_ref"):
        raise HTTPException(403, "Principal campus scope is required")
    tenant_id = ctx["tenant_id"]
    campus = ctx["scope_ref"]
    terms = [row[0] for row in s.query(D.AcademicCalendarEntry.term).filter(D.AcademicCalendarEntry.tenant_id == tenant_id).distinct().all() if row[0]]
    def academic_year_for(term):
        try:
            y = int(str(term)[:4])
            return f"{y - 1 if str(term).lower().endswith('even') else y}-{str((y if str(term).lower().endswith('even') else y + 1))[-2:]}"
        except (TypeError, ValueError): return ""
    years = sorted(set(filter(None, (academic_year_for(t) for t in terms))), reverse=True)
    selected_year = academic_year if academic_year in years else (years[0] if years else "")
    # Class-allocated applicants are provisional students until Finance clears fees.
    student_query = _student_scope(
        _real_students(s.query(D.Student).filter(D.Student.status.in_(["active", "provisional"]))), ctx
    )
    try:
        selected_student_semester = int(student_semester) if student_semester else 0
    except (TypeError, ValueError):
        selected_student_semester = 0
    selected_student_semester = selected_student_semester if selected_student_semester in range(1, 9) else 0
    if selected_student_semester: student_query = student_query.filter(D.Student.semester == selected_student_semester)
    # Keep the executive view aggregate-only.  Loading every student and every
    # attendance record made this endpoint grow linearly with the campus.
    student_ids = student_query.with_entities(D.Student.id).subquery()
    student_count, avg_cgpa_raw, passing, distinction, first, second, others, at_risk, backlogs = (
        student_query.with_entities(
            func.count(D.Student.id), func.coalesce(func.avg(D.Student.cgpa), 0),
            func.coalesce(func.sum(case((D.Student.cgpa >= 4.5, 1), else_=0)), 0),
            func.coalesce(func.sum(case((D.Student.cgpa >= 7.5, 1), else_=0)), 0),
            func.coalesce(func.sum(case((and_(D.Student.cgpa >= 6, D.Student.cgpa < 7.5), 1), else_=0)), 0),
            func.coalesce(func.sum(case((and_(D.Student.cgpa >= 4.5, D.Student.cgpa < 6), 1), else_=0)), 0),
            func.coalesce(func.sum(case((D.Student.cgpa < 4.5, 1), else_=0)), 0),
            func.coalesce(func.sum(case((D.Student.cgpa < 6, 1), else_=0)), 0),
            func.coalesce(func.sum(case((D.Student.cgpa < 4.5, 1), else_=0)), 0),
        ).one()
    )
    attendance_query = s.query(D.AttendanceRecord).filter(
        D.AttendanceRecord.tenant_id == tenant_id,
        D.AttendanceRecord.student_id.in_(select(student_ids.c.id)),
    )
    today = date.today()
    today_total, today_present = attendance_query.filter(D.AttendanceRecord.on_date == today).with_entities(
        func.count(D.AttendanceRecord.id),
        func.coalesce(func.sum(case((D.AttendanceRecord.present == True, 1), else_=0)), 0),
    ).one()
    attendance_pct = round(100 * today_present / today_total, 1) if today_total else None
    # Monthly points use actual recorded attendance; no synthetic graph values.
    trend = []
    month_cursor = today.replace(day=1)
    months = []
    for _ in range(6):
        months.append(month_cursor)
        month_cursor = (month_cursor - timedelta(days=1)).replace(day=1)
    months.reverse()
    for month in months:
        next_month = (month.replace(day=28) + timedelta(days=4)).replace(day=1)
        total, present = attendance_query.filter(D.AttendanceRecord.on_date >= month, D.AttendanceRecord.on_date < next_month).with_entities(
            func.count(D.AttendanceRecord.id), func.coalesce(func.sum(case((D.AttendanceRecord.present == True, 1), else_=0)), 0),
        ).one()
        trend.append({"label": month.strftime("%b"), "value": round(100 * present / total, 1) if total else None})
    avg_cgpa = round(float(avg_cgpa_raw or 0), 2)
    pass_rate = round(100 * passing / student_count, 1) if student_count else None
    bands = {"distinction": distinction, "first": first, "second": second, "others": others}
    # WorkflowInstance predates campus_scope_id in the target schema. Restrict
    # the dashboard to this tenant's Principal-owned campus workflows instead
    # of querying unrelated offices or global workflow records.
    workflow_query = s.query(WorkflowInstance).filter(
        WorkflowInstance.tenant_id == tenant_id,
        WorkflowInstance.office_n == ctx["office_n"],
        WorkflowInstance.scope_level == "campus",
        WorkflowInstance.state.in_(["submitted", "under_review", "reviewed", "escalated"]),
    )
    pending_workflows = workflow_query.order_by(desc(WorkflowInstance.updated_at)).limit(5).all()
    workflow_count = workflow_query.order_by(None).count()
    section_ids = s.query(D.Section.id).filter(D.Section.tenant_id == tenant_id).subquery()
    section_count = s.query(func.count()).select_from(section_ids).scalar() or 0
    assessment_ids = s.query(D.Assessment.id).filter(D.Assessment.tenant_id == tenant_id, D.Assessment.section_id.in_(select(section_ids.c.id))).subquery()
    assessments = s.query(func.count()).select_from(assessment_ids).scalar() or 0
    marks = s.query(D.Mark).filter(D.Mark.tenant_id == tenant_id, D.Mark.assessment_id.in_(select(assessment_ids.c.id))).count()
    asset_maintenance = s.query(D.Asset).filter(D.Asset.tenant_id == tenant_id, D.Asset.status == "maintenance").count()
    faculty_count = s.query(D.StaffMember).filter(D.StaffMember.tenant_id == tenant_id, D.StaffMember.campus == campus, D.StaffMember.status == "active").count()
    notifications = s.query(Notification).filter(Notification.tenant_id == tenant_id, Notification.user_id == ctx["sub"]).order_by(desc(Notification.created_at)).limit(6).all()
    return {
        "filters": {"academic_years": years, "selected_year": selected_year, "selected_student_semester": selected_student_semester, "student_semesters": list(range(1, 9))},
        "kpis": {"students": student_count, "faculty": faculty_count, "attendance": attendance_pct, "decisions": workflow_count, "risk_students": at_risk, "critical_alerts": sum(1 for n in notifications if n.severity == "critical")},
        "attendance": {"today": attendance_pct, "today_records": today_total, "trend": trend},
        "performance": {"average_cgpa": avg_cgpa, "pass_rate": pass_rate, "bands": bands, "at_risk": at_risk, "backlogs": backlogs},
        "examinations": {"sections": section_count, "assessments": assessments, "marks_submitted": marks,
                         "pending_moderation": s.query(D.ResultSheet).filter(
                             D.ResultSheet.tenant_id == tenant_id,
                             D.ResultSheet.section_id.in_(select(section_ids.c.id)),
                             D.ResultSheet.status != "published",
                         ).count()},
        "welfare": {"at_risk": at_risk, "grievances": None, "discipline": None, "critical": None},
        # Procurement and asset-request records are not modelled yet.  Return
        # an explicit unavailable value rather than presenting a fabricated 0.
        "operations": {"maintenance": asset_maintenance, "procurement": None, "asset_requests": None, "facilities": asset_maintenance},
        "workflows": [{"id": w.id, "title": w.title, "label": w.process_key.replace('_', ' ').title(), "state": w.state, "initiator": w.initiator_name or "Request"} for w in pending_workflows[:5]],
        "notifications": [{"id": n.id, "title": n.title, "severity": n.severity, "created_at": n.created_at.isoformat()} for n in notifications],
    }


def _month_start(d: date) -> date:
    return d.replace(day=1)


def _month_end(d: date) -> date:
    if d.month == 12:
        return date(d.year + 1, 1, 1) - timedelta(days=1)
    return date(d.year, d.month + 1, 1) - timedelta(days=1)


def _previous_month(d: date) -> date:
    return _month_start(d) - timedelta(days=1)


def _fmt_range(start: date, end: date) -> str:
    return f"{start.strftime('%d %b %Y')} - {end.strftime('%d %b %Y')}"


def _month_label(d: date) -> str:
    return d.strftime("%B %Y")


def _period_delta(current: int, previous: int) -> dict:
    delta = current - previous
    return {
        "change": abs(delta),
        "direction": "up" if delta >= 0 else "down",
    }


def _percent_delta(current: float, previous: float) -> dict:
    if not previous:
        return {"delta_pct": 0.0, "direction": "up"}
    delta = ((current - previous) / previous) * 100
    return {
        "delta_pct": round(abs(delta), 1),
        "direction": "up" if delta >= 0 else "down",
    }


@router.get("/overview/chairman")
def chairman_overview(start: str = "", end: str = "", ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "governance", "view")[0])

    available_snapshots = (s.query(D.InstitutionSnapshot)
                           .order_by(D.InstitutionSnapshot.snapshot_month.desc()).all())
    latest_snapshot = available_snapshots[0] if available_snapshots else None
    selected_start = date.fromisoformat(start) if start else (
        latest_snapshot.snapshot_month if latest_snapshot else _month_start(date.today())
    )
    selected_start = _month_start(selected_start)
    selected_end = date.fromisoformat(end) if end else _month_end(selected_start)
    previous_start = _month_start(_previous_month(selected_start))
    previous_end = _month_end(previous_start)

    snapshot = (s.query(D.InstitutionSnapshot)
                .filter(D.InstitutionSnapshot.snapshot_month == selected_start).first())
    previous_snapshot = (s.query(D.InstitutionSnapshot)
                         .filter(D.InstitutionSnapshot.snapshot_month == previous_start).first())

    current_outstanding = snapshot.outstanding_fees if snapshot else 0
    previous_outstanding = previous_snapshot.outstanding_fees if previous_snapshot else 0
    outstanding_delta = round(
        ((current_outstanding - previous_outstanding) / previous_outstanding) * 100, 1
    ) if previous_outstanding else 0

    acc_total = (s.query(D.Accreditation)
                 .filter(D.Accreditation.status == "active",
                         D.Accreditation.awarded_on <= selected_end).count())
    acc_current = (s.query(D.Accreditation)
                   .filter(D.Accreditation.awarded_on >= selected_start,
                           D.Accreditation.awarded_on <= selected_end).count())
    acc_previous = (s.query(D.Accreditation)
                    .filter(D.Accreditation.awarded_on >= previous_start,
                            D.Accreditation.awarded_on <= previous_end).count())

    partner_total = (s.query(D.Partner)
                     .filter(D.Partner.status == "active",
                             D.Partner.started_on <= selected_end).count())
    partner_current = (s.query(D.Partner)
                       .filter(D.Partner.started_on >= selected_start,
                               D.Partner.started_on <= selected_end).count())
    partner_previous = (s.query(D.Partner)
                        .filter(D.Partner.started_on >= previous_start,
                                D.Partner.started_on <= previous_end).count())

    esc_total = (s.query(WorkflowInstance)
                 .filter(WorkflowInstance.state == "escalated",
                         WorkflowInstance.updated_at <= datetime.combine(selected_end, datetime.max.time()))
                 .count())
    esc_current = (s.query(WorkflowInstance)
                   .filter(WorkflowInstance.state == "escalated",
                           WorkflowInstance.updated_at >= datetime.combine(selected_start, datetime.min.time()),
                           WorkflowInstance.updated_at <= datetime.combine(selected_end, datetime.max.time()))
                   .count())
    esc_previous = (s.query(WorkflowInstance)
                    .filter(WorkflowInstance.state == "escalated",
                            WorkflowInstance.updated_at >= datetime.combine(previous_start, datetime.min.time()),
                            WorkflowInstance.updated_at <= datetime.combine(previous_end, datetime.max.time()))
                    .count())

    institution = {
        "schools": s.query(D.School).filter(D.School.status == "active").count(),
        "departments": s.query(D.Department).count(),
        "programs": s.query(D.Program).count(),
        "campuses": s.query(OrgScope).filter(OrgScope.level == "campus").count(),
        "total_staff": snapshot.total_staff if snapshot else s.query(D.StaffMember).count(),
        "non_teaching_staff": snapshot.non_teaching_staff if snapshot else 0,
        "active_users": snapshot.active_users if snapshot else s.query(User).filter(User.status == "active").count(),
        "system_uptime": snapshot.system_uptime if snapshot else 99.0,
    }

    ytd_start = date(selected_end.year, 1, 1)
    entries = (s.query(D.FinancialEntry)
               .filter(D.FinancialEntry.recorded_on >= ytd_start,
                       D.FinancialEntry.recorded_on <= selected_end).all())
    income_entries = [row for row in entries if row.entry_type == "income"]
    expense_entries = [row for row in entries if row.entry_type == "expense"]
    total_income = sum(row.amount for row in income_entries)
    total_expense = sum(row.amount for row in expense_entries)
    category_order = ["Tuition Fees", "Grants & Funding", "Other Income", "Investments", "Other Sources"]
    category_totals = {name: 0 for name in category_order}
    for row in income_entries:
        category_totals[row.category] = category_totals.get(row.category, 0) + row.amount
    finance_segments = [{
        "name": name,
        "amount": category_totals.get(name, 0),
        "percent": round((category_totals.get(name, 0) / total_income) * 100, 1) if total_income else 0,
    } for name in category_order]

    pending_states = ["submitted", "under_review", "reviewed", "escalated"]
    approval_rows = (s.query(WorkflowInstance.title, func.count(WorkflowInstance.id))
                     .filter(WorkflowInstance.state.in_(pending_states))
                     .group_by(WorkflowInstance.title).all())
    preferred = [
        "Campus Development Plan",
        "Budget Proposals",
        "Policy & Regulation Updates",
        "Partnership & MoUs",
    ]
    approval_map = {title: count for title, count in approval_rows}
    key_approvals = [{
        "title": title,
        "count": approval_map.get(title, 0),
        "status": "Pending",
    } for title in preferred]

    chairman = s.query(User).filter(User.username == "chairman").first()
    alert_rows = []
    if chairman:
        alert_rows = (s.query(Notification)
                      .filter(Notification.user_id == chairman.id)
                      .order_by(Notification.created_at.desc()).limit(4).all())
    alerts = [{
        "title": row.title,
        "body": row.body,
        "severity": row.severity,
        "at": row.created_at.isoformat(),
    } for row in alert_rows]
    if not alerts:
        alerts = [{
            "title": "No active alerts",
            "body": "This executive workspace is currently clear of urgent notifications.",
            "severity": "info",
            "at": datetime.utcnow().isoformat(),
        }]

    ranges = [{
        "start": item.snapshot_month.isoformat(),
        "end": _month_end(item.snapshot_month).isoformat(),
        "label": _fmt_range(item.snapshot_month, _month_end(item.snapshot_month)),
    } for item in available_snapshots]
    if not ranges:
        ranges = [{
            "start": selected_start.isoformat(),
            "end": selected_end.isoformat(),
            "label": _fmt_range(selected_start, selected_end),
        }]

    return {
        "range": {
            "start": selected_start.isoformat(),
            "end": selected_end.isoformat(),
            "label": _fmt_range(selected_start, selected_end),
            "available_ranges": ranges,
        },
        "welcome": {
            "title": "Welcome, Chairman",
            "subtitle": "Real-time overview of the institution group across all campuses and entities.",
        },
        "kpis": {
            "outstanding_fees": {
                "value": current_outstanding,
                "delta": outstanding_delta,
                "direction": "up" if outstanding_delta >= 0 else "down",
                "tone": "positive",
            },
            "accreditations": {
                "value": acc_total,
                **_period_delta(acc_current, acc_previous),
                "tone": "positive",
            },
            "partners": {
                "value": partner_total,
                **_period_delta(partner_current, partner_previous),
                "tone": "positive",
            },
            "escalations": {
                "value": esc_total,
                **_period_delta(esc_current, esc_previous),
                "tone": "negative",
            },
        },
        "institution": institution,
        "financial": {
            "total_income": total_income,
            "total_expense": total_expense,
            "surplus": total_income - total_expense,
            "segments": finance_segments,
        },
        "key_approvals": key_approvals,
        "alerts": alerts,
    }


@router.get("/overview/chairman/outstanding-fees")
def chairman_outstanding_fees(start: str = "", ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "governance", "view")[0])

    available = (s.query(D.OutstandingFeeSnapshot)
                 .order_by(D.OutstandingFeeSnapshot.snapshot_month.desc()).all())
    latest = available[0] if available else None
    selected_start = date.fromisoformat(start) if start else (
        latest.snapshot_month if latest else _month_start(date.today())
    )
    selected_start = _month_start(selected_start)

    current = (s.query(D.OutstandingFeeSnapshot)
               .filter(D.OutstandingFeeSnapshot.snapshot_month == selected_start).first())
    if not current and latest:
        current = latest
        selected_start = latest.snapshot_month
    if not current:
        return {
            "range": {"start": selected_start.isoformat(), "label": _month_label(selected_start)},
            "summary": {
                "total_outstanding": {"value": 0, "delta_pct": 0, "direction": "up"},
                "students_with_dues": {"value": 0, "delta_pct": 0, "direction": "up"},
                "overdue_over_60": {"value": 0, "delta_pct": 0, "direction": "up"},
                "notices_sent": {"value": 0, "delta_pct": 0, "direction": "up"},
            },
            "trend": [],
        }

    previous = (s.query(D.OutstandingFeeSnapshot)
                .filter(D.OutstandingFeeSnapshot.snapshot_month < selected_start)
                .order_by(D.OutstandingFeeSnapshot.snapshot_month.desc()).first())

    trend_rows = (s.query(D.OutstandingFeeSnapshot)
                  .filter(D.OutstandingFeeSnapshot.snapshot_month <= selected_start)
                  .order_by(D.OutstandingFeeSnapshot.snapshot_month.desc()).limit(6).all())
    trend_rows = list(reversed(trend_rows))

    return {
        "range": {
            "start": selected_start.isoformat(),
            "end": _month_end(selected_start).isoformat(),
            "label": _fmt_range(selected_start, _month_end(selected_start)),
        },
        "summary": {
            "total_outstanding": {
                "value": current.outstanding_amount,
                **_percent_delta(current.outstanding_amount, previous.outstanding_amount if previous else 0),
            },
            "students_with_dues": {
                "value": current.students_with_dues,
                **_percent_delta(current.students_with_dues, previous.students_with_dues if previous else 0),
            },
            "overdue_over_60": {
                "value": current.overdue_over_60,
                **_percent_delta(current.overdue_over_60, previous.overdue_over_60 if previous else 0),
            },
            "notices_sent": {
                "value": current.notices_sent,
                **_percent_delta(current.notices_sent, previous.notices_sent if previous else 0),
            },
        },
        "trend": [{
            "label": row.snapshot_month.strftime("%b %Y"),
            "month": row.snapshot_month.isoformat(),
            "value": row.outstanding_amount,
        } for row in trend_rows],
    }


# --------------------------------------------------------------------------- #
#  CALENDAR HUB
# --------------------------------------------------------------------------- #
CALENDAR_ACADEMIC_EDITORS = {10, 17}
# Calendar changes are operational requests. The Dean independently reviews
# them and must never originate work that reaches their own approval queue.
CALENDAR_PROPOSERS = {42}
ACADEMIC_PROPOSAL_STATES = {"DRAFT", "SUBMITTED", "UNDER_REVIEW", "CLARIFICATION_REQUIRED", "RESUBMITTED", "APPROVED", "REJECTED", "RETURNED", "ESCALATED", "IMPLEMENTED", "CLOSED"}


def _month_label(d: date) -> str:
    return d.strftime("%B %Y")


def _parse_month(value: str = "") -> date:
    if not value:
        return _month_start(date.today())
    raw = date.fromisoformat(value)
    return _month_start(raw)


def _parse_datetime_value(value: str = "", end=False):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        day = date.fromisoformat(value)
        clock = datetime.max.time() if end else datetime.min.time()
        return datetime.combine(day, clock)


def _audiences_for_office(office_n: int) -> set:
    audiences = {"all", f"role_{office_n}"}
    if 1 <= office_n <= 35 or office_n == 40:
        audiences.add("staff")
    if office_n in {1, 2, 3, 4, 5, 6, 8, 9, 22, 24, 40}:
        audiences.add("leadership")
    if office_n in set(range(15, 36)) | {22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35}:
        audiences.add("operations")
    if office_n == 36:
        audiences.add("students")
    if office_n == 37:
        audiences.add("parents")
    return audiences


def _audience_visible(audience: str, tokens: set) -> bool:
    wanted = {item.strip().lower() for item in (audience or "all").split(",") if item.strip()}
    return bool(wanted & tokens) or "all" in wanted


def _calendar_event_editable(ctx, row) -> bool:
    if row.source_type != "manual" or row.status in ("deleted",):
        return False
    if is_operational_superadmin(ctx):
        return True
    if ctx["office_n"] in {1, 2, 40}:
        return True
    return row.owner_office_n == ctx["office_n"] or row.created_by == ctx["sub"]


def _academic_entry_editable(ctx, row) -> bool:
    if is_operational_superadmin(ctx):
        return row.status in {"draft", "Dean Returned", "VP Returned", "Approved"}
    return ctx["office_n"] in CALENDAR_ACADEMIC_EDITORS and row.created_by == ctx["sub"] and row.status in {"draft", "Dean Returned", "VP Returned", "Approved"}


def _calendar_entry_payload(row, ctx=None):
    return {
        "id": row.id, "version_no": row.version_no, "term": row.term,
        "academic_year": row.academic_year, "program_id": row.program_id,
        "department_id": row.department_id, "student_year": row.student_year,
        "title": row.title, "category": row.category, "campus": row.campus,
        "start_date": row.start_date.isoformat(), "start_time": row.start_time,
        "end_time": row.end_time, "end_date": (row.end_date or row.start_date).isoformat(),
        "description": row.description, "status": row.status, "requires_vp": bool(row.requires_vp),
        "workflow_reason": row.workflow_reason or "", "owner_office_n": row.owner_office_n,
        "created_by": row.created_by, "updated_by": row.updated_by,
        "editable": _academic_entry_editable(ctx, row) if ctx else False,
    }


def _notify_calendar_office(s, office_n, title, body):
    for user in s.query(User).filter(User.office_n == office_n, User.status == "active").all():
        notify(s, user.id, title, body, "action")


def _proposal_version(s, proposal):
    return (s.query(D.AcademicProposalVersion)
            .filter(D.AcademicProposalVersion.proposal_id == proposal.id,
                    D.AcademicProposalVersion.version_no == proposal.version_no).first())


def _proposal_payload(s, proposal):
    version = _proposal_version(s, proposal)
    data = json.loads(version.payload_json or "{}") if version else {}
    events = (s.query(D.AcademicProposalEvent)
              .filter(D.AcademicProposalEvent.proposal_id == proposal.id)
              .order_by(D.AcademicProposalEvent.created_at).all())
    allocation = None
    if proposal.proposal_type == "allocation":
        # Keep human-readable allocation context with the governed proposal.
        # UI approval rows must never have to guess names from opaque IDs or
        # stale client-side reference lists, especially after a decision.
        section = s.get(D.Section, data.get("section_id") or proposal.section_id)
        faculty = s.get(D.StaffMember, data.get("faculty_person_id"))
        course = s.get(D.Course, section.course_id) if section else None
        offering = s.get(D.CourseOffering, section.offering_id) if section and section.offering_id else None
        program = s.get(D.Program, offering.program_id) if offering and offering.program_id else None
        department = s.get(D.Department, section.dept_id) if section and section.dept_id else None
        allocation = {
            "section_id": section.id if section else data.get("section_id", ""),
            "section": section.section_code if section else "",
            "course_code": course.code if course else "",
            "course_title": course.title if course else "",
            "faculty_id": faculty.id if faculty else data.get("faculty_person_id", ""),
            "faculty_name": faculty.name if faculty else "",
            "program": program.name if program else "",
            "program_code": program.code if program else "",
            "department": department.name if department else "",
            "term": section.term if section else data.get("term", ""),
        }
    return {"id": proposal.id, "type": proposal.proposal_type, "title": proposal.title,
            "state": proposal.state, "version_no": proposal.version_no,
            "status_version": proposal.status_version, "due_at": proposal.due_at.isoformat() if proposal.due_at else None,
            "submitted_by": proposal.submitted_by, "submitted_office_n": proposal.submitted_office_n,
            "implementation_ref": proposal.implementation_ref, "payload": data,
            "allocation": allocation,
            "events": [{"from": item.from_state, "to": item.to_state, "reason": item.reason,
                        "actor_id": item.actor_id, "office_n": item.actor_office_n,
                        "at": item.created_at.isoformat() if item.created_at else None} for item in events]}


def _proposal_event(s, proposal, ctx, previous, target, reason=""):
    s.add(D.AcademicProposalEvent(id=uid(), tenant_id=TENANT, proposal_id=proposal.id,
                                  from_state=previous, to_state=target, actor_id=ctx["sub"],
                                  actor_office_n=ctx["office_n"], reason=reason))


def _proposal_notice(s, user_id, title, body, severity="action"):
    s.add(Notification(id=uid(), tenant_id=TENANT, user_id=user_id, severity=severity,
                       title=title, body=body))


def _calendar_impact(s, payload):
    """Identify affected published operational records before a Dean decision."""
    start = date.fromisoformat(payload["start_date"])
    end = date.fromisoformat(payload.get("end_date") or payload["start_date"])
    timetable = s.query(D.TimetableEntry).filter(D.TimetableEntry.status == "active").all()
    affected_timetable = [row.id for row in timetable if row.effective_from and row.effective_from <= end and (not row.effective_to or row.effective_to >= start)]
    exams = s.query(D.ExamScheduleEntry).filter(D.ExamScheduleEntry.status.in_(["scheduled", "rescheduled"])).all()
    affected_exams = [row.id for row in exams if row.start_at and start <= row.start_at.date() <= end]
    return {"timetable_entries": affected_timetable, "exam_schedule_entries": affected_exams,
            "requires_exception_review": bool(affected_timetable or affected_exams)}


def _event_payload(event_id, title, category, audience, start_dt, end_dt,
                   *, all_day=False, location="", description="", source_type="manual",
                   source_ref="", color="", status="published", editable=False,
                   module_key="calendar"):
    return {
        "id": event_id,
        "title": title,
        "category": category,
        "audience": audience,
        "start": start_dt.isoformat(),
        "end": end_dt.isoformat() if end_dt else "",
        "all_day": all_day,
        "location": location,
        "description": description,
        "source_type": source_type,
        "source_ref": source_ref,
        "color": color,
        "status": status,
        "editable": editable,
        "module_key": module_key,
        "_start_dt": start_dt,
        "_end_dt": end_dt or start_dt,
    }


def _strip_event_meta(item: dict) -> dict:
    return {k: v for k, v in item.items() if not k.startswith("_")}


def _linked_student(s, ctx):
    st = s.query(D.Student).filter(D.Student.user_id == ctx["sub"]).first()
    if st:
        return st
    scope_ref = ctx.get("scope_ref", "")
    if ctx["office_n"] in {36, 37} and scope_ref and not scope_ref.startswith("scope_"):
        st = s.query(D.Student).get(scope_ref)
    if st:
        return st
    login = s.query(User).get(ctx["sub"])
    if login and login.username in {"student", "parent"}:
        return s.query(D.Student).order_by(D.Student.cgpa.desc()).first()
    return None


def _fanout_notification(s, audience: str, title: str, body: str, severity="info"):
    tokens = {item.strip().lower() for item in (audience or "all").split(",") if item.strip()}
    users = s.query(User).filter(User.status == "active").all()
    notified = set()
    for user in users:
        if user.id in notified:
            continue
        if _audience_visible(",".join(tokens) if tokens else "all", _audiences_for_office(user.office_n)):
            s.add(Notification(id=uid(), tenant_id=TENANT, user_id=user.id,
                               severity=severity, title=title, body=body))
            notified.add(user.id)
    if notified:
        s.commit()


class CalendarEventIn(BaseModel):
    title: str
    category: str = "Institution"
    audience: str = "all"
    start_at: str
    end_at: str = ""
    all_day: bool = True
    location: str = ""
    description: str = ""
    color: str = ""
    status: str = "published"


class AcademicCalendarIn(BaseModel):
    term: str = ""
    academic_year: str = ""
    program_id: str | None = None
    department_id: str | None = None
    student_year: int | None = Field(default=None, ge=1, le=4)
    title: str
    category: str = "Teaching"
    campus: str = "All Campuses"
    start_date: str
    end_date: str = ""
    start_time: str = ""
    end_time: str = ""
    description: str = ""
    status: str = "published"


@router.get("/calendar")
def calendar_view(start: str = "", ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "calendar", "view")[0])
    month_start = _parse_month(start)
    month_end = _month_end(month_start)
    start_dt = datetime.combine(month_start, datetime.min.time())
    end_dt = datetime.combine(month_end, datetime.max.time())
    viewer_tokens = _audiences_for_office(ctx["office_n"])

    events = []

    manual_rows = (s.query(D.CalendarEvent)
                   .filter(D.CalendarEvent.status != "deleted",
                           D.CalendarEvent.start_at <= end_dt,
                           func.coalesce(D.CalendarEvent.end_at, D.CalendarEvent.start_at) >= start_dt)
                   .order_by(D.CalendarEvent.start_at, D.CalendarEvent.title).all())
    for row in manual_rows:
        if not _audience_visible(row.audience, viewer_tokens):
            continue
        events.append(_event_payload(
            row.id, row.title, row.category, row.audience, row.start_at,
            row.end_at or row.start_at, all_day=row.all_day, location=row.location,
            description=row.description, source_type=row.source_type,
            source_ref=row.source_ref, color=row.color, status=row.status,
            editable=_calendar_event_editable(ctx, row), module_key="calendar"
        ))

    academic_rows = (s.query(D.AcademicCalendarEntry)
                     .filter(D.AcademicCalendarEntry.status != "deleted",
                             D.AcademicCalendarEntry.start_date <= month_end,
                             func.coalesce(D.AcademicCalendarEntry.end_date, D.AcademicCalendarEntry.start_date) >= month_start)
                     .order_by(D.AcademicCalendarEntry.start_date, D.AcademicCalendarEntry.title).all())
    for row in academic_rows:
        acad_start = datetime.combine(row.start_date, datetime.min.time())
        acad_end = datetime.combine(row.end_date or row.start_date, datetime.max.time())
        events.append(_event_payload(
            f"acv_{row.id}", row.title, row.category, "all", acad_start, acad_end,
            all_day=True, location=row.campus, description=row.description,
            source_type="academic", source_ref=row.id, color="#2c5fb3",
            status=row.status, editable=False, module_key="academic_calendar"
        ))

    drive_rows = (s.query(D.PlacementDrive)
                  .filter(D.PlacementDrive.date >= month_start,
                          D.PlacementDrive.date <= month_end).all())
    for row in drive_rows:
        drive_dt = datetime.combine(row.date, datetime.min.time())
        events.append(_event_payload(
            f"drv_{row.id}", f"{row.company} placement drive", "Placements",
            "students,staff,leadership", drive_dt, drive_dt, all_day=True,
            location="Career Studio", description=f"{row.role} · eligible CGPA {row.eligible_cgpa}+",
            source_type="placement", source_ref=row.id, color="#0d9488",
            status=row.status, editable=False, module_key="placements"
        ))

    if ctx["office_n"] in {36, 37}:
        st = _linked_student(s, ctx)
        if st:
            for inv in (s.query(D.FeeInvoice)
                        .filter(D.FeeInvoice.student_id == st.id,
                                D.FeeInvoice.status != "paid",
                                D.FeeInvoice.due_date >= month_start,
                                D.FeeInvoice.due_date <= month_end).all()):
                due_dt = datetime.combine(inv.due_date, datetime.min.time())
                events.append(_event_payload(
                    f"fee_{inv.id}", f"Fee due · {inv.term}", "Finance", "students,parents",
                    due_dt, due_dt, all_day=True, location="Finance Office",
                    description=f"Outstanding balance: {inv.amount - inv.paid:,.0f}",
                    source_type="finance", source_ref=inv.id, color="#b97e1f",
                    status=inv.status, editable=False, module_key="finance"
                ))
            for loan in (s.query(D.BookLoan)
                         .filter(D.BookLoan.borrower == st.id,
                                 D.BookLoan.returned == False,
                                 D.BookLoan.due_on >= month_start,
                                 D.BookLoan.due_on <= month_end).all()):
                due_dt = datetime.combine(loan.due_on, datetime.min.time())
                events.append(_event_payload(
                    f"loan_{loan.id}", "Library return due", "Library", "students,parents",
                    due_dt, due_dt, all_day=True, location="Central Library",
                    description=f"{loan.borrower_name} must return borrowed material before fines apply.",
                    source_type="library", source_ref=loan.id, color="#162033",
                    status="scheduled", editable=False, module_key="library"
                ))
    else:
        fee_due_rows = (s.query(D.FeeInvoice.due_date, func.count(D.FeeInvoice.id),
                                func.coalesce(func.sum(D.FeeInvoice.amount - D.FeeInvoice.paid), 0))
                        .filter(D.FeeInvoice.status != "paid",
                                D.FeeInvoice.due_date >= month_start,
                                D.FeeInvoice.due_date <= month_end)
                        .group_by(D.FeeInvoice.due_date)
                        .order_by(D.FeeInvoice.due_date).limit(4).all())
        for due_date, count, amount in fee_due_rows:
            due_dt = datetime.combine(due_date, datetime.min.time())
            events.append(_event_payload(
                f"fee_rollup_{due_date.isoformat()}",
                f"Fee collection milestone · {count} invoices due", "Finance",
                "operations,leadership,staff", due_dt, due_dt, all_day=True,
                location="Finance Office",
                description=f"Pending collection exposure: {amount:,.0f}",
                source_type="finance", source_ref=due_date.isoformat(), color="#b97e1f",
                status="scheduled", editable=False, module_key="finance"
            ))

        loan_due_rows = (s.query(D.BookLoan.due_on, func.count(D.BookLoan.id))
                         .filter(D.BookLoan.returned == False,
                                 D.BookLoan.due_on >= month_start,
                                 D.BookLoan.due_on <= month_end)
                         .group_by(D.BookLoan.due_on)
                         .order_by(D.BookLoan.due_on).limit(3).all())
        for due_on, count in loan_due_rows:
            due_dt = datetime.combine(due_on, datetime.min.time())
            events.append(_event_payload(
                f"lib_rollup_{due_on.isoformat()}",
                f"Library returns due · {count} open loans", "Library",
                "staff,leadership,operations", due_dt, due_dt, all_day=True,
                location="Central Library",
                description="Open book-loan returns that can affect student clearances and penalty workflows.",
                source_type="library", source_ref=due_on.isoformat(), color="#334155",
                status="scheduled", editable=False, module_key="library"
            ))

    escalations = (s.query(func.date(WorkflowInstance.updated_at), func.count(WorkflowInstance.id))
                   .filter(WorkflowInstance.state == "escalated",
                           WorkflowInstance.updated_at >= start_dt,
                           WorkflowInstance.updated_at <= end_dt)
                   .group_by(func.date(WorkflowInstance.updated_at))
                   .order_by(func.date(WorkflowInstance.updated_at)).all())
    for day_value, count in escalations:
        esc_date = day_value if isinstance(day_value, date) else date.fromisoformat(str(day_value))
        esc_dt = datetime.combine(esc_date, datetime.min.time())
        events.append(_event_payload(
            f"esc_{esc_date.isoformat()}",
            f"Escalation review window · {count} workflows", "Governance",
            "leadership", esc_dt, esc_dt, all_day=True, location="Authority Queue",
            description="Escalated decisions awaiting governance visibility in the approval chain.",
            source_type="workflow", source_ref=esc_date.isoformat(), color="#d92d3a",
            status="action", editable=False, module_key="workflows"
        ))

    visible_events = [event for event in events if _audience_visible(event["audience"], viewer_tokens)]
    visible_events.sort(key=lambda item: (item["_start_dt"], item["title"]))

    today_dt = datetime.combine(date.today(), datetime.min.time())
    upcoming = [event for event in visible_events if event["_end_dt"] >= today_dt][:8]
    today_count = sum(1 for event in visible_events
                      if event["_start_dt"].date() <= date.today() <= event["_end_dt"].date())
    source_counts = {
        "manual": sum(1 for event in visible_events if event["source_type"] == "manual"),
        "academic": sum(1 for event in visible_events if event["source_type"] == "academic"),
        "linked": sum(1 for event in visible_events if event["source_type"] not in {"manual", "academic"}),
    }

    return {
        "range": {
            "start": month_start.isoformat(),
            "end": month_end.isoformat(),
            "label": _month_label(month_start),
        },
        "permissions": {
            "create": can(s, ctx, "calendar", "create"),
            "edit": can(s, ctx, "calendar", "edit"),
            "delete": can(s, ctx, "calendar", "delete"),
        },
        "summary": {
            "events": len(visible_events),
            "today": today_count,
            "upcoming": len(upcoming),
            "source_counts": source_counts,
        },
        "events": [_strip_event_meta(event) for event in visible_events],
        "upcoming": [_strip_event_meta(event) for event in upcoming],
    }


@router.post("/calendar")
def create_calendar_event(body: CalendarEventIn, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "calendar", "create")
    require(dec)
    now = datetime.utcnow()
    start_at = _parse_datetime_value(body.start_at)
    end_at = _parse_datetime_value(body.end_at, end=True) or start_at
    row = D.CalendarEvent(
        id=uid(), tenant_id=TENANT, title=body.title, category=body.category,
        audience=body.audience or "all", start_at=start_at, end_at=end_at,
        all_day=body.all_day, location=body.location, description=body.description,
        owner_office_n=ctx["office_n"], source_type="manual", source_ref="",
        color=body.color or "#8a1f2b", status=body.status or "published",
        created_by=ctx["sub"], updated_by=ctx["sub"], created_at=now, updated_at=now
    )
    s.add(row)
    # A calendar event is also a published announcement, so the selected
    # audience can find it later in the Announcements workspace.
    announcement = D.Announcement(
        id=uid(), tenant_id=TENANT, title=f"Calendar: {row.title}",
        body=(f"{row.category} event on {row.start_at.strftime('%d %b %Y %H:%M')}. "
              f"{row.location}. {row.description}".strip()),
        audience=row.audience, campus="", published_at=now, status="published",
        created_by=actor_name(s, ctx), owner_office_n=ctx["office_n"],
    )
    s.add(announcement)
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "calendar.create",
                f"calendar:{row.id}", "", row.status,
                f"Created calendar event '{row.title}'")
    _fanout_notification(
        s, row.audience,
        f"Calendar updated: {row.title}",
        f"{row.category} event scheduled on {row.start_at.strftime('%d %b %Y %H:%M')}.",
        severity="info",
    )
    return {"event": _strip_event_meta(_event_payload(
        row.id, row.title, row.category, row.audience, row.start_at, row.end_at,
        all_day=row.all_day, location=row.location, description=row.description,
        source_type=row.source_type, source_ref=row.source_ref, color=row.color,
        status=row.status, editable=_calendar_event_editable(ctx, row)
    )), "decision": dec.as_dict()}


@router.put("/calendar/{event_id}")
def update_calendar_event(event_id: str, body: CalendarEventIn, ctx=Depends(auth), s=Depends(db)):
    row = s.get(D.CalendarEvent, event_id)
    if not row or row.status == "deleted":
        raise HTTPException(404, "Calendar event not found")
    if row.source_type != "manual":
        raise HTTPException(400, "Only custom calendar events can be edited here")
    dec, _ = gate(s, ctx, "calendar", "edit")
    require(dec)
    if not _calendar_event_editable(ctx, row):
        raise HTTPException(403, "You can edit only your office calendar events")
    prev = row.status
    row.title = body.title
    row.category = body.category
    row.audience = body.audience or "all"
    row.start_at = _parse_datetime_value(body.start_at)
    row.end_at = _parse_datetime_value(body.end_at, end=True) or row.start_at
    row.all_day = body.all_day
    row.location = body.location
    row.description = body.description
    row.color = body.color or row.color
    row.status = body.status or row.status
    row.updated_by = ctx["sub"]
    row.updated_at = datetime.utcnow()
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "calendar.edit",
                f"calendar:{row.id}", prev, row.status,
                f"Updated calendar event '{row.title}'")
    _fanout_notification(
        s, row.audience,
        f"Calendar revised: {row.title}",
        f"{row.category} event details were updated for {row.start_at.strftime('%d %b %Y %H:%M')}.",
        severity="action",
    )
    return {"event": _strip_event_meta(_event_payload(
        row.id, row.title, row.category, row.audience, row.start_at, row.end_at,
        all_day=row.all_day, location=row.location, description=row.description,
        source_type=row.source_type, source_ref=row.source_ref, color=row.color,
        status=row.status, editable=_calendar_event_editable(ctx, row)
    )), "decision": dec.as_dict()}


@router.delete("/calendar/{event_id}")
def delete_calendar_event(event_id: str, ctx=Depends(auth), s=Depends(db)):
    row = s.get(D.CalendarEvent, event_id)
    if not row or row.status == "deleted":
        raise HTTPException(404, "Calendar event not found")
    dec, _ = gate(s, ctx, "calendar", "delete")
    require(dec)
    if not _calendar_event_editable(ctx, row):
        raise HTTPException(403, "You can delete only your office calendar events")
    prev = row.status
    row.status = "deleted"
    row.updated_by = ctx["sub"]
    row.updated_at = datetime.utcnow()
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "calendar.delete",
                f"calendar:{row.id}", prev, row.status,
                f"Deleted calendar event '{row.title}'")
    return {"ok": True, "decision": dec.as_dict()}


class AcademicCalendarProposalIn(AcademicCalendarIn):
    rationale: str = ""
    due_at: str = ""


class AcademicProposalTransitionIn(BaseModel):
    expected_status_version: int = Field(ge=0)
    reason: str = ""


@router.get("/academic-calendar/proposals")
def academic_calendar_proposals(state: str = "", ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "academic_calendar", "view", governance=True)[0])
    # Academic Office proposals are institution-scoped and deliberately have no
    # department reference. Query ownership directly so a returned proposal is
    # never hidden from the actor that must revise and resubmit it.
    query = (s.query(D.AcademicProposal).filter(
        D.AcademicProposal.tenant_id == ctx["tenant_id"],
        D.AcademicProposal.proposal_type == "calendar",
        D.AcademicProposal.submitted_by == ctx["sub"],
    ) if ctx["office_n"] == 42 else scoped_academic_query(s, D.AcademicProposal, ctx).filter(D.AcademicProposal.proposal_type == "calendar"))
    if state:
        query = query.filter(D.AcademicProposal.state == state.upper())
    if ctx["office_n"] == 42:
        # Academic Office operates at faculty/institution scope and can create
        # a calendar proposal with no department reference.  Its own queue is
        # therefore ownership-scoped, not artificially filtered to a missing
        # department identifier.
        pass
    elif ctx["office_n"] != 6:
        query = query.filter(D.AcademicProposal.scope_ref == (actor_department_id(s, ctx) or "__no_scope__"))
    rows = query.order_by(desc(D.AcademicProposal.updated_at)).all()
    return {"proposals": [_proposal_payload(s, row) for row in rows],
            "can_propose": ctx["office_n"] in CALENDAR_PROPOSERS,
            "can_decide": ctx["office_n"] == 6}


@router.get("/academic-calendar/proposals/{proposal_id}")
def academic_calendar_proposal_detail(proposal_id: str, ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "academic_calendar", "view", governance=True)[0])
    proposal = require_academic_object(s, ctx, s.get(D.AcademicProposal, proposal_id), "read", "Calendar proposal")
    if proposal.proposal_type != "calendar": raise HTTPException(404, "Calendar proposal not found")
    return {"proposal": _proposal_payload(s, proposal)}


@router.post("/academic-calendar/proposals")
def create_academic_calendar_proposal(body: AcademicCalendarProposalIn, ctx=Depends(auth), s=Depends(db)):
    raise HTTPException(410, "Calendar proposals are retired; create the governed calendar draft through /academic-calendar")
    require(gate(s, ctx, "academic_calendar", "view", governance=True)[0])
    if ctx["office_n"] not in CALENDAR_PROPOSERS:
        raise HTTPException(403, "Only an authorized Academic Office or Academic Coordinator actor can propose calendar changes")
    if not body.title.strip() or not body.term.strip():
        raise HTTPException(422, "Title and term are required")
    start = date.fromisoformat(body.start_date)
    end = date.fromisoformat(body.end_date) if body.end_date else start
    if end < start:
        raise HTTPException(422, "End date cannot be before start date")
    payload = body.model_dump(exclude={"rationale", "due_at", "status"})
    payload["end_date"] = end.isoformat()
    payload["impact"] = _calendar_impact(s, payload)
    now = datetime.utcnow()
    proposal = D.AcademicProposal(id=uid(), tenant_id=TENANT, proposal_type="calendar",
                                  title=body.title.strip(), scope_level="department" if ctx["office_n"] != 6 else "faculty",
                                  scope_ref=actor_department_id(s, ctx) or "", state="DRAFT", version_no=1,
                                  submitted_by=ctx["sub"], submitted_office_n=ctx["office_n"],
                                  assigned_to_office_n=6,
                                  due_at=datetime.fromisoformat(body.due_at) if body.due_at else now + timedelta(days=5),
                                  created_at=now, updated_at=now)
    s.add(proposal); s.flush()
    s.add(D.AcademicProposalVersion(id=uid(), tenant_id=TENANT, proposal_id=proposal.id,
                                    version_no=1, payload_json=json.dumps(payload),
                                    rationale=body.rationale.strip(), created_by=ctx["sub"]))
    _proposal_event(s, proposal, ctx, "", "DRAFT", body.rationale)
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "academic.calendar.proposal.create",
                f"academic_proposal:{proposal.id}", "", "DRAFT", body.rationale)
    return {"proposal": _proposal_payload(s, proposal)}


@router.post("/academic-calendar/proposals/{proposal_id}/submit")
def submit_academic_calendar_proposal(proposal_id: str, body: AcademicProposalTransitionIn, ctx=Depends(auth), s=Depends(db)):
    raise HTTPException(410, "Calendar proposals are retired; use the calendar draft workflow")
    proposal = require_tenant(s.get(D.AcademicProposal, proposal_id), ctx, "Calendar proposal")
    if proposal.proposal_type != "calendar": raise HTTPException(404, "Calendar proposal not found")
    if proposal.submitted_by != ctx["sub"] or proposal.state not in {"DRAFT", "RETURNED", "CLARIFICATION_REQUIRED"}: raise HTTPException(409, "Proposal cannot be submitted in its current state")
    if proposal.status_version != body.expected_status_version: raise HTTPException(409, "Proposal changed; reload before submitting")
    previous = proposal.state; proposal.state = "RESUBMITTED" if previous in {"RETURNED", "CLARIFICATION_REQUIRED"} else "SUBMITTED"; proposal.status_version += 1; proposal.updated_at = datetime.utcnow()
    _proposal_event(s, proposal, ctx, previous, proposal.state, body.reason)
    dean = s.query(User).filter(User.office_n == 6).first()
    if dean: _proposal_notice(s, dean.id, "Academic calendar decision required", proposal.title)
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "academic.calendar.proposal.submit", f"academic_proposal:{proposal.id}", previous, proposal.state, body.reason, commit=False); s.commit()
    return {"proposal": _proposal_payload(s, proposal)}


@router.post("/academic-calendar/proposals/{proposal_id}/decision/{decision}")
def decide_academic_calendar_proposal(proposal_id: str, decision: str, body: AcademicProposalTransitionIn, ctx=Depends(auth), s=Depends(db)):
    raise HTTPException(410, "Calendar proposals are retired; use the calendar review workflow")
    require(gate(s, ctx, "academic_calendar", "approve_proposal" if decision.lower() == "approve" else "reject_proposal")[0])
    proposal = require_academic_object(s, ctx, s.query(D.AcademicProposal).filter(D.AcademicProposal.id == proposal_id).with_for_update().first(), "approve", "Calendar proposal")
    prevent_self_approval(proposal, ctx)
    if proposal.proposal_type != "calendar": raise HTTPException(404, "Calendar proposal not found")
    target = {"approve": "APPROVED", "reject": "REJECTED", "return": "RETURNED", "clarification": "CLARIFICATION_REQUIRED", "escalate": "ESCALATED"}.get(decision.lower())
    if not target or proposal.state not in {"SUBMITTED", "RESUBMITTED", "UNDER_REVIEW"}: raise HTTPException(409, "Invalid calendar decision")
    validate_transition(s, proposal, target, body.expected_status_version, ctx, body.reason)
    if proposal.status_version != body.expected_status_version: raise HTTPException(409, "Proposal changed; reload before deciding")
    claim_proposal_transition(s, proposal, body.expected_status_version, {"SUBMITTED", "RESUBMITTED", "UNDER_REVIEW"})
    if target in {"REJECTED", "RETURNED", "CLARIFICATION_REQUIRED", "ESCALATED"} and not body.reason.strip(): raise HTTPException(422, "A decision reason is required")
    if target == "APPROVED":
        data = json.loads(_proposal_version(s, proposal).payload_json)
        # Do not publish overlapping examination windows for the same scope.
        if "exam" in str(data.get("category", "")).lower():
            start = date.fromisoformat(data["start_date"]); end = date.fromisoformat(data["end_date"])
            conflicts = s.query(D.AcademicCalendarEntry).filter(
                D.AcademicCalendarEntry.tenant_id == ctx["tenant_id"],
                D.AcademicCalendarEntry.status != "deleted",
                D.AcademicCalendarEntry.category.ilike("%exam%"),
                D.AcademicCalendarEntry.start_date <= end,
                D.AcademicCalendarEntry.end_date >= start,
            ).all()
            campus = data.get("campus", "All Campuses")
            conflicts = [row for row in conflicts if campus == "All Campuses" or row.campus == "All Campuses" or row.campus == campus]
            if conflicts:
                raise HTTPException(409, f"Exam window overlaps existing event: {conflicts[0].title}")
    previous = proposal.state; proposal.state = target; proposal.status_version += 1; proposal.updated_at = datetime.utcnow()
    if target == "ESCALATED": proposal.escalated_to_office_n = 5
    if target == "APPROVED":
        entry = D.AcademicCalendarEntry(id=uid(), tenant_id=TENANT, term=data["term"], title=data["title"], category=data.get("category", "Teaching"), campus=data.get("campus", "All Campuses"), start_date=date.fromisoformat(data["start_date"]), end_date=date.fromisoformat(data["end_date"]), description=data.get("description", ""), status="Published", owner_office_n=6, created_by=proposal.submitted_by, updated_by=ctx["sub"])
        s.add(entry); s.flush(); proposal.implementation_ref = entry.id
    _proposal_event(s, proposal, ctx, previous, target, body.reason)
    submitter = s.get(User, proposal.submitted_by)
    if submitter: _proposal_notice(s, submitter.id, f"Calendar proposal {target.lower().replace('_', ' ')}", proposal.title, "info" if target == "APPROVED" else "action")
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "academic.calendar.proposal.decision", f"academic_proposal:{proposal.id}", previous, target, body.reason, commit=False); s.commit()
    return {"proposal": _proposal_payload(s, proposal)}


@router.get("/academic-calendar")
def academic_calendar(term: str = "", academic_year: str = "", program_id: str = "", department_id: str = "", student_year: int | None = None, ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "academic_calendar", "view")[0])
    # Do not switch every user's timeline to the term most recently edited by
    # somebody else. Without an explicit term, return all visible terms.
    query = s.query(D.AcademicCalendarEntry).filter(D.AcademicCalendarEntry.tenant_id == ctx["tenant_id"], D.AcademicCalendarEntry.status != "deleted")
    # Published records are the only calendar data visible to downstream users.
    # Creators and the current reviewer additionally see just the work assigned
    # to them, never another team's in-progress draft.
    if is_operational_superadmin(ctx):
        pass
    elif ctx["office_n"] in CALENDAR_ACADEMIC_EDITORS:
        query = query.filter(or_(D.AcademicCalendarEntry.status == "Published", D.AcademicCalendarEntry.created_by == ctx["sub"]))
    elif ctx["office_n"] == 6:
        query = query.filter(or_(D.AcademicCalendarEntry.status == "Published", D.AcademicCalendarEntry.status == "Dean Review"))
    elif ctx["office_n"] == 5:
        query = query.filter(or_(D.AcademicCalendarEntry.status == "Published", D.AcademicCalendarEntry.status == "VP Review"))
    else:
        query = query.filter(D.AcademicCalendarEntry.status == "Published")
    term_options = [row[0] for row in query.with_entities(D.AcademicCalendarEntry.term).distinct().order_by(D.AcademicCalendarEntry.term).all() if row[0]]
    selected_term = term if term in term_options else ""
    # Review work is deliberately independent from timeline filters; an
    # assigned decision must never disappear because the timeline changed term.
    if ctx["office_n"] == 6:
        review_rows = query.filter(D.AcademicCalendarEntry.status == "Dean Review").order_by(desc(D.AcademicCalendarEntry.updated_at)).all()
    elif ctx["office_n"] == 5:
        review_rows = query.filter(D.AcademicCalendarEntry.status == "VP Review").order_by(desc(D.AcademicCalendarEntry.updated_at)).all()
    else:
        review_rows = []
    if selected_term:
        query = query.filter(D.AcademicCalendarEntry.term == selected_term)
    if academic_year:
        query = query.filter(D.AcademicCalendarEntry.academic_year == academic_year)
    if program_id:
        query = query.filter(D.AcademicCalendarEntry.program_id == program_id)
    if department_id:
        query = query.filter(D.AcademicCalendarEntry.department_id == department_id)
    if student_year is not None:
        query = query.filter(D.AcademicCalendarEntry.student_year == student_year)
    rows = query.order_by(D.AcademicCalendarEntry.start_date, D.AcademicCalendarEntry.title).all()

    summary = {
        "milestones": len(rows),
        "exam_windows": sum(1 for row in rows if "exam" in row.category.lower()),
        "breaks": sum(1 for row in rows if row.category.lower() == "break"),
        "governed_by": "Dean Academics",
    }

    months = {}
    for row in rows:
        label = row.start_date.strftime("%b %Y")
        months[label] = months.get(label, 0) + 1

    term_window = {
        "start": rows[0].start_date.isoformat() if rows else "",
        "end": (rows[-1].end_date or rows[-1].start_date).isoformat() if rows else "",
    }

    academic_year_options = sorted({row.academic_year for row in query.all() if row.academic_year})
    return {
        "selected_term": selected_term,
        "term_options": term_options,
        "academic_year_options": academic_year_options,
        "term_window": term_window,
        "permissions": {
            "create": can(s, ctx, "academic_calendar", "create"),
            "edit": can(s, ctx, "academic_calendar", "edit"),
            "delete": can(s, ctx, "academic_calendar", "delete"),
        },
        "editors": [
            "Chairman / Chairperson",
            "Vice Chairman",
            "Principal",
            "Vice Principal",
        ],
        "summary": summary,
        "months": [{"label": label, "count": count} for label, count in months.items()],
        "entries": [_calendar_entry_payload(row, ctx) for row in rows],
        "proposals": [],
        "review_inbox": [_calendar_entry_payload(row, ctx) for row in review_rows],
        "workflow_permissions": {"propose": ctx["office_n"] == 17, "decide": ctx["office_n"] in {5, 6}, "publish": ctx["office_n"] == 17},
    }


@router.get("/academic-calendar/review-queue")
def academic_calendar_review_queue(ctx=Depends(auth), s=Depends(db)):
    """Return the authoritative, unfiltered calendar work queue for reviewers."""
    require(gate(s, ctx, "academic_calendar", "view")[0])
    status = "Dean Review" if ctx["office_n"] == 6 else "VP Review" if ctx["office_n"] == 5 else None
    if not status:
        raise HTTPException(403, "This office has no academic calendar review queue")
    rows = (s.query(D.AcademicCalendarEntry)
            .filter(D.AcademicCalendarEntry.tenant_id == ctx["tenant_id"], D.AcademicCalendarEntry.status == status)
            .order_by(desc(D.AcademicCalendarEntry.updated_at)).all())
    return {"stage": status, "entries": [_calendar_entry_payload(row, ctx) for row in rows]}


@router.post("/academic-calendar")
def create_academic_calendar_entry(body: AcademicCalendarIn, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "academic_calendar", "create")
    require(dec)
    if ctx["office_n"] not in CALENDAR_ACADEMIC_EDITORS and not is_operational_superadmin(ctx):
        raise HTTPException(403, "Only the Academic Coordinator or Department Head may create an academic calendar draft")
    if not body.title.strip() or not body.term.strip() or not body.academic_year.strip():
        raise HTTPException(422, "Title, term, and academic year are required")
    start = date.fromisoformat(body.start_date)
    end = date.fromisoformat(body.end_date) if body.end_date else start
    if end < start:
        raise HTTPException(422, "End date cannot be earlier than start date")
    duplicate = s.query(D.AcademicCalendarEntry).filter(
        D.AcademicCalendarEntry.tenant_id == ctx["tenant_id"],
        D.AcademicCalendarEntry.term == body.term,
        D.AcademicCalendarEntry.title == body.title.strip(),
        D.AcademicCalendarEntry.start_date == start,
        D.AcademicCalendarEntry.status != "deleted",
    ).first()
    if duplicate:
        raise HTTPException(409, "A matching academic calendar entry already exists")
    now = datetime.utcnow()
    row = D.AcademicCalendarEntry(
        id=uid(), tenant_id=TENANT, term=body.term, academic_year=body.academic_year, program_id=body.program_id, department_id=body.department_id, student_year=body.student_year, title=body.title,
        category=body.category, campus=body.campus,
        start_date=start,
        end_date=end, start_time=body.start_time, end_time=body.end_time,
        description=body.description, status="draft", version_no=1,
        requires_vp=body.category in {"Teaching", "Examinations", "Break", "Registration"}, workflow_reason="",
        owner_office_n=ctx["office_n"], created_by=ctx["sub"], updated_by=ctx["sub"],
        created_at=now, updated_at=now
    )
    s.add(row)
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "academic_calendar.create",
                f"academic_calendar:{row.id}", "", row.status,
                f"Created academic milestone '{row.title}'")
    return {"entry": _calendar_entry_payload(row, ctx), "decision": dec.as_dict()}


@router.put("/academic-calendar/{entry_id}")
def update_academic_calendar_entry(entry_id: str, body: AcademicCalendarIn, ctx=Depends(auth), s=Depends(db)):
    row = s.get(D.AcademicCalendarEntry, entry_id)
    if not row or row.status == "deleted":
        raise HTTPException(404, "Academic calendar entry not found")
    dec, _ = gate(s, ctx, "academic_calendar", "edit")
    require(dec)
    if not is_operational_superadmin(ctx) and (ctx["office_n"] not in CALENDAR_ACADEMIC_EDITORS or row.created_by != ctx["sub"]):
        raise HTTPException(403, "Only the creating Academic Coordinator or Department Head may edit this calendar")
    if row.status == "Published":
        raise HTTPException(409, "A published calendar cannot be edited directly; create a new calendar change")
    if row.status not in {"draft", "Dean Returned", "VP Returned", "Approved"}:
        raise HTTPException(409, "This calendar version is under review and cannot be changed")
    start = date.fromisoformat(body.start_date)
    end = date.fromisoformat(body.end_date) if body.end_date else start
    if end < start:
        raise HTTPException(422, "End date cannot be earlier than start date")
    prev = row.status
    row.term = body.term
    row.academic_year, row.program_id, row.department_id, row.student_year = body.academic_year, body.program_id, body.department_id, body.student_year
    row.title = body.title
    row.category = body.category
    row.campus = body.campus
    row.start_date = start
    row.end_date = end
    row.start_time, row.end_time = body.start_time, body.end_time
    row.description = body.description
    if prev == "Approved":
        row.status = "Dean Returned"
        row.dean_approved_by = row.vp_approved_by = ""
        row.dean_approved_at = row.vp_approved_at = None
        row.workflow_reason = "Calendar changed after approval; Dean and VP review are required again."
        row.version_no += 1
    else:
        row.status = prev
    row.updated_by = ctx["sub"]
    row.updated_at = datetime.utcnow()
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "academic_calendar.edit",
                f"academic_calendar:{row.id}", prev, row.status,
                f"Updated academic milestone '{row.title}'")
    if prev == "Approved":
        write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "academic_calendar.invalidate", f"academic_calendar:{row.id}", prev, row.status, row.workflow_reason)
    return {"entry": _calendar_entry_payload(row, ctx), "decision": dec.as_dict()}


@router.post("/academic-calendar/{entry_id}/submit")
def submit_academic_calendar_entry(entry_id: str, ctx=Depends(auth), s=Depends(db)):
    row = s.get(D.AcademicCalendarEntry, entry_id)
    if not row or row.status == "deleted": raise HTTPException(404, "Academic calendar entry not found")
    if not is_operational_superadmin(ctx) and (ctx["office_n"] not in CALENDAR_ACADEMIC_EDITORS or row.created_by != ctx["sub"]): raise HTTPException(403, "Only the creating Academic Coordinator or Department Head may submit this calendar")
    dec, _ = gate(s, ctx, "academic_calendar", "edit"); require(dec)
    if row.status not in {"draft", "Dean Returned", "VP Returned"}: raise HTTPException(409, "Only a draft or returned calendar can be submitted")
    previous = row.status
    row.status, row.workflow_reason, row.updated_by, row.updated_at = "Dean Review", "", ctx["sub"], datetime.utcnow(); s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "academic_calendar.submit", f"academic_calendar:{row.id}", previous, row.status, "Submitted for academic calendar review")
    _notify_calendar_office(s, 6, "Academic calendar awaiting Dean review", f"Calendar {row.id}, version {row.version_no}, awaits academic-governance review.")
    return {"status": row.status, "decision": dec.as_dict()}


class AcademicCalendarDecisionIn(BaseModel):
    action: str
    reason: str = ""
    expected_version: int | None = None


@router.post("/academic-calendar/{entry_id}/decision")
def decide_academic_calendar_entry(entry_id: str, body: AcademicCalendarDecisionIn, ctx=Depends(auth), s=Depends(db)):
    row = s.get(D.AcademicCalendarEntry, entry_id)
    if not row or row.status == "deleted":
        raise HTTPException(404, "Academic calendar entry not found")
    if ctx["office_n"] not in {5, 6} and not is_operational_superadmin(ctx):
        raise HTTPException(403, "Only Dean Academics or Vice Principal may decide this calendar stage")
    decision_verb = "approve_proposal" if body.action.strip().lower() == "approve" else "reject_proposal"
    dec, _ = gate(s, ctx, "academic_calendar", decision_verb); require(dec)
    action = body.action.strip().lower()
    if action not in {"approve", "reject", "return"}:
        raise HTTPException(400, "Decision must be approve, reject, or return")
    if action in {"reject", "return"} and not body.reason.strip():
        raise HTTPException(400, "A reason is required when rejecting or requesting correction")
    expected_state = "Dean Review" if ctx["office_n"] == 6 else "VP Review"
    if not is_operational_superadmin(ctx) and row.status != expected_state:
        raise HTTPException(409, f"Calendar is not awaiting {'Dean' if ctx['office_n'] == 6 else 'VP'} review")
    if body.expected_version is not None and body.expected_version != row.version_no:
        raise HTTPException(409, "Calendar version is stale; refresh before deciding")
    previous = row.status
    if action == "approve":
        if is_operational_superadmin(ctx) and row.status == "VP Review":
            row.vp_approved_by, row.vp_approved_at, row.status = ctx["sub"], datetime.utcnow(), "Approved"
        elif ctx["office_n"] in {6, 28}:
            row.dean_approved_by, row.dean_approved_at = ctx["sub"], datetime.utcnow()
            row.status = "VP Review" if row.requires_vp else "Approved"
        else:
            row.vp_approved_by, row.vp_approved_at, row.status = ctx["sub"], datetime.utcnow(), "Approved"
    elif action == "return":
        row.status = "Dean Returned" if ctx["office_n"] == 6 else "VP Returned"
    else:
        row.status = "Rejected"
    row.workflow_reason = body.reason.strip()
    row.updated_by, row.updated_at = ctx["sub"], datetime.utcnow()
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "academic_calendar.decision",
                f"academic_calendar:{row.id}", previous, row.status,
                f"Academic calendar {action}: {body.reason.strip()}".strip())
    if action == "approve" and row.status == "VP Review":
        _notify_calendar_office(s, 5, "Academic calendar awaiting VP review", f"Calendar {row.id}, version {row.version_no}, passed Dean review and awaits operational review.")
    elif action == "approve" and row.status == "Approved":
        notify(s, row.created_by, "Academic calendar ready to publish", f"Calendar {row.id}, version {row.version_no}, has all required approvals.", "action")
    else:
        notify(s, row.created_by, f"Academic calendar {row.status.lower()}", row.workflow_reason, "action")
    return {"status": row.status, "decision": dec.as_dict(), "reason": body.reason.strip()}


@router.post("/academic-calendar/{entry_id}/publish")
def publish_academic_calendar_entry(entry_id: str, ctx=Depends(auth), s=Depends(db)):
    if ctx["office_n"] != 17 and not is_operational_superadmin(ctx):
        raise HTTPException(403, "Only the Academic Coordinator may publish an approved calendar")
    dec, _ = gate(s, ctx, "academic_calendar", "edit"); require(dec)
    row = s.get(D.AcademicCalendarEntry, entry_id)
    if not row or row.status == "deleted": raise HTTPException(404, "Academic calendar entry not found")
    if not is_operational_superadmin(ctx) and row.created_by != ctx["sub"]: raise HTTPException(403, "Only the creating Academic Coordinator may publish this calendar")
    if row.status != "Approved": raise HTTPException(409, "Only fully approved calendars can be published")
    previous = row.status; row.status, row.updated_by, row.updated_at = "Published", ctx["sub"], datetime.utcnow(); s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "academic_calendar.publish", f"academic_calendar:{row.id}", previous, row.status, "Academic calendar published")
    _fanout_notification(s, "all", f"Academic calendar published: {row.title}", f"{row.term} · {row.start_date.strftime('%d %b %Y')} to {(row.end_date or row.start_date).strftime('%d %b %Y')}.", severity="info")
    return {"entry": _calendar_entry_payload(row, ctx), "decision": dec.as_dict()}


@router.delete("/academic-calendar/{entry_id}")
def delete_academic_calendar_entry(entry_id: str, ctx=Depends(auth), s=Depends(db)):
    row = s.get(D.AcademicCalendarEntry, entry_id)
    if not row or row.status == "deleted":
        raise HTTPException(404, "Academic calendar entry not found")
    dec, _ = gate(s, ctx, "academic_calendar", "delete")
    require(dec)
    if not is_operational_superadmin(ctx) and (ctx["office_n"] not in CALENDAR_ACADEMIC_EDITORS or row.created_by != ctx["sub"]):
        raise HTTPException(403, "This office cannot manage the academic calendar")
    if not is_operational_superadmin(ctx) and row.status not in {"draft", "Dean Returned", "VP Returned"}:
        raise HTTPException(409, "Only draft or returned entries can be deleted")
    prev = row.status
    row.status = "deleted"
    row.updated_by = ctx["sub"]
    row.updated_at = datetime.utcnow()
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "academic_calendar.delete",
                f"academic_calendar:{row.id}", prev, row.status,
                f"Deleted academic milestone '{row.title}'")
    return {"ok": True, "decision": dec.as_dict()}


# --------------------------------------------------------------------------- #
#  STUDENTS
# --------------------------------------------------------------------------- #
class StudentIn(BaseModel):
    name: str
    roll_no: str = ""
    email: str = ""
    dept_code: str = "CSE"
    batch: str = "2025"
    semester: int = 1
    program_level: str = "UG"


def _student_scope(query, ctx):
    """Apply the authenticated campus scope; never accept campus from the browser."""
    query = query.filter(D.Student.tenant_id == ctx.get("tenant_id", TENANT))
    if ctx.get("office_n") == 3:
        campus = _campus_head_scope(query.session, ctx)
        return query.filter(D.Student.campus_scope_id == campus.id)
    scope = (ctx.get("scope_ref") or "").strip()
    if ctx.get("scope_level") == "campus" and scope and not scope.startswith("scope_"):
        return query.filter(D.Student.campus == scope)
    return query


def _real_students(query):
    """Exclude applicant fixtures while retaining seeded institution students."""
    return query.filter(~D.Student.id.like("student_app_%"))


def _principal_campus(ctx):
    # Both campus executive offices are restricted to the authenticated campus.
    # The historical helper name remains for compatibility with Principal URLs.
    if ctx.get("office_n") not in {3, 4} or ctx.get("scope_level") != "campus" or not ctx.get("scope_ref"):
        raise HTTPException(403, "Campus leadership scope is required")
    return ctx["scope_ref"]


def _principal_campus_filter(query, model, ctx):
    """Apply the authenticated Principal campus to models with a campus field."""
    if ctx.get("office_n") not in {3, 4}:
        return query
    campus = _principal_campus(ctx)
    if not hasattr(model, "campus"):
        raise HTTPException(500, f"{model.__tablename__} cannot be campus-scoped")
    return query.filter(getattr(model, "campus") == campus)


@router.get("/principal/at-risk-students")
def principal_at_risk_students(ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "students", "view")[0])
    _principal_campus(ctx)
    students = _student_scope(s.query(D.Student).filter(D.Student.status.in_(["active", "provisional"])), ctx).all()
    attendance = _attendance_totals(s, [student.id for student in students])
    results = _backlog_summary(s, [student.id for student in students])
    rows = []
    for student in students:
        total, present = attendance.get(student.id, (0, 0))
        pct = round(100 * present / total, 1) if total else None
        backlog = results.get(student.id, {}).get("current", 0)
        reasons = (["attendance"] if pct is not None and pct < 75 else []) + (["academic"] if (student.cgpa or 0) < 6.5 else []) + (["backlogs"] if backlog else [])
        if reasons:
            rows.append({"id": student.id, "name": student.name, "roll_no": student.roll_no, "semester": student.semester, "cgpa": student.cgpa, "attendance_pct": pct, "backlogs": backlog, "risk_reasons": reasons})
    return {"students": rows, "summary": {"at_risk": len(rows), "campus": ctx["scope_ref"]}}


@router.get("/principal/compliance-requirements")
def principal_compliance_requirements(ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "analytics", "view")[0])
    campus = _principal_campus(ctx)
    rows = (s.query(D.ComplianceRequirement).filter(D.ComplianceRequirement.tenant_id == ctx["tenant_id"], D.ComplianceRequirement.campus == campus).order_by(D.ComplianceRequirement.due_date).all())
    return {"requirements": [{"id": row.id, "reference_code": row.reference_code, "title": row.title, "category": row.category, "priority": row.priority, "status": row.status, "due_date": row.due_date.isoformat() if row.due_date else None} for row in rows]}


@router.get("/principal/escalations")
def principal_escalations(ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "approvals", "view")[0])
    campus = _principal_campus(ctx)
    rows = (s.query(D.EscalationRecord).filter(D.EscalationRecord.tenant_id == ctx["tenant_id"], D.EscalationRecord.campus == campus).order_by(desc(D.EscalationRecord.updated_at)).all())
    return {"escalations": [{"id": row.id, "title": row.title, "reason": row.reason, "priority": row.priority, "status": row.status, "destination_office_n": row.destination_office_n, "created_at": row.created_at.isoformat() if row.created_at else None} for row in rows]}


@router.get("/approval-history")
def principal_approval_history(q: str = "", action: str = "", ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "approvals", "view")[0])
    _principal_campus(ctx)
    query = (s.query(Approval, WorkflowInstance)
             .join(WorkflowInstance, Approval.workflow_id == WorkflowInstance.id)
             .filter(WorkflowInstance.tenant_id == ctx["tenant_id"]))
    if ctx.get("office_n") in {3, 4}:
        # A Principal may review history for their own campus only.  Filtering
        # by level alone would expose every campus-scoped workflow in a tenant.
        query = query.filter(
            WorkflowInstance.scope_level == "campus",
            WorkflowInstance.scope_ref == ctx["scope_ref"],
        )
    if action:
        query = query.filter(Approval.decision == action.upper())
    if q:
        like = f"%{q}%"
        query = query.filter(or_(WorkflowInstance.title.ilike(like), WorkflowInstance.label.ilike(like), Approval.actor_name.ilike(like)))
    rows = query.order_by(Approval.created_at.desc()).limit(200).all()
    return {"events": [{"id": approval.id, "workflow_id": workflow.id, "request": workflow.title,
                         "module": workflow.label, "requested_by": workflow.initiator_name,
                         "action": approval.decision, "approver": approval.actor_name,
                         "reason": approval.reason, "at": approval.created_at.isoformat()}
                        for approval, workflow in rows]}


@router.get("/escalations")
def principal_escalation_history(q: str = "", state: str = "", ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "approvals", "view")[0])
    campus = _principal_campus(ctx)
    rows = (s.query(D.EscalationRecord)
            .filter(D.EscalationRecord.tenant_id == ctx["tenant_id"], D.EscalationRecord.campus == campus)
            .order_by(desc(D.EscalationRecord.updated_at)).all())
    if state:
        rows = [row for row in rows if row.status == state or row.status == state.upper()]
    if q:
        needle = q.lower()
        rows = [row for row in rows if needle in f"{row.title} {row.reason} {row.source_ref}".lower()]
    workflow_by_source = {
        workflow.source_id: workflow for workflow in s.query(WorkflowInstance).filter(
            WorkflowInstance.tenant_id == ctx["tenant_id"],
            WorkflowInstance.source_type == "campus_escalation",
        ).all()
    }
    payload = [{"id": row.id, "reference": row.id, "module": row.source_type,
                "title": row.title, "from": row.created_by, "to": str(row.destination_office_n),
                "status": row.status, "reason": row.reason, "priority": row.priority,
                "workflow_id": workflow_by_source.get(row.id).id if workflow_by_source.get(row.id) else "",
                "workflow_state": workflow_by_source.get(row.id).state if workflow_by_source.get(row.id) else "",
                "created_at": row.created_at.isoformat() if row.created_at else None}
               for row in rows]
    return {"incoming": payload, "outgoing": [], "escalations": payload}


@router.get("/compliance-requirements")
def principal_compliance_catalog(q: str = "", category: str = "", status: str = "", priority: str = "", ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "analytics", "view")[0])
    campus = _principal_campus(ctx)
    query = (s.query(D.ComplianceRequirement)
             .filter(D.ComplianceRequirement.tenant_id == ctx["tenant_id"], D.ComplianceRequirement.campus == campus))
    if q:
        like = f"%{q}%"
        query = query.filter(or_(D.ComplianceRequirement.title.ilike(like), D.ComplianceRequirement.reference_code.ilike(like)))
    if category: query = query.filter(D.ComplianceRequirement.category == category)
    if status: query = query.filter(D.ComplianceRequirement.status == status)
    if priority: query = query.filter(D.ComplianceRequirement.priority == priority)
    rows = query.order_by(D.ComplianceRequirement.due_date).all()
    payload = [{"id": row.id, "reference_code": row.reference_code, "title": row.title,
                "description": row.description, "category": row.category,
                "responsible_department": row.responsible_department,
                "responsible_dep": row.responsible_department,
                "campus": row.campus,
                "priority": row.priority, "status": row.status,
                "due_date": row.due_date.isoformat() if row.due_date else None,
                "evidence_reference": row.evidence_reference}
               for row in rows]
    return {"requirements": payload,
            "filters": {"categories": sorted({row.category for row in rows if row.category}),
                        "priorities": sorted({row.priority for row in rows if row.priority}),
                        "statuses": sorted({row.status for row in rows if row.status})}}


@router.get("/compliance-requirements/{requirement_id}")
def principal_compliance_detail(requirement_id: str, ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "analytics", "view")[0])
    campus = _principal_campus(ctx)
    row = (s.query(D.ComplianceRequirement)
           .filter(D.ComplianceRequirement.id == requirement_id,
                   D.ComplianceRequirement.tenant_id == ctx["tenant_id"],
                   D.ComplianceRequirement.campus == campus).first())
    if not row:
        raise HTTPException(404, "Compliance requirement not found")
    return {"requirement": {"id": row.id, "reference_code": row.reference_code,
                             "title": row.title, "description": row.description,
                             "category": row.category, "responsible_department": row.responsible_department,
                             "responsible_dep": row.responsible_department,
                             "campus": row.campus, "priority": row.priority,
                             "status": row.status, "due_date": row.due_date.isoformat() if row.due_date else None,
                             "evidence_reference": row.evidence_reference, "history": []}}


@router.get("/exams/sections/{section_id}/oversight")
def principal_exam_section_oversight(section_id: str, ctx=Depends(auth), s=Depends(db)):
    """Return persisted examination evidence for scoped, read-only oversight."""
    require(gate(s, ctx, "examinations", "view")[0])
    # Principal examination oversight uses the same role-aware section
    # resolver as the register endpoint.  Legacy sections may not carry the
    # newer academic-scope reference, so applying the generic object guard
    # here would make a section visible in the register but impossible to
    # open.  `_can_view_exam_section` remains the authoritative scope gate.
    section = _section_or_404(s, section_id)
    if not _can_view_exam_section(s, ctx, section):
        raise HTTPException(403, "You cannot view examinations for this section")

    course = s.query(D.Course).get(section.course_id) if section.course_id else None
    department = s.query(D.Department).get(section.dept_id) if section.dept_id else None
    faculty = s.query(Person).get(section.faculty_person_id) if section.faculty_person_id else None
    enrollments = (s.query(D.Enrollment).filter(D.Enrollment.tenant_id == ctx["tenant_id"], D.Enrollment.section_id == section.id, D.Enrollment.status == "enrolled").all())
    student_ids = [row.student_id for row in enrollments]
    student_map = {row.id: row for row in s.query(D.Student).filter(D.Student.id.in_(student_ids)).all()} if student_ids else {}
    assessments = (s.query(D.Assessment).filter(D.Assessment.tenant_id == ctx["tenant_id"], D.Assessment.section_id == section.id).order_by(D.Assessment.scheduled_at, D.Assessment.created_at, D.Assessment.id).all())
    assessment_ids = [row.id for row in assessments]
    marks = s.query(D.Mark).filter(D.Mark.tenant_id == ctx["tenant_id"], D.Mark.assessment_id.in_(assessment_ids)).all() if assessment_ids else []
    marks_by_assessment = {}
    for mark in marks:
        marks_by_assessment.setdefault(mark.assessment_id, {})[mark.student_id] = mark
    result = (s.query(D.ResultSheet).filter(D.ResultSheet.tenant_id == ctx["tenant_id"], D.ResultSheet.section_id == section.id).order_by(desc(D.ResultSheet.published_at), desc(D.ResultSheet.updated_at)).first())

    assessment_payload, exceptions = [], []
    for assessment in assessments:
        assessment_marks, rows, missing_count = marks_by_assessment.get(assessment.id, {}), [], 0
        for enrollment in enrollments:
            student, mark = student_map.get(enrollment.student_id), assessment_marks.get(enrollment.student_id)
            missing_count += 0 if mark else 1
            rows.append({"student_id": enrollment.student_id, "roll_no": getattr(student, "roll_no", "") if student else "", "name": getattr(student, "name", "") if student else enrollment.student_id, "score": mark.score if mark else None, "mark_status": mark.status if mark else "not_entered"})
        if missing_count:
            exceptions.append({"severity": "warning", "issue": f"{missing_count} mark record(s) have not been entered for {assessment.name}.", "current_owner": "Assigned faculty", "required_action": "Complete marks entry through the authorised assessment workflow.", "status": "OPEN"})
        assessment_payload.append({"id": assessment.id, "name": assessment.name, "type": assessment.assessment_type, "max_marks": assessment.max_marks, "status": assessment.status, "marks_status": assessment.marks_state or assessment.status, "scheduled_at": assessment.scheduled_at.isoformat() if assessment.scheduled_at else None, "marks": rows})
    if not assessments:
        exceptions.append({"severity": "info", "issue": "No assessments are configured for this section.", "current_owner": "Academic delivery owner", "required_action": "Configure assessments before marks collection begins.", "status": "OPEN"})
    if assessments and not result:
        exceptions.append({"severity": "info", "issue": "No result sheet has been produced yet.", "current_owner": "Examination Controller", "required_action": "Complete the authorised marks and result workflow.", "status": "PENDING"})

    audits = (s.query(AuditLog).filter(AuditLog.tenant_id == ctx["tenant_id"], or_(AuditLog.entity == f"section:{section.id}", AuditLog.entity.like("assessment:%"))).order_by(desc(AuditLog.created_at)).limit(100).all())
    assessment_id_set = set(assessment_ids)
    audits = [row for row in audits if row.entity == f"section:{section.id}" or row.entity.split(":", 1)[-1] in assessment_id_set]
    academic_year = (result.academic_year if result else "") or next((row.academic_year for row in assessments if row.academic_year), "")
    return {"section": {"id": section.id, "course_code": course.code if course else "", "course_title": course.title if course else "", "section": section.section_code, "term": section.term, "academic_year": academic_year, "department": department.name if department else "", "faculty": faculty.name if faculty else "", "students": len(enrollments)}, "assessments": assessment_payload, "result": {"id": result.id, "status": result.status, "term": result.term, "published_at": result.published_at.isoformat() if result.published_at else None} if result else {"status": "not_started"}, "exceptions": exceptions, "audit": [{"action": row.action, "actor": row.actor_name, "previous": row.prev_state, "current": row.new_state, "at": row.created_at.isoformat() if row.created_at else None} for row in audits]}


def _academic_year_label(batch):
    """Represent a student's admission batch as the academic-year filter label."""
    try:
        start = int(str(batch)[:4])
        return f"{start}-{str(start + 1)[-2:]}"
    except (TypeError, ValueError):
        return str(batch or "")


def _admission_placement_map(s, student_ids):
    """Return the final Admission Office placement for each converted student."""
    if not student_ids:
        return {}
    conversions = (s.query(D.AdmissionConversion)
                   .filter(D.AdmissionConversion.student_id.in_(student_ids)).all())
    application_by_student = {row.student_id: row.application_id for row in conversions if row.student_id}
    allocations = (s.query(D.AdmissionClassAllocation)
                   .filter(D.AdmissionClassAllocation.application_id.in_(application_by_student.values())).all()
                   if application_by_student else [])
    allocation_by_application = {row.application_id: row for row in allocations}
    return {
        student_id: allocation_by_application.get(application_id)
        for student_id, application_id in application_by_student.items()
    }


def _attendance_totals(s, student_ids):
    rows = (s.query(D.AttendanceRecord.student_id, D.AttendanceRecord.present)
            .filter(D.AttendanceRecord.student_id.in_(student_ids)).all()) if student_ids else []
    totals = {}
    for student_id, present in rows:
        bucket = totals.setdefault(student_id, [0, 0])
        bucket[0] += 1
        bucket[1] += int(bool(present))
    return totals


def _backlog_summary(s, student_ids):
    rows = (s.query(D.StudentSubjectResult).filter(D.StudentSubjectResult.student_id.in_(student_ids))
            .order_by(D.StudentSubjectResult.student_id, D.StudentSubjectResult.subject_code, D.StudentSubjectResult.attempt).all()) if student_ids else []
    latest = {}
    history = {}
    for row in rows:
        latest[(row.student_id, row.subject_code)] = row
        history.setdefault(row.student_id, []).append(row)
    output = {}
    for student_id in student_ids:
        student_latest = [row for (sid, _), row in latest.items() if sid == student_id]
        outstanding = [row for row in student_latest if row.outcome == "failed"]
        cleared = [row for row in student_latest if row.outcome == "passed" and any(h.subject_code == row.subject_code and h.outcome == "failed" and h.attempt < row.attempt for h in history.get(student_id, []))]
        output[student_id] = {"current": len(outstanding), "cleared": len(cleared), "subjects": [row.subject_title for row in outstanding], "history": history.get(student_id, [])}
    return output


@router.get("/students")
def list_students(q: str = "", dept: str = "", program: str = "", academic_year: str = "", study_year: int = Query(0, ge=0), semester: int = Query(0, ge=0), section: str = "", risk: str = "", page: int = Query(1, ge=1), page_size: int = Query(25, ge=10, le=100), ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "students", "view")[0])
    base_query = _student_scope(_real_students(s.query(D.Student)), ctx)
    scoped_students = base_query.all()
    query = base_query
    if q:
        like = f"%{q}%"
        query = query.filter((D.Student.name.ilike(like)) | (D.Student.roll_no.ilike(like)) | (D.Student.email.ilike(like)))
    if dept:
        d = s.query(D.Department).filter(D.Department.code == dept).first()
        if d:
            query = query.filter(D.Student.dept_id == d.id)
    if program:
        query = query.join(D.Program, D.Student.program_id == D.Program.id).filter((D.Program.code == program) | (D.Program.name == program))
    if academic_year:
        matching_batches = [student.batch for student in scoped_students if _academic_year_label(student.batch) == academic_year]
        query = query.filter(D.Student.batch.in_(matching_batches)) if matching_batches else query.filter(False)
    if semester:
        query = query.filter(D.Student.semester == semester)
    if study_year:
        query = query.filter(D.Student.semester.between((study_year - 1) * 2 + 1, study_year * 2))
    if section:
        query = query.filter(D.Student.section == section)
    # Risk filtering used to materialise every student, all result history and
    # attendance rows, then issue one CGPA query per student.  Keep the entire
    # classification in the database and only enrich the requested page.
    latest_result = (s.query(
        D.StudentSubjectResult.student_id.label("student_id"),
        D.StudentSubjectResult.outcome.label("outcome"),
        func.row_number().over(
            partition_by=(D.StudentSubjectResult.student_id, D.StudentSubjectResult.subject_code),
            order_by=D.StudentSubjectResult.attempt.desc(),
        ).label("row_number"),
    ).filter(D.StudentSubjectResult.tenant_id == ctx["tenant_id"]).subquery())
    backlog_counts = (s.query(
        latest_result.c.student_id.label("student_id"),
        func.sum(case((latest_result.c.outcome == "failed", 1), else_=0)).label("current_backlogs"),
    ).filter(latest_result.c.row_number == 1).group_by(latest_result.c.student_id).subquery())
    attendance_counts = (s.query(
        D.AttendanceRecord.student_id.label("student_id"),
        func.count(D.AttendanceRecord.id).label("attendance_total"),
        func.sum(case((D.AttendanceRecord.present == True, 1), else_=0)).label("attendance_present"),
    ).filter(D.AttendanceRecord.tenant_id == ctx["tenant_id"])
     .group_by(D.AttendanceRecord.student_id).subquery())
    backlog_value = func.coalesce(backlog_counts.c.current_backlogs, 0)
    attendance_risk = and_(attendance_counts.c.attendance_total > 0,
                           attendance_counts.c.attendance_present * 100 < attendance_counts.c.attendance_total * 75)
    if risk == "academic":
        query = query.filter(D.Student.cgpa < 6.5)
    elif risk in {"backlogs", "no-backlogs", "at-risk"}:
        query = (query.outerjoin(backlog_counts, backlog_counts.c.student_id == D.Student.id)
                 .outerjoin(attendance_counts, attendance_counts.c.student_id == D.Student.id))
        if risk == "backlogs":
            query = query.filter(backlog_value > 0)
        elif risk == "no-backlogs":
            query = query.filter(backlog_value == 0)
        else:
            query = query.filter(or_(D.Student.cgpa < 6.5, backlog_value > 0, attendance_risk))
    total = query.count()
    rows = (query.order_by(D.Student.roll_no)
            .offset((page - 1) * page_size)
            .limit(page_size).all())
    dept_map = {d.id: d for d in s.query(D.Department).all()}
    program_map = {p.id: p for p in s.query(D.Program).all()}
    student_ids = [row.id for row in rows]
    placement_by_student = _admission_placement_map(s, student_ids)
    backlogs = _backlog_summary(s, student_ids)
    attendance_by_student = _attendance_totals(s, student_ids)
    summary_query = query if risk in {"backlogs", "no-backlogs", "at-risk"} else (
        query.outerjoin(backlog_counts, backlog_counts.c.student_id == D.Student.id)
             .outerjoin(attendance_counts, attendance_counts.c.student_id == D.Student.id)
    )
    summary_row = summary_query.with_entities(
        func.count(D.Student.id),
        func.coalesce(func.sum(case((D.Student.cgpa < 6.5, 1), else_=0)), 0),
        func.coalesce(func.sum(case((backlog_value > 0, 1), else_=0)), 0),
        func.coalesce(func.sum(case((backlog_value == 0, 1), else_=0)), 0),
        func.coalesce(func.sum(case((attendance_risk, 1), else_=0)), 0),
        func.coalesce(func.sum(case((attendance_counts.c.attendance_total > 0, 1), else_=0)), 0),
        func.avg(case((attendance_counts.c.attendance_total > 0,
                       attendance_counts.c.attendance_present * 100.0 / attendance_counts.c.attendance_total), else_=None)),
        func.avg(D.Student.cgpa),
    ).one()
    risk_summary = {
        "at_risk": total if risk == "at-risk" else 0,
        "academic_risk": int(summary_row[1] or 0), "backlogs": int(summary_row[2] or 0),
        "no_backlogs": int(summary_row[3] or 0), "attendance_risk": int(summary_row[4] or 0),
        "attendance_available": int(summary_row[5] or 0),
        "average_attendance": round(float(summary_row[6]), 1) if summary_row[6] is not None else None,
        "average_cgpa": round(float(summary_row[7]), 2) if summary_row[7] is not None else None,
    }
    return {"students": [{
        "id": r.id, "roll_no": r.roll_no, "name": r.name, "email": r.email, "dept": dept_map.get(r.dept_id).code if r.dept_id in dept_map else "", "department_name": dept_map.get(r.dept_id).name if r.dept_id in dept_map else "",
        "program": program_map.get(r.program_id).name if r.program_id in program_map else "", "program_code": program_map.get(r.program_id).code if r.program_id in program_map else "",
        "batch": r.batch, "semester": r.semester, "section": r.section,
        "group": placement_by_student.get(r.id).group_name if placement_by_student.get(r.id) else "",
        "campus": r.campus, "cgpa": r.cgpa,
        "status": r.status, "hosteller": r.hosteller, "scholarship": r.scholarship,
        "attendance_pct": round(100 * attendance_by_student[r.id][1] / attendance_by_student[r.id][0], 1) if r.id in attendance_by_student else None,
        "current_backlogs": backlogs[r.id]["current"], "backlog_status": "Outstanding" if backlogs[r.id]["current"] else ("Cleared" if backlogs[r.id]["cleared"] else "No history"),
    } for r in rows], "total": total, "page": page, "page_size": page_size,
        "total_pages": max(1, (total + page_size - 1) // page_size),
        "filter_options": {
            "academic_years": sorted({_academic_year_label(row.batch) for row in scoped_students if row.batch}, reverse=True),
            "programs": sorted({(program_map[row.program_id].code, program_map[row.program_id].name) for row in scoped_students if row.program_id in program_map}, key=lambda item: item[1]),
            "departments": sorted({(dept_map[row.dept_id].code, dept_map[row.dept_id].name) for row in scoped_students if row.dept_id in dept_map}, key=lambda item: item[1]),
            "study_years": sorted({(row.semester + 1) // 2 for row in scoped_students if row.semester}),
            "semesters": sorted({row.semester for row in scoped_students if row.semester}),
            "sections": sorted({row.section for row in scoped_students if row.section}),
        },
        "departments": [
            {"code": code, "name": name, "count": sum(1 for student in scoped_students if student.dept_id in dept_map and dept_map[student.dept_id].code == code)}
            for code, name in sorted({(dept_map[row.dept_id].code, dept_map[row.dept_id].name) for row in scoped_students if row.dept_id in dept_map}, key=lambda item: item[1])
        ],
        "summary": {"all_students": total,
                    "provisional_students": sum(1 for student in scoped_students if student.status == "provisional"),
                    "active_students": sum(1 for student in scoped_students if student.status == "active"),
                    **risk_summary},
        "can_add": can(s, ctx, "students", "add"),
        "can_edit": can(s, ctx, "students", "edit")}


@router.get("/students/dashboard-summary")
def student_dashboard_summary(ctx=Depends(auth), s=Depends(db)):
    """Role-safe counts for all dashboards; records require Student-module access."""
    students_query = _student_scope(_real_students(s.query(D.Student).filter(D.Student.tenant_id == ctx["tenant_id"])), ctx)
    payload = {
        "total_students": students_query.count(),
        "provisional_students": students_query.filter(D.Student.status == "provisional").count(),
        "active_students": students_query.filter(D.Student.status == "active").count(),
        "can_view_student_records": can(s, ctx, "students", "view"),
        "recent_students": [],
    }
    if not payload["can_view_student_records"]:
        return payload

    rows = students_query.order_by(D.Student.id.desc()).limit(10).all()
    programs = {row.id: row for row in s.query(D.Program).filter_by(tenant_id=ctx["tenant_id"]).all()}
    placements = _admission_placement_map(s, [row.id for row in rows])
    payload["recent_students"] = [{
        "id": row.id, "roll_no": row.roll_no, "name": row.name,
        "programme": programs[row.program_id].name if row.program_id in programs else "",
        "campus": row.campus, "section": row.section,
        "group": placements[row.id].group_name if placements.get(row.id) else "",
        "status": row.status,
    } for row in rows]
    return payload


@router.get("/students/{student_id}/profile")
def student_profile(student_id: str, ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "students", "view")[0])
    student = _student_scope(_real_students(s.query(D.Student)), ctx).filter(D.Student.id == student_id).first()
    if not student:
        raise HTTPException(404, "Student was not found in your authorized campus")
    department = s.query(D.Department).get(student.dept_id)
    program = s.query(D.Program).get(student.program_id)
    attendance = s.query(D.AttendanceRecord).filter(D.AttendanceRecord.student_id == student.id).all()
    attendance_pct = round(100 * sum(1 for row in attendance if row.present) / len(attendance), 1) if attendance else None
    enrollments = s.query(D.Enrollment).filter(D.Enrollment.student_id == student.id).all()
    placement = _admission_placement_map(s, [student.id]).get(student.id)
    sections = {row.id: row for row in s.query(D.Section).filter(D.Section.id.in_([e.section_id for e in enrollments])).all()} if enrollments else {}
    marks = s.query(D.Mark).filter(D.Mark.student_id == student.id).all()
    backlog = _backlog_summary(s, [student.id])[student.id]
    return {"student": {"id": student.id, "name": student.name, "roll_no": student.roll_no, "email": student.email,
            "campus": student.campus, "department": department.name if department else "", "department_code": department.code if department else "",
            "program": program.name if program else "", "program_code": program.code if program else "", "semester": student.semester,
            "study_year": (student.semester + 1) // 2, "section": student.section,
            "group": placement.group_name if placement else "", "status": student.status, "cgpa": student.cgpa,
            "attendance_pct": attendance_pct, "current_backlogs": backlog["current"], "cleared_backlogs": backlog["cleared"]},
            "attendance": [{"date": row.on_date.isoformat(), "present": row.present} for row in attendance],
            "enrollments": [{"section": sections[e.section_id].section_code if e.section_id in sections else "", "term": sections[e.section_id].term if e.section_id in sections else "", "status": e.status, "grade": e.grade} for e in enrollments],
            "marks": [{"assessment_id": row.assessment_id, "score": row.score, "entered_at": row.entered_at.isoformat() if row.entered_at else None} for row in marks],
            "backlog_history": [{"academic_year": row.academic_year, "semester": row.semester, "subject_code": row.subject_code, "subject_title": row.subject_title, "attempt": row.attempt, "outcome": row.outcome, "source": row.source} for row in backlog["history"]],
            "limitations": {"backlogs": "Development sample results are included only where labelled development_sample.", "welfare": "Unavailable: student-linked welfare records are not modelled."}}


@router.post("/students")
def add_student(body: StudentIn, ctx=Depends(auth), s=Depends(db)):
    dec, verb = gate(s, ctx, "students", "add")
    require(dec)
    d = s.query(D.Department).filter(D.Department.code == body.dept_code).first()
    if not d:
        raise HTTPException(400, "Unknown department")
    prog = s.query(D.Program).filter(D.Program.dept_id == d.id,
                                     D.Program.level == body.program_level).first()
    sid = uid()
    roll = body.roll_no or f"{body.batch[2:]}{body.dept_code}{s.query(D.Student).count()+1:03d}"
    s.add(D.Student(id=sid, tenant_id=TENANT, roll_no=roll, name=body.name,
                    email=body.email.strip(), program_id=prog.id if prog else None,
                    dept_id=d.id, batch=body.batch, semester=body.semester,
                    section="A", status="active", cgpa=0.0))
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "student.create",
                f"student:{sid}", "", "active", f"Admitted {body.name} ({roll})")
    return {"id": sid, "roll_no": roll, "decision": dec.as_dict()}


# --------------------------------------------------------------------------- #
#  FACULTY ALLOCATION & TIMETABLE READINESS
# --------------------------------------------------------------------------- #
class FacultyAllocationProposalIn(BaseModel):
    section_id: str
    faculty_person_id: str
    rationale: str = ""


@router.get("/academics/allocation/proposals")
def allocation_proposals(ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "academics", "view", governance=True)[0])
    q = scoped_academic_query(s, D.AcademicProposal, ctx).filter(D.AcademicProposal.proposal_type == "allocation")
    if ctx["office_n"] != 6: q = q.filter(D.AcademicProposal.scope_ref == (actor_department_id(s, ctx) or "__no_scope__"))
    return {"proposals": [_proposal_payload(s, row) for row in q.order_by(desc(D.AcademicProposal.updated_at)).all()], "can_propose": ctx["office_n"] in {10, 17}, "can_decide": ctx["office_n"] == 6}


@router.get("/academics/allocation/proposals/{proposal_id}")
def allocation_proposal_detail(proposal_id: str, ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "academics", "view", governance=True)[0])
    proposal = require_academic_object(s, ctx, s.get(D.AcademicProposal, proposal_id), "read", "Allocation proposal")
    if proposal.proposal_type != "allocation": raise HTTPException(404, "Allocation proposal not found")
    return {"proposal": _proposal_payload(s, proposal)}


@router.post("/academics/allocation/proposals")
def create_allocation_proposal(body: FacultyAllocationProposalIn, ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "academics", "view", governance=True)[0])
    if ctx["office_n"] not in {10, 17}: raise HTTPException(403, "Only HOD or Academic Coordinator can propose allocations")
    section = require_academic_object(s, ctx, s.get(D.Section, body.section_id), "create", "Section")
    faculty = require_academic_object(s, ctx, s.get(D.StaffMember, body.faculty_person_id), "create", "Faculty member")
    if not section or not faculty: raise HTTPException(404, "Section or faculty member not found")
    if faculty.dept_id != section.dept_id:
        raise HTTPException(403, "Faculty member is outside the section department scope")
    if faculty.status != "active" or faculty.office_n not in {10, 11, 12, 13, 14}:
        raise HTTPException(422, "Choose an active teaching faculty member")
    if s.query(D.AcademicProposal).filter(D.AcademicProposal.tenant_id == ctx["tenant_id"], D.AcademicProposal.section_id == section.id,
            D.AcademicProposal.proposal_type == "allocation", D.AcademicProposal.state.in_({"DRAFT", "SUBMITTED", "RESUBMITTED", "RETURNED"})).first():
        raise HTTPException(409, "An allocation proposal is already pending for this subject class")
    payload = {"section_id": section.id, "faculty_person_id": faculty.id, "term": section.term, "course_id": section.course_id}
    course = s.get(D.Course, section.course_id)
    now = datetime.utcnow(); proposal = D.AcademicProposal(id=uid(), tenant_id=TENANT, proposal_type="allocation", title=f"Faculty allocation for {section.section_code}", scope_level="department", scope_ref=section.dept_id, school_id=section.school_id, dept_id=section.dept_id, program_id=getattr(course, "program_id", None), section_id=section.id, state="DRAFT", version_no=1, submitted_by=ctx["sub"], submitted_office_n=ctx["office_n"], assigned_to_office_n=6, due_at=now + timedelta(days=5), created_at=now, updated_at=now)
    s.add(proposal); s.flush(); s.add(D.AcademicProposalVersion(id=uid(), tenant_id=TENANT, proposal_id=proposal.id, version_no=1, payload_json=json.dumps(payload), rationale=body.rationale.strip(), created_by=ctx["sub"])); _proposal_event(s, proposal, ctx, "", "DRAFT", body.rationale); write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "academic.allocation.proposal.create", f"academic_proposal:{proposal.id}", "", "DRAFT", body.rationale, commit=False); s.commit()
    return {"proposal": _proposal_payload(s, proposal)}


@router.post("/academics/allocation/proposals/{proposal_id}/submit")
def submit_allocation_proposal(proposal_id: str, body: AcademicProposalTransitionIn, ctx=Depends(auth), s=Depends(db)):
    proposal = require_academic_object(s, ctx, s.get(D.AcademicProposal, proposal_id), "submit", "Allocation proposal")
    if not proposal or proposal.proposal_type != "allocation": raise HTTPException(404, "Allocation proposal not found")
    if proposal.submitted_by != ctx["sub"] or proposal.state not in {"DRAFT", "RETURNED"} or proposal.status_version != body.expected_status_version: raise HTTPException(409, "Proposal cannot be submitted")
    previous=proposal.state; proposal.state="RESUBMITTED" if previous == "RETURNED" else "SUBMITTED"; proposal.status_version += 1; proposal.updated_at=datetime.utcnow(); _proposal_event(s, proposal, ctx, previous, proposal.state, body.reason); dean=s.query(User).filter(User.office_n==6, User.tenant_id==proposal.tenant_id).first()
    if dean: _proposal_notice(s, dean.id, "Faculty allocation decision required", f"{proposal.title} ({proposal.id}) for section {proposal.section_id}. Review the submitted version {proposal.version_no}.")
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "academic.allocation.proposal.submit", f"academic_proposal:{proposal.id}", previous, proposal.state, body.reason, commit=False); s.commit(); return {"proposal": _proposal_payload(s, proposal)}


@router.post("/academics/allocation/proposals/{proposal_id}/decision/{decision}")
def decide_allocation_proposal(proposal_id: str, decision: str, body: AcademicProposalTransitionIn, ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "academics", "approve_proposal" if decision.lower() == "approve" else "reject_proposal")[0])
    proposal=require_academic_object(s, ctx, s.query(D.AcademicProposal).filter(D.AcademicProposal.id == proposal_id).with_for_update().first(), "approve", "Allocation proposal")
    if proposal.submitted_by == ctx["sub"]:
        raise HTTPException(403, "Proposal submitter cannot approve or reject their own proposal")
    if not proposal or proposal.proposal_type != "allocation" or proposal.state not in {"SUBMITTED", "RESUBMITTED"}: raise HTTPException(409, "Invalid allocation proposal")
    if proposal.status_version != body.expected_status_version: raise HTTPException(409, "Proposal changed; reload before deciding")
    target={"approve":"APPROVED","reject":"REJECTED","return":"RETURNED"}.get(decision.lower())
    if not target: raise HTTPException(422, "Unsupported allocation decision")
    validate_transition(s, proposal, target, body.expected_status_version, ctx, body.reason)
    claim_proposal_transition(s, proposal, body.expected_status_version, {"SUBMITTED", "RESUBMITTED"})
    previous=proposal.state; proposal.state=target; proposal.status_version += 1; proposal.updated_at=datetime.utcnow()
    if target=="APPROVED":
        payload=json.loads(_proposal_version(s, proposal).payload_json); section=s.get(D.Section,payload["section_id"]); faculty=s.get(D.StaffMember,payload["faculty_person_id"])
        if not section or not faculty: raise HTTPException(409, "Allocation target no longer exists")
        offering = s.get(D.CourseOffering, section.offering_id) if section.offering_id else None
        course = s.get(D.Course, section.course_id)
        if faculty.status != "active" or faculty.dept_id != section.dept_id or faculty.office_n not in {10, 11, 12, 13, 14}:
            raise HTTPException(409, "The proposed faculty member is no longer eligible for this department")
        section.faculty_person_id=faculty.id
        for entry in s.query(D.TimetableEntry).filter_by(tenant_id=section.tenant_id, section_id=section.id, status="active").all():
            _validate_existing_timetable_entry(s, entry, section)
        s.add(D.FacultyAllocation(id=uid(),tenant_id=TENANT,offering_id=section.offering_id,section_id=section.id,faculty_person_id=faculty.id,term=section.term,workload_units=1,status="APPROVED",proposal_id=proposal.id,created_by=proposal.submitted_by,approved_by=ctx["sub"],created_at=datetime.utcnow(),updated_at=datetime.utcnow()))
        # TeachingAllocation is the authoritative time-bound record consumed by
        # professor workspaces and session generation. Create it as part of the
        # approval transaction; relying on a later seed/restart would leave a
        # newly approved section operationally incomplete.
        active_allocations = s.query(D.TeachingAllocation).filter(
            D.TeachingAllocation.section_id == section.id,
            D.TeachingAllocation.status == "active",
        ).all()
        teaching_allocation = next((row for row in active_allocations if row.faculty_id == faculty.id), None)
        for row in active_allocations:
            if row is not teaching_allocation:
                row.status = "inactive"
                row.updated_at = datetime.utcnow()
        if teaching_allocation is None:
            teaching_allocation = D.TeachingAllocation(
                id=f"alloc_proposal_{proposal.id}", tenant_id=TENANT,
                faculty_id=faculty.id, course_id=section.course_id,
                section_id=section.id,
            )
            s.add(teaching_allocation)
        teaching_allocation.academic_year = offering.academic_year if offering else ""
        teaching_allocation.term = section.term or (offering.term if offering else "")
        teaching_allocation.allocation_type = "primary"
        teaching_allocation.lecture_hours = float(course.credits if course else 0)
        teaching_allocation.lab_hours = 0
        teaching_allocation.tutorial_hours = 0
        teaching_allocation.workload_units = float(course.credits if course else 1)
        teaching_allocation.assigned_by = actor_name(s, ctx)
        teaching_allocation.effective_from = offering.course_start_date if offering else None
        teaching_allocation.effective_to = offering.expected_completion_date if offering else None
        teaching_allocation.status = "active"
        teaching_allocation.updated_at = datetime.utcnow()
        proposal.implementation_ref=section.id
    _proposal_event(s, proposal, ctx, previous, target, body.reason)
    submitter = s.get(User, proposal.submitted_by)
    if submitter:
        _proposal_notice(s, submitter.id, f"Faculty allocation {target.lower()}", f"Proposal {proposal.id} for section {proposal.section_id} is {target.lower()}. {body.reason.strip()}", "info" if target == "APPROVED" else "action")
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "academic.allocation.proposal.decision", f"academic_proposal:{proposal.id}", previous, target, body.reason, commit=False); s.commit(); return {"proposal": _proposal_payload(s, proposal)}


@router.get("/academics/timetable/readiness")
def timetable_readiness(ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "academics", "view", governance=True)[0]); resolve_decision, _ = gate(s, ctx, "academics", "resolve_exception"); sections=scoped_academic_query(s, D.Section, ctx).all(); entries=s.query(D.TimetableEntry).filter(D.TimetableEntry.tenant_id == ctx["tenant_id"], D.TimetableEntry.section_id.in_([section.id for section in sections]), D.TimetableEntry.status=="active").all(); staff={x.id:x for x in s.query(D.StaffMember).filter(D.StaffMember.tenant_id == ctx["tenant_id"]).all()}; out=[]
    for section in sections:
        slots=[x for x in entries if x.section_id==section.id]
        if not section.faculty_person_id: out.append({"kind":"UNASSIGNED_FACULTY","severity":"critical","section_id":section.id,"message":f"Section {section.section_code} has no faculty assignment"})
        for i,a in enumerate(slots):
            for b in slots[i+1:]:
                if a.day_of_week==b.day_of_week and a.start_time < b.end_time and b.start_time < a.end_time: out.append({"kind":"SECTION_CLASH","severity":"critical","section_id":section.id,"message":"Overlapping timetable slots"})
    for i,a in enumerate(entries):
        sa=s.get(D.Section,a.section_id)
        for b in entries[i+1:]:
            sb=s.get(D.Section,b.section_id)
            if sa and sb and a.day_of_week==b.day_of_week and a.start_time < b.end_time and b.start_time < a.end_time and a.room and a.room==b.room: out.append({"kind":"ROOM_CLASH","severity":"critical","section_id":sa.id,"message":f"Room {a.room} is double-booked"})
    unique_out = []
    seen_keys = set()
    for item in out:
        exception_key = f"ttx_{item['kind'].lower()}_{item.get('section_id') or 'global'}"
        if exception_key not in seen_keys:
            seen_keys.add(exception_key)
            unique_out.append(item)
    out = unique_out
    seen_exception_keys = set()
    for item in out:
        key=f"ttx_{item['kind'].lower()}_{item.get('section_id') or 'global'}"
        if key in seen_exception_keys:
            continue
        seen_exception_keys.add(key)
        existing=s.get(D.TimetableException,key)
        if existing is None:
            s.add(D.TimetableException(id=key,tenant_id=TENANT,section_id=item.get('section_id'),kind=item['kind'],severity=item['severity'],message=item['message']))
        elif existing.status != "RESOLVED":
            existing.message=item['message']; existing.severity=item['severity']; existing.detected_at=datetime.utcnow(); existing.status="OPEN"
    s.commit()
    persisted=[]
    for item in out:
        key=f"ttx_{item['kind'].lower()}_{item.get('section_id') or 'global'}"
        if any(x["id"] == key for x in persisted):
            continue
        row=s.get(D.TimetableException,key); persisted.append({**item,"id":row.id,"status":row.status})
    return {"exceptions": persisted, "summary":{"open":len(persisted),"critical":sum(1 for x in persisted if x["severity"]=="critical")}, "can_decide":resolve_decision.outcome in ("ALLOW", "ESCALATE"), "decision":resolve_decision.as_dict()}


def academic_quality_risk_snapshot(s, ctx):
    """Compute the current scoped risks and give each one a stable workflow key."""
    departments=scoped_academic_query(s, D.Department, ctx).all(); result=[]
    for dept in departments:
        students=s.query(D.Student).filter(D.Student.tenant_id == ctx["tenant_id"], D.Student.dept_id==dept.id).all(); sections=s.query(D.Section).filter(D.Section.tenant_id == ctx["tenant_id"], D.Section.dept_id==dept.id).all()
        avg=round(sum(float(x.cgpa or 0) for x in students)/len(students),2) if students else None
        unassigned=sum(1 for x in sections if not x.faculty_person_id)
        if (avg is not None and avg < 6.5) or unassigned:
            severity = "critical" if (avg is not None and avg < 5.5) or unassigned >= 3 else "high" if (avg is not None and avg < 6.0) or unassigned >= 2 else "medium"
            result.append({"source_key":f"academic_readiness:department:{dept.id}","scope_level":"department","scope_ref":dept.id,"department":dept.name,"metric_key":"academic_readiness","metric_value":avg,"threshold":6.5,"severity":severity,"deviation":f"Average CGPA {avg if avg is not None else 'N/A'}; {unassigned} unassigned sections"})
    return result


@router.get("/academics/quality/risks")
def academic_quality_risks(ctx=Depends(auth), s=Depends(db)):
    # Campus Head receives the same read-only, campus-scoped risk register as
    # the reference portal.  Mutation remains in the governance review APIs.
    if ctx.get("office_n") == 3:
        _principal_campus(ctx)
        require(gate(s, ctx, "analytics", "view")[0])
    else:
        require(gate(s, ctx, "academics", "view", governance=True)[0])
    return {"risks":academic_quality_risk_snapshot(s, ctx),"generated_at":datetime.utcnow().isoformat()}


@router.get("/campus/risks")
def campus_head_risks(ctx=Depends(auth), s=Depends(db)):
    # Compatibility alias for the former indicator endpoint.
    return list_risks(ctx=ctx, s=s)


class CampusReportIn(BaseModel):
    report_type: str = Field(min_length=3, max_length=80)
    period_start: date
    period_end: date
    title: str = Field(min_length=3, max_length=500)
    expected_version: int | None = Field(default=None, ge=1)


class CampusReportDecisionIn(BaseModel):
    action: str = Field(min_length=1, max_length=20)
    reason: str = Field(min_length=3, max_length=4000)
    expected_version: int = Field(ge=1)


def _campus_head_scope(s, ctx):
    if ctx.get("office_n") != 3:
        raise HTTPException(403, "Campus Head authority required")
    campus = _principal_campus(ctx)
    row = (s.query(OrgScope).filter(OrgScope.tenant_id == ctx["tenant_id"], OrgScope.level == "campus",
                                    or_(OrgScope.id == campus, OrgScope.name == campus)).first())
    if not row:
        raise HTTPException(403, "A canonical campus scope is required")
    return row


CAMPUS_LEADERSHIP_OFFICES = frozenset({3, 4, 5, 6, 7, 8, 9, 10})


@router.get("/campus-leadership")
def campus_leadership(ctx=Depends(auth), s=Depends(db)):
    if ctx.get("office_n") != 3:
        raise HTTPException(403, "Campus leadership is available only to Campus Head offices")
    require(gate(s, ctx, "analytics", "view")[0])
    campus = _campus_head_scope(s, ctx)
    now = datetime.utcnow()
    memberships = (s.query(AuthorityMembership)
                   .filter(AuthorityMembership.tenant_id == ctx["tenant_id"],
                           AuthorityMembership.org_scope_id == campus.id,
                           AuthorityMembership.office_n.in_(CAMPUS_LEADERSHIP_OFFICES),
                           AuthorityMembership.status == "active",
                           AuthorityMembership.active_from <= now,
                           or_(AuthorityMembership.active_to.is_(None), AuthorityMembership.active_to >= now))
                   .order_by(AuthorityMembership.office_n, AuthorityMembership.created_at, AuthorityMembership.id).all())
    user_ids = [membership.user_id for membership in memberships]
    users = {user.id: user for user in s.query(User).filter(User.tenant_id == ctx["tenant_id"], User.id.in_(user_ids)).all()} if user_ids else {}
    person_ids = [user.person_id for user in users.values() if user.person_id]
    persons = {person.id: person for person in s.query(Person).filter(Person.tenant_id == ctx["tenant_id"], Person.id.in_(person_ids)).all()} if person_ids else {}
    # Staff records do not own authority. They only enrich a valid membership,
    # and their tenant/campus label is checked before use.
    staff_by_user = {row.user_id: row for row in s.query(D.StaffMember).filter(
        D.StaffMember.tenant_id == ctx["tenant_id"], D.StaffMember.campus == campus.name,
        D.StaffMember.user_id.in_(user_ids)).all()} if user_ids else {}
    departments = {row.id: row for row in s.query(D.Department).filter(D.Department.tenant_id == ctx["tenant_id"], D.Department.campus == campus.name).all()}
    members = []
    for membership in memberships:
        user = users.get(membership.user_id)
        if not user:
            continue
        person, staff = persons.get(user.person_id), staff_by_user.get(user.id)
        department = departments.get(staff.dept_id) if staff and staff.dept_id else None
        members.append({
            "id": membership.id, "user_id": user.id, "office_n": membership.office_n,
            "office": office(membership.office_n)["name"], "role": user.role or "",
            "name": person.name if person else (staff.name if staff else user.username),
            "email": (person.email if person and person.email else (staff.email if staff else "")),
            "phone": (person.contact if person and person.contact else (staff.phone if staff else "")),
            "employee_id": staff.emp_id if staff else "", "designation": staff.designation if staff else "",
            "department": department.name if department else "", "department_code": department.code if department else "",
            "status": "active", "campus": campus.name, "campus_scope_id": campus.id,
            "joining_date": staff.date_joined.isoformat() if staff and staff.date_joined else None,
        })
    return {"members": members, "campus_scope_id": campus.id, "data_status": "available"}


@router.get("/risks/summary")
def campus_head_risk_summary(ctx=Depends(auth), s=Depends(db)):
    """Authoritative Campus Head risk counters for the overview dashboard.

    Risk totals must come from the campus-bound risk register, never a
    tenant-wide aggregate or a client-supplied campus label.
    """
    scope = _campus_head_scope(s, ctx)
    rows = (s.query(D.RiskRecord)
            .filter(D.RiskRecord.tenant_id == ctx["tenant_id"],
                    D.RiskRecord.campus_scope_id == scope.id).all())
    active = [row for row in rows if (row.status or "OPEN").upper() not in {"RESOLVED", "CLOSED"}]
    now = datetime.utcnow()
    return {"summary": {
        "open": len(active),
        "high_critical": sum(1 for row in active if (row.severity or "").upper() in {"HIGH", "CRITICAL"}),
        "overdue_actions": sum(1 for row in active if row.due_at and row.due_at < now),
        "escalated": sum(1 for row in active if row.escalated_at is not None),
        "resolved": sum(1 for row in rows if (row.status or "").upper() == "RESOLVED"),
        "available": True,
    }}


RISK_CATEGORIES = {"Academic", "Student", "Faculty/Workforce", "Finance", "Infrastructure", "Operations", "Compliance", "Safety", "Administration"}
RISK_LEVELS = {"LOW", "MEDIUM", "HIGH", "CRITICAL"}


def _risk_gate(s, ctx):
    if ctx.get("office_n") != 3:
        raise HTTPException(403, "Campus Head authority required")
    require(gate(s, ctx, "analytics", "view")[0])
    return _campus_head_scope(s, ctx)


def _risk_datetime(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        raise HTTPException(422, "Use a valid ISO date/time")


def _risk_owner_ids(s, ctx, scope):
    now = datetime.utcnow()
    return {row.user_id for row in s.query(AuthorityMembership).filter(
        AuthorityMembership.tenant_id == ctx["tenant_id"], AuthorityMembership.org_scope_id == scope.id,
        AuthorityMembership.status == "active", AuthorityMembership.active_from <= now,
        or_(AuthorityMembership.active_to.is_(None), AuthorityMembership.active_to >= now)).all()}


def _risk_row(s, ctx, risk_id, scope=None):
    scope = scope or _risk_gate(s, ctx)
    row = s.query(D.RiskRecord).filter(D.RiskRecord.id == risk_id, D.RiskRecord.tenant_id == ctx["tenant_id"], D.RiskRecord.campus_scope_id == scope.id).first()
    if not row:
        raise HTTPException(404, "Risk not found")
    return row, scope


def _risk_payload(s, row):
    actions = s.query(D.RiskCorrectiveAction).filter(D.RiskCorrectiveAction.tenant_id == row.tenant_id, D.RiskCorrectiveAction.risk_id == row.id).order_by(D.RiskCorrectiveAction.created_at).all()
    return {"id": row.id, "campus_scope_id": row.campus_scope_id, "title": row.title, "description": row.description,
            "category": row.category, "severity": row.severity, "likelihood": row.likelihood, "impact": row.impact,
            "priority": row.priority, "owner_id": row.owner_id, "status": row.status, "due_at": row.due_at.isoformat() if row.due_at else None,
            "escalated_at": row.escalated_at.isoformat() if row.escalated_at else None, "escalation_reason": row.escalation_reason,
            "resolution_notes": row.resolution_notes, "version_no": row.version_no,
            "actions": [{"id": a.id, "description": a.description, "owner_id": a.owner_id, "due_at": a.due_at.isoformat() if a.due_at else None,
                         "status": a.status, "completion_note": a.completion_note, "overdue": bool(a.due_at and a.due_at < datetime.utcnow() and a.status not in {"VERIFIED"})} for a in actions],
            "allowed_actions": {"edit": row.status != "CLOSED", "resolve": row.status in {"OPEN", "IN_PROGRESS"},
                                "close": row.status == "RESOLVED" and all(a.status == "VERIFIED" for a in actions),
                                "escalate": row.status != "CLOSED" and not row.escalated_at and (row.severity in {"HIGH", "CRITICAL"} or bool(row.due_at and row.due_at < datetime.utcnow()))}}


class RiskIn(BaseModel):
    title: str = Field(min_length=1, max_length=500)
    description: str = ""
    category: str
    severity: str
    likelihood: str
    impact: str
    priority: str
    owner_id: str | None = None
    due_at: str | None = None
    expected_version: int | None = None


class RiskActionIn(BaseModel):
    description: str = Field(min_length=1)
    owner_id: str | None = None
    due_at: str | None = None


class RiskReasonIn(BaseModel):
    reason: str = Field(min_length=1)
    resolution_notes: str = ""


ESCALATION_CATEGORIES = {"Academic", "Operations", "Student Services", "Infrastructure", "Compliance", "Safety", "Finance", "People"}
ESCALATION_PRIORITIES = {"LOW", "NORMAL", "HIGH", "CRITICAL"}


class CampusEscalationIn(BaseModel):
    risk_id: str = Field(min_length=1, max_length=80)
    reason: str = Field(min_length=10, max_length=5000)


def _escalation_payload(s, row):
    workflow = (s.query(WorkflowInstance)
                .filter(WorkflowInstance.tenant_id == row.tenant_id,
                        WorkflowInstance.source_type == "campus_escalation",
                        WorkflowInstance.source_id == row.id)
                .order_by(desc(WorkflowInstance.updated_at)).first())
    return {
        "id": row.id, "reference": row.id, "title": row.title, "category": row.source_type,
        "priority": row.priority, "reason": row.reason, "campus": row.campus,
        "destination": "Principal", "destination_office_n": row.destination_office_n,
        "status": row.status, "workflow_id": workflow.id if workflow else "",
        "workflow_state": workflow.state if workflow else "",
        "workflow_version": workflow.version_no if workflow else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def _notify_principal_escalation(s, ctx, scope, workflow):
    """Target the active Principal appointment for this campus, never a tenant-wide role."""
    now = datetime.utcnow()
    principals = s.query(AuthorityMembership).filter(
        AuthorityMembership.tenant_id == ctx["tenant_id"],
        AuthorityMembership.org_scope_id == scope.id,
        AuthorityMembership.office_n == 4,
        AuthorityMembership.status == "active",
        AuthorityMembership.active_from <= now,
        or_(AuthorityMembership.active_to.is_(None), AuthorityMembership.active_to >= now),
    ).all()
    for principal in principals:
        notify(s, principal.user_id, "Action needed: Campus escalation",
               f"{workflow.title}; workflow {workflow.id}; awaiting Principal", "action")


def _submit_risk_escalation(s, ctx, scope, risk, reason):
    """Create the one governed escalation for an eligible campus risk."""
    if risk.status in {"RESOLVED", "CLOSED"}:
        raise HTTPException(409, "Resolved or closed risks cannot be escalated")
    if risk.escalated_at:
        raise HTTPException(409, "This risk already has an escalation record")
    row = D.EscalationRecord(
        id=uid(), tenant_id=ctx["tenant_id"], campus=scope.name, source_type="risk",
        source_ref=risk.id, title=risk.title, reason=reason, priority=risk.severity,
        destination_office_n=4, status="SUBMITTED", created_by=ctx["sub"],
    )
    workflow = WorkflowInstance(
        id=uid(), tenant_id=ctx["tenant_id"], process_key="campus_escalation",
        label="Campus escalation", office_n=3, title=risk.title, state="submitted",
        initiator_id=ctx["sub"], initiator_name=actor_name(s, ctx), current_stage=1,
        scope_level="campus", scope_ref=scope.name, source_type="campus_escalation",
        source_id=row.id, version_no=1,
    )
    risk.escalated_at = datetime.utcnow()
    risk.escalated_by = ctx["sub"]
    risk.escalation_destination = "Principal"
    risk.escalation_reason = reason
    risk.escalation_workflow_id = workflow.id
    risk.version_no = (risk.version_no or 1) + 1
    s.add_all([row, workflow])
    # See the comment below: this establishes the FK parent before its event.
    s.flush()
    s.add(D.EscalationEvent(id=uid(), tenant_id=ctx["tenant_id"], escalation_id=row.id,
                             actor_id=ctx["sub"], event_type="SUBMITTED", reason=reason,
                             previous_status="DRAFT", new_status="SUBMITTED"))
    return row, workflow


@router.post("/escalations")
def create_campus_escalation(body: CampusEscalationIn, ctx=Depends(auth), s=Depends(db)):
    """Submit a campus-owned escalation to the scoped Principal approval inbox."""
    scope = _risk_gate(s, ctx)
    risk = (s.query(D.RiskRecord).filter(D.RiskRecord.id == body.risk_id,
            D.RiskRecord.tenant_id == ctx["tenant_id"], D.RiskRecord.campus_scope_id == scope.id)
            .with_for_update().first())
    if not risk:
        raise HTTPException(404, "Related campus risk was not found")
    reason = body.reason.strip()
    row, workflow = _submit_risk_escalation(s, ctx, scope, risk, reason)
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), 3, "campus_escalation.submit",
                f"escalation:{row.id}", "DRAFT", "SUBMITTED", reason)
    _notify_principal_escalation(s, ctx, scope, workflow)
    s.commit()
    return {"escalation": _escalation_payload(s, row), "workflow_id": workflow.id}


@router.post("/escalations/{escalation_id}/resubmit")
def resubmit_campus_escalation(escalation_id: str, body: RiskReasonIn, ctx=Depends(auth), s=Depends(db)):
    """Resubmit a returned escalation as the same record with a new workflow version."""
    scope = _risk_gate(s, ctx)
    row = (s.query(D.EscalationRecord).filter(D.EscalationRecord.id == escalation_id,
            D.EscalationRecord.tenant_id == ctx["tenant_id"], D.EscalationRecord.campus == scope.name)
           .with_for_update().first())
    if not row:
        raise HTTPException(404, "Escalation not found")
    if row.status != "FOLLOW_UP":
        raise HTTPException(409, "Only a returned escalation can be resubmitted")
    workflow = (s.query(WorkflowInstance).filter(WorkflowInstance.tenant_id == ctx["tenant_id"],
                WorkflowInstance.source_type == "campus_escalation", WorkflowInstance.source_id == row.id)
                .with_for_update().order_by(desc(WorkflowInstance.updated_at)).first())
    if not workflow:
        raise HTTPException(409, "Escalation workflow is missing")
    previous = row.status
    row.reason = body.reason.strip()
    row.status = "SUBMITTED"
    workflow.state, workflow.current_stage = "submitted", 1
    workflow.version_no = (workflow.version_no or 1) + 1
    workflow.updated_at = datetime.utcnow()
    s.add(D.EscalationEvent(id=uid(), tenant_id=ctx["tenant_id"], escalation_id=row.id,
                             actor_id=ctx["sub"], event_type="RESUBMITTED", reason=row.reason,
                             previous_status=previous, new_status="SUBMITTED"))
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), 3, "campus_escalation.resubmit",
                f"escalation:{row.id}", previous, "SUBMITTED", row.reason)
    _notify_principal_escalation(s, ctx, scope, workflow)
    s.commit()
    return {"escalation": _escalation_payload(s, row), "workflow_id": workflow.id}


def _validate_risk_input(body, s, ctx, scope):
    if body.category not in RISK_CATEGORIES:
        raise HTTPException(422, "Choose a valid risk category")
    for key in ("severity", "likelihood", "impact", "priority"):
        if str(getattr(body, key) or "").upper() not in RISK_LEVELS:
            raise HTTPException(422, f"{key.capitalize()} must be LOW, MEDIUM, HIGH, or CRITICAL")
    if body.owner_id and body.owner_id not in _risk_owner_ids(s, ctx, scope):
        raise HTTPException(422, "Risk owner must hold an active appointment in this campus")


@router.get("/risks")
def list_risks(status: str = "", severity: str = "", category: str = "", owner_id: str = "", ctx=Depends(auth), s=Depends(db)):
    scope = _risk_gate(s, ctx)
    query = s.query(D.RiskRecord).filter(D.RiskRecord.tenant_id == ctx["tenant_id"], D.RiskRecord.campus_scope_id == scope.id)
    if status: query = query.filter(D.RiskRecord.status == status.upper())
    if severity: query = query.filter(D.RiskRecord.severity == severity.upper())
    if category: query = query.filter(D.RiskRecord.category == category)
    if owner_id: query = query.filter(D.RiskRecord.owner_id == owner_id)
    return {"risks": [_risk_payload(s, row) for row in query.order_by(desc(D.RiskRecord.updated_at)).all()]}


@router.get("/risks/owners")
def risk_owners(ctx=Depends(auth), s=Depends(db)):
    scope = _risk_gate(s, ctx); ids = _risk_owner_ids(s, ctx, scope)
    users = s.query(User).filter(User.tenant_id == ctx["tenant_id"], User.id.in_(ids)).all() if ids else []
    return {"owners": [{"id": user.id, "name": actor_name(s, {**ctx, "sub": user.id}), "office_n": user.office_n} for user in users]}


@router.get("/risks/{risk_id}")
def get_risk(risk_id: str, ctx=Depends(auth), s=Depends(db)):
    row, _ = _risk_row(s, ctx, risk_id)
    return {"risk": _risk_payload(s, row)}


@router.post("/risks")
def create_risk(body: RiskIn, ctx=Depends(auth), s=Depends(db)):
    scope = _risk_gate(s, ctx); _validate_risk_input(body, s, ctx, scope)
    row = D.RiskRecord(id=uid(), tenant_id=ctx["tenant_id"], campus_scope_id=scope.id, created_by=ctx["sub"], owner_id=body.owner_id,
        title=body.title.strip(), description=body.description.strip(), category=body.category, severity=body.severity.upper(), likelihood=body.likelihood.upper(), impact=body.impact.upper(), priority=body.priority.upper(), due_at=_risk_datetime(body.due_at), status="OPEN")
    s.add(row); s.commit(); write_audit(s, ctx["sub"], actor_name(s, ctx), 3, "risk.create", f"risk:{row.id}", "", "OPEN", row.title)
    if row.owner_id and row.owner_id != ctx["sub"]: notify(s, row.owner_id, "Campus risk assigned", row.title, "action")
    return {"risk": _risk_payload(s, row)}


@router.patch("/risks/{risk_id}")
def update_risk(risk_id: str, body: RiskIn, ctx=Depends(auth), s=Depends(db)):
    row, scope = _risk_row(s, ctx, risk_id)
    if row.status == "CLOSED": raise HTTPException(409, "Closed risks cannot be edited")
    if body.expected_version is not None and body.expected_version != row.version_no: raise HTTPException(409, "Risk changed; reload before saving")
    _validate_risk_input(body, s, ctx, scope); previous = row.status
    for field in ("title", "description", "category", "owner_id") : setattr(row, field, getattr(body, field).strip() if isinstance(getattr(body, field), str) else getattr(body, field))
    for field in ("severity", "likelihood", "impact", "priority"): setattr(row, field, getattr(body, field).upper())
    row.due_at = _risk_datetime(body.due_at); row.version_no += 1; s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), 3, "risk.edit", f"risk:{row.id}", previous, row.status, row.title)
    return {"risk": _risk_payload(s, row)}


@router.post("/risks/{risk_id}/assign")
def assign_risk(risk_id: str, body: dict, ctx=Depends(auth), s=Depends(db)):
    row, scope = _risk_row(s, ctx, risk_id); owner_id = str(body.get("owner_id") or "")
    if row.status == "CLOSED": raise HTTPException(409, "Closed risks cannot be reassigned")
    if owner_id not in _risk_owner_ids(s, ctx, scope): raise HTTPException(422, "Risk owner must hold an active appointment in this campus")
    row.owner_id = owner_id; row.version_no += 1; s.commit(); write_audit(s, ctx["sub"], actor_name(s, ctx), 3, "risk.assign", f"risk:{row.id}", "", row.status, row.title)
    if owner_id != ctx["sub"]: notify(s, owner_id, "Campus risk assigned", row.title, "action")
    return {"risk": _risk_payload(s, row)}


@router.post("/risks/{risk_id}/actions")
def create_risk_action(risk_id: str, body: RiskActionIn, ctx=Depends(auth), s=Depends(db)):
    row, scope = _risk_row(s, ctx, risk_id)
    if row.status in {"RESOLVED", "CLOSED"}: raise HTTPException(409, "Actions cannot be added to a resolved or closed risk")
    if body.owner_id and body.owner_id not in _risk_owner_ids(s, ctx, scope): raise HTTPException(422, "Action owner must hold an active appointment in this campus")
    action = D.RiskCorrectiveAction(id=uid(), tenant_id=ctx["tenant_id"], risk_id=row.id, description=body.description.strip(), owner_id=body.owner_id, due_at=_risk_datetime(body.due_at))
    s.add(action); row.status = "IN_PROGRESS"; row.version_no += 1; s.commit(); write_audit(s, ctx["sub"], actor_name(s, ctx), 3, "risk.action.create", f"risk:{row.id}", "OPEN", "IN_PROGRESS", action.description)
    return {"risk": _risk_payload(s, row)}


@router.post("/risks/{risk_id}/actions/{action_id}/complete")
def complete_risk_action(risk_id: str, action_id: str, body: RiskReasonIn, ctx=Depends(auth), s=Depends(db)):
    row, _ = _risk_row(s, ctx, risk_id); action = s.query(D.RiskCorrectiveAction).filter(D.RiskCorrectiveAction.id == action_id, D.RiskCorrectiveAction.risk_id == row.id, D.RiskCorrectiveAction.tenant_id == ctx["tenant_id"]).first()
    if not action: raise HTTPException(404, "Corrective action not found")
    if action.status not in {"OPEN", "IN_PROGRESS"}: raise HTTPException(409, "Corrective action cannot be completed")
    action.status = "COMPLETED"; action.completion_note = body.reason.strip(); action.completed_at = datetime.utcnow(); s.commit(); write_audit(s, ctx["sub"], actor_name(s, ctx), 3, "risk.action.complete", f"risk:{row.id}", "OPEN", "COMPLETED", action.description)
    return {"risk": _risk_payload(s, row)}


@router.post("/risks/{risk_id}/actions/{action_id}/verify")
def verify_risk_action(risk_id: str, action_id: str, ctx=Depends(auth), s=Depends(db)):
    row, _ = _risk_row(s, ctx, risk_id); action = s.query(D.RiskCorrectiveAction).filter(D.RiskCorrectiveAction.id == action_id, D.RiskCorrectiveAction.risk_id == row.id, D.RiskCorrectiveAction.tenant_id == ctx["tenant_id"]).first()
    if not action: raise HTTPException(404, "Corrective action not found")
    if action.status != "COMPLETED": raise HTTPException(409, "Only a completed corrective action can be verified")
    action.status = "VERIFIED"; action.verified_at = datetime.utcnow(); action.verified_by = ctx["sub"]; s.commit(); write_audit(s, ctx["sub"], actor_name(s, ctx), 3, "risk.action.verify", f"risk:{row.id}", "COMPLETED", "VERIFIED", action.description)
    return {"risk": _risk_payload(s, row)}


@router.post("/risks/{risk_id}/resolve")
def resolve_risk(risk_id: str, body: RiskReasonIn, ctx=Depends(auth), s=Depends(db)):
    row, _ = _risk_row(s, ctx, risk_id)
    if row.status not in {"OPEN", "IN_PROGRESS"}: raise HTTPException(409, "Risk cannot be resolved in its current state")
    row.status = "RESOLVED"; row.resolution_notes = body.resolution_notes.strip() or body.reason.strip(); row.resolved_at = datetime.utcnow(); row.version_no += 1; s.commit(); write_audit(s, ctx["sub"], actor_name(s, ctx), 3, "risk.resolve", f"risk:{row.id}", "IN_PROGRESS", "RESOLVED", body.reason)
    return {"risk": _risk_payload(s, row)}


@router.post("/risks/{risk_id}/close")
def close_risk(risk_id: str, body: RiskReasonIn, ctx=Depends(auth), s=Depends(db)):
    row, _ = _risk_row(s, ctx, risk_id); actions = s.query(D.RiskCorrectiveAction).filter(D.RiskCorrectiveAction.risk_id == row.id, D.RiskCorrectiveAction.tenant_id == ctx["tenant_id"]).all()
    if row.status != "RESOLVED": raise HTTPException(409, "Only a resolved risk can be closed")
    if any(action.status != "VERIFIED" for action in actions): raise HTTPException(409, "All corrective actions must be verified before closure")
    row.status = "CLOSED"; row.closed_at = datetime.utcnow(); row.version_no += 1; s.commit(); write_audit(s, ctx["sub"], actor_name(s, ctx), 3, "risk.close", f"risk:{row.id}", "RESOLVED", "CLOSED", body.reason)
    return {"risk": _risk_payload(s, row)}


@router.post("/risks/{risk_id}/escalate")
def escalate_risk(risk_id: str, body: RiskReasonIn, ctx=Depends(auth), s=Depends(db)):
    row, scope = _risk_row(s, ctx, risk_id)
    escalation, workflow = _submit_risk_escalation(s, ctx, scope, row, body.reason.strip())
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), 3, "risk.escalate", f"risk:{row.id}",
                row.status, row.status, body.reason)
    _notify_principal_escalation(s, ctx, scope, workflow)
    s.commit()
    return {"risk": _risk_payload(s, row), "escalation_id": escalation.id, "workflow_id": workflow.id}


def _campus_report_payload(row):
    return {"id": row.id, "report_type": row.report_type, "period_start": row.period_start.isoformat(),
            "period_end": row.period_end.isoformat(), "title": row.title, "status": row.status,
            "version": row.version, "vc_feedback": row.vc_feedback,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
            "submitted_at": row.submitted_at.isoformat() if row.submitted_at else None}


def _campus_report_history(s, report_id):
    return [{"id": row.id, "version": row.report_version, "action": row.action,
             "actor_name": row.actor_name, "actor_office_n": row.actor_office_n,
             "reason": row.reason, "at": row.created_at.isoformat() if row.created_at else None}
            for row in s.query(D.CampusReportDecision).filter(D.CampusReportDecision.report_id == report_id)
            .order_by(D.CampusReportDecision.created_at.asc()).all()]


def _vc_campus_report_or_404(s, report_id, ctx):
    if ctx.get("office_n") != 2:
        raise HTTPException(403, "Vice Chairman authority is required to review campus reports")
    row = (s.query(D.CampusReport).filter(D.CampusReport.id == report_id,
            D.CampusReport.tenant_id == ctx["tenant_id"]).with_for_update().first())
    if not row:
        raise HTTPException(404, "Campus report not found")
    return row


def _campus_report_or_404(s, report_id, ctx):
    scope = _campus_head_scope(s, ctx)
    row = (s.query(D.CampusReport).filter(D.CampusReport.id == report_id,
            D.CampusReport.tenant_id == ctx["tenant_id"], D.CampusReport.campus_scope_id == scope.id).first())
    if not row:
        raise HTTPException(404, "Campus report not found")
    return row, scope


@router.get("/campus-reports")
def list_campus_reports(ctx=Depends(auth), s=Depends(db)):
    scope = _campus_head_scope(s, ctx)
    rows = (s.query(D.CampusReport).filter(D.CampusReport.tenant_id == ctx["tenant_id"],
            D.CampusReport.campus_scope_id == scope.id).order_by(desc(D.CampusReport.updated_at)).all())
    return {"reports": [_campus_report_payload(row) for row in rows]}


@router.get("/campus-reports/{report_id}")
def campus_report_detail(report_id: str, ctx=Depends(auth), s=Depends(db)):
    row, _ = _campus_report_or_404(s, report_id, ctx)
    return {"report": _campus_report_payload(row), "history": _campus_report_history(s, row.id)}


@router.get("/vice-chairman/campus-reports")
def vc_campus_reports(status: str = "", ctx=Depends(auth), s=Depends(db)):
    if ctx.get("office_n") != 2:
        raise HTTPException(403, "Vice Chairman authority is required to view campus reports")
    query = s.query(D.CampusReport).filter(D.CampusReport.tenant_id == ctx["tenant_id"])
    if status:
        query = query.filter(D.CampusReport.status == status.strip().upper())
    rows = query.order_by(desc(D.CampusReport.updated_at)).all()
    return {"reports": [{**_campus_report_payload(row), "history": _campus_report_history(s, row.id),
                         "can_decide": row.status == "VC_REVIEW"} for row in rows]}


@router.post("/vice-chairman/campus-reports/{report_id}/decision")
def decide_campus_report(report_id: str, body: CampusReportDecisionIn, ctx=Depends(auth), s=Depends(db)):
    row = _vc_campus_report_or_404(s, report_id, ctx)
    action = body.action.strip().lower()
    if action not in {"approve", "return", "reject"}:
        raise HTTPException(422, "Action must be approve, return, or reject")
    if row.status != "VC_REVIEW":
        raise HTTPException(409, "Campus report is not awaiting Vice Chairman review")
    if body.expected_version != row.version:
        raise HTTPException(409, "Campus report changed; reload the submitted version before deciding")
    before, reviewed_version, now = row.status, row.version, datetime.utcnow()
    destination = {"approve": "APPROVED", "return": "RETURNED", "reject": "REJECTED"}[action]
    row.status, row.vc_feedback, row.updated_at = destination, body.reason.strip(), now
    if action == "approve": row.approved_at = now
    if action == "return": row.returned_at = now
    row.version += 1
    s.add(D.CampusReportDecision(id=uid(), tenant_id=ctx["tenant_id"], report_id=row.id,
          report_version=reviewed_version, action=action.upper(), actor_id=ctx["sub"],
          actor_name=actor_name(s, ctx), actor_office_n=2, reason=body.reason.strip()))
    s.add(D.CampusReportSnapshot(id=uid(), report_id=row.id, version=row.version,
          snapshot_payload=json.dumps({"title": row.title, "status": destination,
              "reviewed_version": reviewed_version, "action": action, "reason": body.reason.strip()})))
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), 2, f"campus_report.{action}",
                f"report:{row.id}", before, destination, body.reason.strip())
    notify(s, row.created_by, f"Campus report {destination.lower()}",
           f"{row.title} — {body.reason.strip()}", severity="action" if action != "approve" else "info")
    return {"report": _campus_report_payload(row), "history": _campus_report_history(s, row.id)}


@router.post("/campus-reports")
def create_campus_report(body: CampusReportIn, ctx=Depends(auth), s=Depends(db)):
    scope = _campus_head_scope(s, ctx)
    if body.period_end < body.period_start:
        raise HTTPException(422, "Period end must not precede period start")
    row = D.CampusReport(id=uid(), tenant_id=ctx["tenant_id"], campus_scope_id=scope.id,
                         created_by=ctx["sub"], report_type=body.report_type.strip().upper(),
                         period_start=body.period_start, period_end=body.period_end, title=body.title.strip())
    s.add(row); s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), 3, "campus_report.create", f"report:{row.id}", "", "DRAFT", row.title)
    return {"report": _campus_report_payload(row)}


@router.patch("/campus-reports/{report_id}")
def update_campus_report(report_id: str, body: CampusReportIn, ctx=Depends(auth), s=Depends(db)):
    row, _ = _campus_report_or_404(s, report_id, ctx)
    if row.status not in {"DRAFT", "RETURNED"}:
        raise HTTPException(409, "Only draft or returned reports can be edited")
    if body.expected_version is not None and body.expected_version != row.version:
        raise HTTPException(409, "Report changed; reload before editing")
    if body.period_end < body.period_start: raise HTTPException(422, "Period end must not precede period start")
    row.report_type, row.period_start, row.period_end, row.title = body.report_type.strip().upper(), body.period_start, body.period_end, body.title.strip()
    row.version += 1; row.updated_at = datetime.utcnow(); s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), 3, "campus_report.update", f"report:{row.id}", row.status, row.status, row.title)
    return {"report": _campus_report_payload(row)}


@router.post("/campus-reports/{report_id}/submit")
def submit_campus_report(report_id: str, ctx=Depends(auth), s=Depends(db)):
    row, _ = _campus_report_or_404(s, report_id, ctx)
    if row.status not in {"DRAFT", "RETURNED"}: raise HTTPException(409, "Report cannot be submitted from its current status")
    previous = row.status; row.status = "VC_REVIEW"; row.submitted_at = row.updated_at = datetime.utcnow(); row.version += 1
    s.add(D.CampusReportSnapshot(id=uid(), report_id=row.id, version=row.version,
          snapshot_payload=json.dumps({"title": row.title, "report_type": row.report_type, "period_start": row.period_start.isoformat(), "period_end": row.period_end.isoformat()})))
    s.commit(); write_audit(s, ctx["sub"], actor_name(s, ctx), 3, "campus_report.submit", f"report:{row.id}", previous, row.status, row.title)
    for recipient in s.query(User).filter(User.tenant_id == ctx["tenant_id"], User.office_n == 2, User.status == "active").all():
        notify(s, recipient.id, "Campus report requires review", f"{row.title} — submitted by Campus Head.", severity="action")
    return {"report": _campus_report_payload(row)}


class QualityReviewIn(BaseModel):
    title: str
    scope_level: str = "department"
    scope_ref: str = ""
    metric_key: str
    metric_value: float | None = None
    threshold: float | None = None
    deviation: str = ""
    root_cause: str = ""
    owner_id: str = ""
    due_at: str = ""
    effectiveness_measure: str = ""
    source_key: str = Field(default="", max_length=160)


class CorrectiveActionIn(BaseModel):
    title: str
    owner_id: str
    deadline: str
    priority: str = "medium"
    escalation_target: str = ""


def quality_review_readiness(s, review):
    """Return the immutable workflow prerequisites used by both API and UI."""
    actions=s.query(D.CorrectiveAction).filter(D.CorrectiveAction.review_id==review.id, D.CorrectiveAction.tenant_id==review.tenant_id).all()
    verified=sum(1 for action in actions if action.state == "VERIFIED")
    has_measurement=s.query(D.QualityEffectivenessMeasurement.id).filter(D.QualityEffectivenessMeasurement.review_id==review.id, D.QualityEffectivenessMeasurement.tenant_id==review.tenant_id).first() is not None
    actions_complete=bool(actions) and verified == len(actions)
    message=("Create and verify at least one corrective action before continuing." if not actions else "Verify every corrective action before continuing." if not actions_complete else "Record an effectiveness measurement before closing." if not has_measurement else "All closure requirements are complete.")
    return {"action_count":len(actions),"verified_action_count":verified,"has_effectiveness_measurement":has_measurement,"can_enter_effectiveness":actions_complete,"can_close":actions_complete and has_measurement,"message":message}


@router.get("/academics/quality/reviews")
def quality_reviews(ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "academics", "view", governance=True)[0]); rows=scoped_academic_query(s, D.AcademicQualityReview, ctx).order_by(desc(D.AcademicQualityReview.updated_at)).all()
    # ACTION_ASSIGNED was emitted by an earlier workflow revision.  Expose it
    # as the equivalent current state so old records do not become unmanageable.
    legacy_states = {"ACTION_ASSIGNED": "ACTION_PLAN_APPROVED"}
    return {"states":["OPEN","INVESTIGATION","ROOT_CAUSE_CONFIRMED","ACTION_PLAN_APPROVED","ACTIONS_IN_PROGRESS","EFFECTIVENESS_REVIEW","CLOSED"],"reviews":[{"id":x.id,"title":x.title,"state":legacy_states.get(x.state, x.state),"source_key":x.source_key,"metric_key":x.metric_key,"metric_value":x.metric_value,"threshold":x.threshold,"deviation":x.deviation,"root_cause":x.root_cause,"effectiveness_measure":x.effectiveness_measure,"effectiveness_result":x.effectiveness_result,"closed_at":x.closed_at.isoformat() if x.closed_at else None,"due_at":x.due_at.isoformat() if x.due_at else None,"status_version":x.status_version,"owner_id":x.owner_id,"scope_ref":x.scope_ref,"closure":quality_review_readiness(s, x)} for x in rows],"can_manage":ctx["office_n"]==6}


@router.post("/academics/quality/reviews")
def create_quality_review(body: QualityReviewIn, ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "academics", "view", governance=True)[0])
    if ctx["office_n"] not in {6,10,17}: raise HTTPException(403,"Only Dean, HOD, or Academic Coordinator can create quality reviews")
    if body.scope_ref and body.scope_level == "department":
        require_academic_object(s, ctx, s.get(D.Department, body.scope_ref), "create", "Department")
    risk = next((item for item in academic_quality_risk_snapshot(s, ctx) if item["source_key"] == body.source_key), None) if body.source_key else None
    if body.source_key and not risk:
        raise HTTPException(409, "This risk is no longer active. Refresh the risk register before creating a review.")
    if risk:
        existing=s.query(D.AcademicQualityReview).filter(D.AcademicQualityReview.tenant_id==ctx["tenant_id"],D.AcademicQualityReview.source_key==risk["source_key"],D.AcademicQualityReview.state!="CLOSED").first()
        if existing:
            return {"review_id":existing.id,"state":existing.state,"reused":True}
        title=f"Academic readiness risk — {risk['department']}"; scope_level=risk["scope_level"]; scope_ref=risk["scope_ref"]; metric_key=risk["metric_key"]; metric_value=risk["metric_value"]; threshold=risk["threshold"]; deviation=risk["deviation"]; source_key=risk["source_key"]
    else:
        title=body.title.strip(); scope_level=body.scope_level; scope_ref=body.scope_ref; metric_key=body.metric_key; metric_value=body.metric_value; threshold=body.threshold; deviation=body.deviation; source_key=""
    if not title:
        raise HTTPException(422, "A review title is required")
    department=s.get(D.Department, scope_ref) if scope_level == "department" and scope_ref else None
    valid_school_id = department.school_id if department and department.school_id and s.get(D.School, department.school_id) else None
    now=datetime.utcnow(); row=D.AcademicQualityReview(id=uid(),tenant_id=TENANT,title=title,scope_level=scope_level,scope_ref=scope_ref,school_id=valid_school_id,dept_id=department.id if department else None,metric_key=metric_key,metric_value=metric_value,threshold=threshold,deviation=deviation,root_cause=body.root_cause,owner_id=body.owner_id,effectiveness_measure=body.effectiveness_measure,due_at=datetime.fromisoformat(body.due_at) if body.due_at else now+timedelta(days=14),source_key=source_key,created_by=ctx["sub"],created_at=now,updated_at=now); s.add(row)
    try:
        s.commit()
    except IntegrityError:
        s.rollback()
        existing=s.query(D.AcademicQualityReview).filter(D.AcademicQualityReview.tenant_id==ctx["tenant_id"],D.AcademicQualityReview.source_key==source_key,D.AcademicQualityReview.state!="CLOSED").first()
        if existing:
            return {"review_id":existing.id,"state":existing.state,"reused":True}
        raise
    write_audit(s,ctx["sub"],actor_name(s,ctx),ctx["office_n"],"academic.quality.review.create",f"quality_review:{row.id}","","OPEN",deviation); return {"review_id":row.id,"state":row.state,"reused":False}


class QualityReviewTransitionIn(BaseModel):
    target_state: str
    expected_status_version: int = Field(ge=0)
    effectiveness_result: str = ""
    reason: str = ""


class EffectivenessMeasurementIn(BaseModel):
    measure: str
    result: str
    value: float | None = None


@router.post("/academics/quality/reviews/{review_id}/effectiveness")
def record_effectiveness(review_id: str, body: EffectivenessMeasurementIn, ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "academics", "manage_quality")[0])
    review=require_academic_object(s, ctx, s.get(D.AcademicQualityReview, review_id), "verify", "Quality review")
    if review.state != "EFFECTIVENESS_REVIEW": raise HTTPException(409, "Review must be in effectiveness review")
    row=D.QualityEffectivenessMeasurement(id=uid(),tenant_id=TENANT,review_id=review.id,measure=body.measure.strip(),result=body.result.strip(),value=body.value,measured_by=ctx["sub"]); s.add(row); review.effectiveness_measure=body.measure.strip(); review.effectiveness_result=body.result.strip(); review.updated_at=datetime.utcnow(); s.commit()
    return {"id":row.id,"review_id":review.id,"measured_at":row.measured_at.isoformat()}


@router.get("/academics/quality/reviews/{review_id}/effectiveness")
def effectiveness_history(review_id: str, ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "academics", "view", governance=True)[0])
    review=require_academic_object(s, ctx, s.get(D.AcademicQualityReview, review_id), "read", "Quality review")
    rows=s.query(D.QualityEffectivenessMeasurement).filter(D.QualityEffectivenessMeasurement.tenant_id==TENANT,D.QualityEffectivenessMeasurement.review_id==review.id).order_by(D.QualityEffectivenessMeasurement.measured_at).all()
    return {"review_id":review.id,"measurements":[{"id":x.id,"measure":x.measure,"result":x.result,"value":x.value,"measured_by":x.measured_by,"measured_at":x.measured_at.isoformat()} for x in rows]}


@router.post("/academics/quality/reviews/{review_id}/transition")
def transition_quality_review(review_id: str, body: QualityReviewTransitionIn, ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "academics", "manage_quality")[0])
    review=require_academic_object(s, ctx, s.get(D.AcademicQualityReview, review_id), "verify", "Quality review")
    target=body.target_state.upper()
    allowed={"OPEN":{"INVESTIGATION"},"INVESTIGATION":{"ROOT_CAUSE_CONFIRMED","OPEN"},"ROOT_CAUSE_CONFIRMED":{"ACTION_PLAN_APPROVED"},"ACTION_PLAN_APPROVED":{"ACTIONS_IN_PROGRESS"},"ACTIONS_IN_PROGRESS":{"EFFECTIVENESS_REVIEW"},"EFFECTIVENESS_REVIEW":{"CLOSED","ACTIONS_IN_PROGRESS"},"CLOSED":set()}
    if review.state == "ACTION_ASSIGNED":
        # Compatibility for records created before the state machine was
        # consolidated.  Persist the normalized state on their next action.
        review.state = "ACTION_PLAN_APPROVED"
    if target not in allowed.get(review.state, set()): raise HTTPException(409, f"Transition {review.state} -> {target} is not allowed")
    if review.status_version != body.expected_status_version: raise HTTPException(409, "Review changed; reload before transitioning")
    readiness=quality_review_readiness(s, review)
    if target == "EFFECTIVENESS_REVIEW" and not readiness["can_enter_effectiveness"]:
        raise HTTPException(409, readiness["message"])
    if target == "CLOSED":
        if not readiness["can_close"]:
            raise HTTPException(409, readiness["message"])
        review.closed_at=datetime.utcnow()
    previous=review.state; review.state=target; review.status_version+=1; review.updated_at=datetime.utcnow(); s.commit()
    write_audit(s, ctx["sub"], actor_name(s,ctx), ctx["office_n"], "academic.quality.review.transition", f"quality_review:{review.id}", previous, target, body.reason)
    return {"review_id":review.id,"state":review.state,"status_version":review.status_version}


@router.post("/academics/quality/reviews/{review_id}/actions")
def create_corrective_action(review_id: str, body: CorrectiveActionIn, ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "academics", "manage_quality")[0])
    review=require_academic_object(s, ctx, s.get(D.AcademicQualityReview,review_id), "assign", "Quality review")
    if review.state == "ACTION_ASSIGNED": review.state = "ACTION_PLAN_APPROVED"
    if review.state not in {"ACTION_PLAN_APPROVED", "ACTIONS_IN_PROGRESS"}:
        raise HTTPException(409, "Corrective actions can be assigned only after the action plan is approved")
    review_scope = hierarchy(s, review)
    if body.priority not in {"low", "medium", "high", "critical"}: raise HTTPException(422, "Invalid action priority")
    valid_school_id = review_scope.school_id if review_scope.school_id and s.get(D.School, review_scope.school_id) else None
    action=D.CorrectiveAction(id=uid(),tenant_id=TENANT,review_id=review_id,school_id=valid_school_id,dept_id=review_scope.dept_id,program_id=review_scope.program_id,section_id=review_scope.section_id,title=body.title.strip(),owner_id=body.owner_id,deadline=datetime.fromisoformat(body.deadline),priority=body.priority,escalation_target=body.escalation_target,created_by=ctx["sub"]); s.add(action); review.state="ACTIONS_IN_PROGRESS"; review.status_version+=1; review.updated_at=datetime.utcnow(); s.commit(); write_audit(s,ctx["sub"],actor_name(s,ctx),ctx["office_n"],"academic.quality.action.create",f"corrective_action:{action.id}","ACTION_PLAN_APPROVED","ACTIONS_IN_PROGRESS",body.title); owner=s.get(User,body.owner_id); owner and _proposal_notice(s,owner.id,"Corrective action assigned",body.title); return {"action_id":action.id,"state":action.state}


@router.get("/academics/quality/actions")
def corrective_actions(ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "academics", "view", governance=True)[0])
    # Scope governs departmental oversight, but an action owner must always be
    # able to see their own assigned work—even for a legacy action whose
    # hierarchy columns were not populated when it was created.
    scoped_rows=scoped_academic_query(s, D.CorrectiveAction, ctx).all()
    owned_rows=s.query(D.CorrectiveAction).filter(D.CorrectiveAction.tenant_id==ctx["tenant_id"],D.CorrectiveAction.owner_id==ctx["sub"]).all()
    rows=sorted({row.id: row for row in [*scoped_rows, *owned_rows]}.values(), key=lambda row: row.deadline or datetime.max)
    now=datetime.utcnow()
    return {"actions":[{"id":x.id,"review_id":x.review_id,"title":x.title,"owner_id":x.owner_id,"deadline":x.deadline.isoformat() if x.deadline else None,"state":"OVERDUE" if x.state in {"OPEN","IN_PROGRESS"} and x.deadline and x.deadline<now else x.state,"priority":x.priority,"progress":x.progress,"evidence_versions":json.loads(x.evidence_versions or "[]"),"owner_acknowledged":x.owner_acknowledged,"escalation_target":x.escalation_target,"verification_result":x.verification_result,"evidence":x.evidence,"status_version":x.status_version} for x in rows],"overdue":sum(1 for x in rows if x.state in {"OPEN","IN_PROGRESS"} and x.deadline and x.deadline<now)}


class ActionUpdateIn(BaseModel):
    evidence: str = ""
    expected_status_version: int = Field(ge=0)
    progress: float = Field(default=100, ge=0, le=100)
    owner_acknowledged: bool = False
    verification_result: str = ""


@router.post("/academics/quality/actions/{action_id}/submit")
def submit_corrective_action(action_id: str, body: ActionUpdateIn, ctx=Depends(auth), s=Depends(db)):
    action=require_tenant(s.get(D.CorrectiveAction,action_id), ctx, "Corrective action")
    if action.owner_id != ctx["sub"] or action.status_version != body.expected_status_version: raise HTTPException(403,"Only the action owner can submit current evidence")
    action.evidence=body.evidence.strip(); action.evidence_versions=json.dumps(json.loads(action.evidence_versions or "[]") + [{"version": len(json.loads(action.evidence_versions or "[]"))+1, "evidence": action.evidence, "at": datetime.utcnow().isoformat()}]); action.progress=body.progress; action.owner_acknowledged=body.owner_acknowledged; action.state="EVIDENCE_SUBMITTED"; action.status_version+=1; action.updated_at=datetime.utcnow(); s.commit(); return {"state":action.state,"progress":action.progress}


@router.post("/academics/quality/actions/{action_id}/verify")
def verify_corrective_action(action_id: str, body: ActionUpdateIn, ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "academics", "manage_quality")[0])
    action=require_academic_object(s, ctx, s.get(D.CorrectiveAction,action_id), "verify", "Corrective action")
    if ctx["office_n"] != 6:
        raise HTTPException(403, "Only Dean Academics may independently verify corrective-action evidence")
    if action.owner_id == ctx["sub"]:
        raise HTTPException(403, "Action owners submit evidence; a different Dean reviewer must verify it")
    if action.status_version != body.expected_status_version: raise HTTPException(409,"Action changed or not found")
    if not action.evidence.strip(): raise HTTPException(422,"Evidence is required before verification")
    action.state="VERIFIED"; action.verified_by=ctx["sub"]; action.verification_result=body.verification_result.strip() or "Evidence verified"; action.status_version+=1; action.updated_at=datetime.utcnow(); review=s.get(D.AcademicQualityReview,action.review_id); review.verified_by=ctx["sub"]
    # A review must not enter effectiveness assessment while another assigned
    # action is still open. This keeps multi-action reviews coherent.
    related_actions = s.query(D.CorrectiveAction).filter(D.CorrectiveAction.review_id == review.id, D.CorrectiveAction.tenant_id == TENANT).all()
    remaining = sum(1 for row in related_actions if str(row.state or "").upper() != "VERIFIED")
    if remaining == 0:
        review.state="EFFECTIVENESS_REVIEW"
    review.updated_at=datetime.utcnow(); s.commit(); write_audit(s,ctx["sub"],actor_name(s,ctx),ctx["office_n"],"academic.quality.action.verify",f"corrective_action:{action.id}","EVIDENCE_SUBMITTED","VERIFIED",body.evidence); return {"state":action.state,"review_state":review.state,"remaining_actions":remaining}


#  ACADEMICS: academic structure, courses & sections
# --------------------------------------------------------------------------- #
class DepartmentIn(BaseModel):
    code: str = Field(min_length=2, max_length=32)
    name: str = Field(min_length=2, max_length=160)
    school_id: str


class DepartmentUpdateIn(BaseModel):
    name: str = Field(min_length=2, max_length=160)


class DepartmentArchiveIn(BaseModel):
    reason: str = Field(min_length=10, max_length=1000)


class AcademicUnitIn(BaseModel):
    code: str = Field(min_length=2, max_length=32)
    name: str = Field(min_length=3, max_length=160)


def _department_payload(row, school_names):
    return {
        "id": row.id,
        "code": row.code,
        "name": row.name,
        "school_id": row.school_id or "",
        "school": school_names.get(row.school_id, "Unassigned school"),
        "hod_person_id": row.hod_person_id or "",
        "status": row.status or "active",
    }


@router.post("/academics/schools")
def create_academic_unit(body: AcademicUnitIn, ctx=Depends(auth), s=Depends(db)):
    """Create a top-level School/College master record before Dean scope assignment."""
    if ctx["office_n"] != 28:
        raise HTTPException(403, "Only System Administration may create a School or College master record")
    code, name = body.code.strip().upper(), body.name.strip()
    duplicate = s.query(D.School).filter(D.School.tenant_id == ctx["tenant_id"], or_(func.lower(D.School.code) == code.lower(), func.lower(D.School.name) == name.lower())).first()
    if duplicate:
        raise HTTPException(409, "A School or College with this code or name already exists")
    row = D.School(id=uid(), tenant_id=ctx["tenant_id"], code=code, name=name, status="active")
    s.add(row)
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "academics.school.create", f"school:{row.id}", "", "active", f"{row.code} — {row.name}", commit=False)
    s.commit()
    return {"school": {"id": row.id, "code": row.code, "name": row.name, "status": row.status}}


@router.get("/academics/departments")
def list_departments_for_management(ctx=Depends(auth), s=Depends(db)):
    """Dean-scoped department register; source of truth for structure management."""
    require(gate(s, ctx, "academics", "view", governance=True)[0])
    departments = scoped_academic_query(s, D.Department, ctx).filter(D.Department.status != "archived").order_by(D.Department.name).all()
    schools = scoped_academic_query(s, D.School, ctx).filter(D.School.status == "active").order_by(D.School.name).all()
    school_names = {school.id: school.name for school in schools}
    # A department can be shown when it belongs to the Dean's scope even if an
    # old record refers to a school now marked inactive.  Creation only offers
    # active schools, preventing new orphaned organisational records.
    for row in departments:
        if row.school_id and row.school_id not in school_names:
            school = s.get(D.School, row.school_id)
            school_names[row.school_id] = school.name if school else "Unassigned school"
    return {
        "departments": [_department_payload(row, school_names) for row in departments],
        "schools": [{"id": school.id, "code": school.code, "name": school.name} for school in schools],
        # Do not expose a creation action until there is an active school in
        # the Dean's assigned scope; otherwise the form cannot make a valid,
        # scoped structural record.
        "can_create": bool(schools) and can(s, ctx, "academics", "create_department"),
    }


@router.post("/academics/departments")
def create_department(body: DepartmentIn, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "academics", "create_department", governance=True)
    require(dec)
    code = body.code.strip().upper()
    name = body.name.strip()
    if not code or not name or not all(char.isalnum() or char in {"-", "_"} for char in code):
        raise HTTPException(422, "Department code may contain only letters, numbers, hyphens, and underscores")
    # Resolve through the Dean-scoped query, rather than directly by ID, so a
    # Dean cannot establish a department under a school outside their mandate.
    school = scoped_academic_query(s, D.School, ctx).filter(D.School.id == body.school_id, D.School.status == "active").first()
    if not school:
        raise HTTPException(403, "The selected active school is outside your Dean scope")
    duplicate = s.query(D.Department.id).filter(
        D.Department.tenant_id == ctx["tenant_id"],
        or_(func.lower(D.Department.code) == code.lower(), func.lower(D.Department.name) == name.lower()),
    ).first()
    if duplicate:
        raise HTTPException(409, "A department with this code or name already exists")
    row = D.Department(id=uid(), tenant_id=ctx["tenant_id"], code=code, name=name,
                       school_id=school.id, campus=school.id, status="active")
    s.add(row)
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "academics.department.create",
                f"department:{row.id}", "", "active", f"{row.code} - {row.name}; school={school.code}")
    return {"department": _department_payload(row, {school.id: school.name})}


@router.put("/academics/departments/{department_id}")
def update_department(department_id: str, body: DepartmentUpdateIn, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "academics", "edit", governance=True)
    require(dec)
    row = scoped_academic_query(s, D.Department, ctx).filter(
        D.Department.id == department_id,
        D.Department.status != "archived",
    ).first()
    if not row:
        raise HTTPException(404, "Department not found in your academic scope")
    name = body.name.strip()
    duplicate = s.query(D.Department.id).filter(
        D.Department.tenant_id == ctx["tenant_id"],
        D.Department.id != row.id,
        func.lower(D.Department.name) == name.lower(),
        D.Department.status != "archived",
    ).first()
    if duplicate:
        raise HTTPException(409, "An active department with this name already exists")
    previous = row.name
    row.name = name
    s.flush()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "academics.department.update",
                f"department:{row.id}", previous, row.name, "Department name updated", commit=False)
    s.commit()
    school = s.get(D.School, row.school_id)
    return {"department": _department_payload(row, {school.id: school.name} if school else {})}


@router.delete("/academics/departments/{department_id}")
def archive_department(department_id: str, body: DepartmentArchiveIn, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "academics", "edit", governance=True)
    require(dec)
    row = scoped_academic_query(s, D.Department, ctx).filter(
        D.Department.id == department_id,
        D.Department.status != "archived",
    ).first()
    if not row:
        raise HTTPException(404, "Department not found in your academic scope")
    dependencies = {
        "programmes": s.query(D.Program.id).filter(D.Program.tenant_id == ctx["tenant_id"], D.Program.dept_id == row.id).count(),
        "courses": s.query(D.Course.id).filter(D.Course.tenant_id == ctx["tenant_id"], D.Course.dept_id == row.id).count(),
        "students": s.query(D.Student.id).filter(D.Student.tenant_id == ctx["tenant_id"], D.Student.dept_id == row.id).count(),
        "sections": s.query(D.Section.id).filter(D.Section.tenant_id == ctx["tenant_id"], D.Section.dept_id == row.id).count(),
    }
    blocking = {label: count for label, count in dependencies.items() if count}
    if blocking:
        raise HTTPException(409, {"message": "Department cannot be archived while dependent academic records exist", "dependencies": blocking})
    previous = row.status or "active"
    row.status = "archived"
    row.hod_person_id = None
    s.flush()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "academics.department.archive",
                f"department:{row.id}", previous, row.status, body.reason.strip(), commit=False)
    s.commit()
    return {"department_id": row.id, "status": row.status, "dependencies": dependencies}


class ProgramIn(BaseModel):
    effective_term: str = ""
    rationale: str = ""
    department_id: str
    code: str
    name: str
    level: str = "UG"
    duration_years: int = Field(ge=1, le=10)


@router.get("/academics/programmes")
def list_programmes(ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "academics", "view")[0])
    department_query = s.query(D.Department).filter_by(tenant_id=ctx["tenant_id"])
    program_query = s.query(D.Program).filter_by(tenant_id=ctx["tenant_id"])
    if ctx["office_n"] in {6, 10, 17, 41}:
        department_query = scoped_academic_query(s, D.Department, ctx)
        program_query = scoped_academic_query(s, D.Program, ctx)
    departments = {row.id: row for row in department_query.all()}
    programmes = program_query.order_by(D.Program.name).all()
    return {"programmes": [{"id": row.id, "code": row.code, "name": row.name, "level": row.level,
             "duration_years": row.duration_years, "department_id": row.dept_id,
             "department": departments[row.dept_id].name if row.dept_id in departments else ""} for row in programmes],
            "departments": [{"id": row.id, "code": row.code, "name": row.name} for row in departments.values()]}


@router.post("/academics/programmes")
def create_programme(body: ProgramIn, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "academics", "create_program")
    require(dec)
    code, name, level = body.code.strip().upper(), body.name.strip(), body.level.strip().upper()
    if not code or not name or level not in {"UG", "PG", "DIPLOMA", "PHD", "CERTIFICATE"}:
        raise HTTPException(422, "Programme code, name, and a valid level are required")
    department = s.get(D.Department, body.department_id)
    if not department or department.tenant_id != ctx["tenant_id"]:
        raise HTTPException(404, "Department not found")
    department = require_academic_object(s, ctx, department, "create", "Department")
    if ctx["office_n"] in {10, 17}:
        if not body.effective_term.strip() or not body.rationale.strip():
            raise HTTPException(422, "An effective term and academic rationale are required for Dean approval")
        result = create_program_proposal(ProgramProposalIn(code=code, name=name, dept_code=department.code,
            level=level, duration_years=body.duration_years, effective_term=body.effective_term.strip(),
            rationale=body.rationale.strip()), ctx, s)
        proposal = submit_program_proposal(result["proposal"]["id"],
            AcademicProposalTransitionIn(expected_status_version=result["proposal"]["status_version"]), ctx, s)["proposal"]
        return {"proposal": proposal, "decision": {"outcome": "ALLOW", "reason": "Programme request submitted to Dean Academic. The programme becomes available after approval."}}
    if s.query(D.Program).filter(D.Program.tenant_id == ctx["tenant_id"], D.Program.code == code).first():
        raise HTTPException(409, "A programme with this code already exists")
    row = D.Program(id=uid(), tenant_id=ctx["tenant_id"], dept_id=department.id, code=code, name=name,
                    level=level, duration_years=body.duration_years)
    s.add(row); s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "academics.programme.create",
                f"programme:{row.id}", "", "active", f"{row.code} - {row.name}")
    return {"id": row.id, "decision": {"outcome": "ALLOW", "reason": "Programme created successfully"}}


@router.delete("/academics/programmes/{programme_id}")
def delete_programme(programme_id: str, ctx=Depends(auth), s=Depends(db)):
    if not is_operational_superadmin(ctx): raise HTTPException(403, "Only Super Admin can delete programmes")
    from academic_deletion import delete_unused_academic_record
    return delete_unused_academic_record(s, D.Program, programme_id, ctx, 'programme', actor_name(s, ctx))


@router.delete("/academics/courses/{course_id}")
def delete_course(course_id: str, ctx=Depends(auth), s=Depends(db)):
    if not is_operational_superadmin(ctx): raise HTTPException(403, "Only Super Admin can delete course catalog entries")
    from academic_deletion import delete_unused_academic_record
    return delete_unused_academic_record(s, D.Course, course_id, ctx, 'course', actor_name(s, ctx))


@router.delete("/academics/course-offerings/{offering_id}")
def delete_course_offering(offering_id: str, ctx=Depends(auth), s=Depends(db)):
    if not is_operational_superadmin(ctx): raise HTTPException(403, "Only Super Admin can delete course offerings")
    from academic_deletion import delete_unused_academic_record
    return delete_unused_academic_record(s, D.CourseOffering, offering_id, ctx, 'course_offering', actor_name(s, ctx))


@router.delete("/academics/sections/{section_id}")
def delete_section(section_id: str, ctx=Depends(auth), s=Depends(db)):
    if not is_operational_superadmin(ctx): raise HTTPException(403, "Only Super Admin can delete sections")
    from academic_deletion import delete_unused_academic_record
    return delete_unused_academic_record(s, D.Section, section_id, ctx, 'section', actor_name(s, ctx))


@router.get("/academics/courses")
def list_courses(ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "academics", "view")[0])
    dept_map = {d.id: d.code for d in s.query(D.Department).all()}
    program_map = {p.id: p.name for p in s.query(D.Program).all()}
    course_query = s.query(D.Course)
    if ctx["office_n"] == 10:
        staff = _staff_profile(s, ctx)
        if staff and staff.dept_id: course_query = course_query.filter(D.Course.dept_id == staff.dept_id)
    rows = course_query.order_by(D.Course.code).all()
    course_ids = {row.id for row in rows}
    sections = s.query(D.Section).filter(D.Section.tenant_id == ctx["tenant_id"], D.Section.course_id.in_(course_ids) if course_ids else text("1=0")).all()
    staff_map = {row.id: row.name for row in s.query(D.StaffMember).filter(D.StaffMember.tenant_id == ctx["tenant_id"]).all()}
    result_rows = s.query(D.StudentSubjectResult).filter(D.StudentSubjectResult.tenant_id == ctx["tenant_id"], D.StudentSubjectResult.course_id.in_(course_ids) if course_ids else text("1=0"), D.StudentSubjectResult.outcome.in_(["passed", "failed"])).all()
    results_by_course = {}
    for result in result_rows: results_by_course.setdefault(result.course_id, []).append(result.outcome == "passed")
    outcomes_by_course = {course_id: 0 for course_id in course_ids}
    for outcome in s.query(D.CourseOutcome).filter(D.CourseOutcome.tenant_id == ctx["tenant_id"], D.CourseOutcome.course_id.in_(course_ids) if course_ids else text("1=0"), D.CourseOutcome.active == True).all(): outcomes_by_course[outcome.course_id] = outcomes_by_course.get(outcome.course_id, 0) + 1
    sections_by_course = {}
    for section in sections: sections_by_course.setdefault(section.course_id, []).append(section)
    return {"courses": [{
        "id": r.id, "code": r.code, "title": r.title, "credits": r.credits,
        "semester": r.semester, "dept": dept_map.get(r.dept_id, ""), "program_id": r.program_id,
        "program": program_map.get(r.program_id, "B.Tech"), "regulation": r.regulation or "R2023",
        "course_type": r.course_type or "Core", "category": r.category or "Professional Core",
        "ltp": r.ltp or "", "prerequisite": r.prerequisite or "", "status": r.status or "Active",
        "description": r.description or "",
        "sections": len(sections_by_course.get(r.id, [])),
        "faculty": sorted({staff_map.get(x.faculty_person_id, "Unassigned") for x in sections_by_course.get(r.id, [])}),
        "unassigned_sections": sum(1 for x in sections_by_course.get(r.id, []) if not x.faculty_person_id),
        "outcome_count": outcomes_by_course.get(r.id, 0),
        "pass_rate": round(100 * sum(results_by_course.get(r.id, [])) / len(results_by_course[r.id]), 1) if results_by_course.get(r.id) else None,
    } for r in rows], "can_create": can(s, ctx, "academics", "create_course")}


@router.get("/academics/programs")
def list_academic_programs(ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "academics", "view")[0])
    return {"programs": [{"id": p.id, "code": p.code, "name": p.name, "level": p.level} for p in s.query(D.Program).filter_by(tenant_id=TENANT).order_by(D.Program.code).all()]}


class CourseIn(BaseModel):
    code: str
    title: str
    dept_code: str
    credits: int = 3
    semester: int = 1
    program: str = "B.Tech"
    regulation: str = "R2023"
    course_type: str = "Core"
    category: str = "Professional Core"
    ltp: str = "3-0-0"
    prerequisite: str = ""
    description: str = ""


class CurriculumProposalIn(BaseModel):
    course_id: str = ""
    code: str
    title: str
    dept_code: str
    program_id: str
    credits: int = Field(default=3, ge=1, le=30)
    semester: int = Field(default=1, ge=1, le=16)
    regulation: str = "R2023"
    course_type: str = "Core"
    category: str = "Professional Core"
    ltp: str = "3-0-0"
    prerequisite: str = ""
    description: str = ""
    effective_term: str
    rationale: str = ""


class CurriculumMaterializeIn(BaseModel):
    program_id: str


class ProgramProposalIn(BaseModel):
    program_id: str = ""
    code: str
    name: str
    dept_code: str
    level: str = "UG"
    duration_years: int = Field(default=4, ge=1, le=10)
    effective_term: str
    rationale: str = ""


@router.get("/programs/proposals")
def program_proposals(ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "academics", "view", governance=True)[0])
    query = scoped_academic_query(s, D.AcademicProposal, ctx).filter(
        D.AcademicProposal.proposal_type == "program",
    )
    if ctx["office_n"] != 6:
        query = query.filter(D.AcademicProposal.scope_ref == (actor_department_id(s, ctx) or "__no_scope__"))
    departments = scoped_academic_query(s, D.Department, ctx).order_by(D.Department.name).all()
    terms = s.query(D.AcademicYear, D.Semester).join(
        D.Semester, D.Semester.academic_year_id == D.AcademicYear.id
    ).filter(
        D.AcademicYear.tenant_id == ctx["tenant_id"],
        D.AcademicYear.is_active == True,
        D.Semester.is_active == True,
    ).order_by(D.AcademicYear.start_date.desc(), D.Semester.sequence).all()
    return {
        "proposals": [_proposal_payload(s, row) for row in query.order_by(desc(D.AcademicProposal.updated_at)).all()],
        "can_propose": ctx["office_n"] in {10, 17, 41},
        "can_decide": ctx["office_n"] == 6,
        "form_options": {
            "departments": [{"id": row.id, "code": row.code, "name": row.name} for row in departments],
            "effective_terms": [{"value": f"{year.name} · {semester.name}", "label": f"{year.name} · {semester.name}"} for year, semester in terms],
        },
    }


@router.get("/programs/proposals/{proposal_id}")
def program_proposal_detail(proposal_id: str, ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "academics", "view", governance=True)[0])
    proposal = require_academic_object(s, ctx, s.get(D.AcademicProposal, proposal_id), "read", "Programme proposal")
    if proposal.proposal_type != "program": raise HTTPException(404, "Programme proposal not found")
    return {"proposal": _proposal_payload(s, proposal)}


@router.post("/programs/proposals")
def create_program_proposal(body: ProgramProposalIn, ctx=Depends(auth), s=Depends(db)):
    require(gate(s,ctx,"academics","view", governance=True)[0])
    if ctx["office_n"] not in {10,17,41}: raise HTTPException(403,"Only HOD, Academic Coordinator, or Program Coordinator can propose programmes")
    dept=require_academic_object(s, ctx, s.query(D.Department).filter(D.Department.tenant_id == ctx["tenant_id"], D.Department.code==body.dept_code).first(), "create", "Department")
    code, name = body.code.strip().upper(), body.name.strip()
    if not code or not name or not body.effective_term.strip() or not body.rationale.strip():
        raise HTTPException(422, "Programme code, name, effective term, and rationale are required")
    if body.level.upper() not in {"UG", "PG", "DIPLOMA", "PHD", "CERTIFICATE"}:
        raise HTTPException(422, "Choose a valid programme level")
    if body.program_id:
        program = require_academic_object(s, ctx, s.get(D.Program, body.program_id), "create", "Program")
        if program.dept_id != dept.id: raise HTTPException(422, "Programme and department must match")
    if s.query(D.Program).filter(D.Program.tenant_id == ctx["tenant_id"], D.Program.code == code, D.Program.id != body.program_id).first():
        raise HTTPException(409, "A programme with this code already exists")
    for pending in s.query(D.AcademicProposal).filter(D.AcademicProposal.tenant_id == ctx["tenant_id"],
            D.AcademicProposal.proposal_type == "program", D.AcademicProposal.state.in_({"DRAFT", "SUBMITTED", "RESUBMITTED", "RETURNED"})).all():
        version = _proposal_version(s, pending)
        if version and json.loads(version.payload_json or "{}").get("code", "").strip().upper() == code:
            raise HTTPException(409, "A programme request with this code already exists; open Programme Proposals to continue it")
    staff=s.query(D.StaffMember).filter(D.StaffMember.dept_id==dept.id,D.StaffMember.status=="active").count(); courses=s.query(D.Course).filter(D.Course.dept_id==dept.id).count()
    # Programmes are established before their curriculum/course catalogue exists.
    payload=body.model_dump(); payload["dept_id"]=dept.id; payload["feasibility"]={"active_faculty":staff,"available_courses":courses,"ready":staff>=1}
    payload.update(code=code, name=name, level=body.level.upper(), effective_term=body.effective_term.strip())
    now=datetime.utcnow(); p=D.AcademicProposal(id=uid(),tenant_id=TENANT,proposal_type="program",title=f"Programme proposal: {body.code.upper()} — {body.name}",scope_level="department",scope_ref=dept.id,school_id=dept.school_id,dept_id=dept.id,state="DRAFT",version_no=1,submitted_by=ctx["sub"],submitted_office_n=ctx["office_n"],assigned_to_office_n=6,due_at=now+timedelta(days=15),created_at=now,updated_at=now);s.add(p);s.flush();s.add(D.AcademicProposalVersion(id=uid(),tenant_id=TENANT,proposal_id=p.id,version_no=1,payload_json=json.dumps(payload),rationale=body.rationale,created_by=ctx["sub"]));_proposal_event(s,p,ctx,"","DRAFT",body.rationale);write_audit(s,ctx["sub"],actor_name(s,ctx),ctx["office_n"],"academic.program.proposal.create",f"academic_proposal:{p.id}","","DRAFT",body.rationale,commit=False);s.commit();return {"proposal":_proposal_payload(s,p)}


@router.post("/programs/proposals/{proposal_id}/submit")
def submit_program_proposal(proposal_id:str,body:AcademicProposalTransitionIn,ctx=Depends(auth),s=Depends(db)):
    p=require_academic_object(s, ctx, s.query(D.AcademicProposal).filter(D.AcademicProposal.id == proposal_id).with_for_update().first(), "submit", "Programme proposal")
    if not p or p.proposal_type!="program" or p.submitted_by!=ctx["sub"] or p.state not in {"DRAFT", "RETURNED"} or p.status_version!=body.expected_status_version: raise HTTPException(409,"Programme proposal cannot be submitted")
    previous=p.state; p.state="RESUBMITTED" if previous == "RETURNED" else "SUBMITTED";p.status_version+=1;p.updated_at=datetime.utcnow();_proposal_event(s,p,ctx,previous,p.state,body.reason);write_audit(s,ctx["sub"],actor_name(s,ctx),ctx["office_n"],"academic.program.proposal.submit",f"academic_proposal:{p.id}",previous,p.state,body.reason,commit=False)
    for dean in s.query(User).filter_by(tenant_id=ctx["tenant_id"], office_n=6, status="active").all():
        if scoped_academic_query(s, D.Department, {"sub": dean.id, "tenant_id": dean.tenant_id, "office_n": 6}).filter(D.Department.id == p.dept_id).first():
            _proposal_notice(s, dean.id, "Programme proposal awaiting decision", f"{p.title}. Open Programs to review proposal {p.id}.", "action")
    s.commit();return {"proposal":_proposal_payload(s,p)}


@router.post("/programs/proposals/{proposal_id}/decision/{decision}")
def decide_program_proposal(proposal_id:str,decision:str,body:AcademicProposalTransitionIn,ctx=Depends(auth),s=Depends(db)):
    require(gate(s, ctx, "academics", "approve_proposal" if decision.lower() == "approve" else "reject_proposal")[0])
    p=require_tenant(s.get(D.AcademicProposal,proposal_id), ctx, "Programme proposal")
    prevent_self_approval(p, ctx)
    if not p or p.proposal_type!="program" or p.state not in {"SUBMITTED", "RESUBMITTED"} or p.status_version!=body.expected_status_version: raise HTTPException(409,"Invalid programme decision")
    target={"approve":"APPROVED","reject":"REJECTED","return":"RETURNED","escalate":"ESCALATED"}.get(decision.lower())
    if not target: raise HTTPException(422,"Unsupported decision")
    validate_transition(s, p, target, body.expected_status_version, ctx, body.reason)
    claim_proposal_transition(s, p, body.expected_status_version, {"SUBMITTED", "RESUBMITTED"})
    data=json.loads(_proposal_version(s,p).payload_json)
    if target=="APPROVED" and not data["feasibility"]["ready"]: raise HTTPException(409,"Programme lacks faculty or course readiness; escalate or revise")
    previous=p.state;p.state=target;p.status_version+=1;p.updated_at=datetime.utcnow()
    if target=="APPROVED":
        program=require_academic_object(s, ctx, s.get(D.Program,data.get("program_id")), "approve", "Program") if data.get("program_id") else None
        if not program: program=D.Program(id=uid(),tenant_id=TENANT,dept_id=data["dept_id"],code=data["code"].upper(),name=data["name"],level=data["level"],duration_years=data["duration_years"]);s.add(program);s.flush()
        else: program.code=data["code"].upper();program.name=data["name"];program.level=data["level"];program.duration_years=data["duration_years"]
        p.implementation_ref=program.id
    if target=="ESCALATED":p.escalated_to_office_n=4
    _proposal_event(s,p,ctx,previous,target,body.reason);write_audit(s,ctx["sub"],actor_name(s,ctx),ctx["office_n"],"academic.program.proposal.decision",f"academic_proposal:{p.id}",previous,target,body.reason,commit=False);s.commit();return {"proposal":_proposal_payload(s,p)}


@router.get("/academics/committees")
def committees(ctx=Depends(auth),s=Depends(db)):
    require(gate(s,ctx,"academics","view", governance=True)[0]); return {"committees":[{"id":x.id,"name":x.name,"type":x.committee_type,"chair_id":x.chair_id,"status":x.status,"permissions":json.loads(x.permissions_json or "[]")} for x in scoped_academic_query(s, D.AcademicCommittee, ctx).all()]}

class CommitteeIn(BaseModel):
    name:str; committee_type:str; chair_id:str=""; permissions:list[str]=["view","record","assign","verify"]
    school_id:str=""; dept_id:str=""
class CommitteeUpdateIn(BaseModel):
    name:str; committee_type:str; chair_id:str=""; status:str="active"; permissions:list[str]=["view","record","assign","verify"]
class MeetingIn(BaseModel): committee_id:str; meeting_at:str; agenda:str=""
class ResolutionIn(BaseModel): title:str; decision:str; linked_proposal_id:str=""; linked_quality_action_id:str=""; linked_planning_item_id:str=""

def require_committee_permission(s, ctx, committee_id, permission):
    committee=require_academic_object(s,ctx,s.get(D.AcademicCommittee,committee_id),"read","Committee")
    if ctx["office_n"] == 6: return committee
    member=s.query(D.CommitteeMember).filter(D.CommitteeMember.tenant_id==TENANT,D.CommitteeMember.committee_id==committee.id,D.CommitteeMember.user_id==ctx["sub"],D.CommitteeMember.active==True).first()
    if not member or permission not in json.loads(committee.permissions_json or "[]"):
        raise HTTPException(403,"Committee permission denied")
    return committee


def _committee_notice(s, committee, title, body, severity="action", exclude_user_id=""):
    """Notify real committee participants after a committed governance event."""
    recipient_ids = {committee.chair_id} if committee.chair_id else set()
    recipient_ids.update(x.user_id for x in s.query(D.CommitteeMember).filter(
        D.CommitteeMember.tenant_id == TENANT,
        D.CommitteeMember.committee_id == committee.id,
        D.CommitteeMember.active == True,
    ).all())
    for user_id in recipient_ids - {exclude_user_id}:
        if s.get(User, user_id):
            notify(s, user_id, title, body, severity)

@router.post("/academics/committees")
def create_committee(body:CommitteeIn,ctx=Depends(auth),s=Depends(db)):
    require(gate(s, ctx, "academics", "manage_committee", governance=True)[0])
    if not body.name.strip() or not body.committee_type.strip(): raise HTTPException(422, "Committee name and type are required")
    if body.chair_id and not s.get(User, body.chair_id): raise HTTPException(404, "Chair user not found")
    dept_id = body.dept_id or (actor_department_id(s, ctx) if ctx["office_n"] != 6 else "")
    department = s.get(D.Department, dept_id) if dept_id else None
    if dept_id and not department: raise HTTPException(404, "Committee department not found")
    school_id = body.school_id or (department.school_id if department else "")
    if school_id and not s.get(D.School, school_id): raise HTTPException(404, "Committee school not found")
    allowed_permissions = {"view", "record", "assign", "verify"}
    if not set(body.permissions).issubset(allowed_permissions): raise HTTPException(422, "Invalid committee permission")
    row=D.AcademicCommittee(id=uid(),tenant_id=TENANT,name=body.name.strip(),committee_type=body.committee_type.strip(),chair_id=body.chair_id,school_id=school_id or None,dept_id=dept_id or None,permissions_json=json.dumps(sorted(set(body.permissions))))
    require_academic_object(s, ctx, row, "create", "Committee")
    s.add(row);s.commit();write_audit(s,ctx["sub"],actor_name(s,ctx),ctx["office_n"],"academic.committee.create",f"committee:{row.id}","","active",body.name)
    _committee_notice(s, row, "Committee created", f"Committee {row.id} ({row.name}) is active.", "info", ctx["sub"])
    return {"id":row.id,"status":row.status,"permissions":body.permissions}

@router.put("/academics/committees/{committee_id}")
def update_committee(committee_id:str,body:CommitteeUpdateIn,ctx=Depends(auth),s=Depends(db)):
    require(gate(s,ctx,"academics","manage_committee", governance=True)[0]); row=require_academic_object(s,ctx,s.get(D.AcademicCommittee,committee_id),"edit","Committee")
    if body.chair_id and not s.get(User,body.chair_id): raise HTTPException(404,"Chair user not found")
    if not body.name.strip() or not body.committee_type.strip(): raise HTTPException(422, "Committee name and type are required")
    previous=row.status; row.name=body.name.strip(); row.committee_type=body.committee_type.strip(); row.chair_id=body.chair_id.strip(); row.status=body.status; row.permissions_json=json.dumps(sorted(set(body.permissions))); s.commit(); write_audit(s,ctx["sub"],actor_name(s,ctx),ctx["office_n"],"academic.committee.update",f"committee:{row.id}",previous,row.status,body.name)
    _committee_notice(s, row, "Committee updated", f"Committee {row.id} was updated; status is {row.status}.", "info", ctx["sub"])
    return {"id":row.id,"name":row.name,"type":row.committee_type,"chair_id":row.chair_id,"status":row.status,"permissions":body.permissions}

@router.post("/academics/committees/meetings")
def create_meeting(body:MeetingIn,ctx=Depends(auth),s=Depends(db)):
    require(gate(s, ctx, "academics", "manage_committee", governance=True)[0])
    committee=require_committee_permission(s,ctx,body.committee_id,"record")
    row=D.CommitteeMeeting(id=uid(),tenant_id=TENANT,committee_id=body.committee_id,school_id=committee.school_id,dept_id=committee.dept_id,meeting_at=datetime.fromisoformat(body.meeting_at),agenda=body.agenda,created_by=ctx["sub"]);s.add(row);s.commit();write_audit(s,ctx["sub"],actor_name(s,ctx),ctx["office_n"],"academic.committee.meeting.create",f"committee_meeting:{row.id}","","SCHEDULED",body.agenda)
    _committee_notice(s, committee, "Committee meeting scheduled", f"Committee {committee.id}; meeting {row.id} is scheduled.", "action", ctx["sub"])
    return {"id":row.id,"status":row.status}

@router.get("/academics/committees/{committee_id}/meetings")
def committee_meetings(committee_id:str,ctx=Depends(auth),s=Depends(db)):
    require(gate(s,ctx,"academics","view", governance=True)[0]); require_academic_object(s,ctx,s.get(D.AcademicCommittee,committee_id),"read","Committee")
    rows=s.query(D.CommitteeMeeting).filter(D.CommitteeMeeting.tenant_id==TENANT,D.CommitteeMeeting.committee_id==committee_id).order_by(desc(D.CommitteeMeeting.meeting_at)).all()
    return {"meetings":[{"id":x.id,"meeting_at":x.meeting_at.isoformat(),"agenda":x.agenda,"minutes":x.minutes,"status":x.status,"agenda_status":x.agenda_status,"minutes_status":x.minutes_status} for x in rows]}

class CommitteeTransitionIn(BaseModel): target_status:str; reason:str=""; content:str=""

@router.post("/academics/committees/meetings/{meeting_id}/transition")
def transition_meeting(meeting_id:str,body:CommitteeTransitionIn,ctx=Depends(auth),s=Depends(db)):
    require(gate(s,ctx,"academics","manage_committee", governance=True)[0]); row=s.get(D.CommitteeMeeting,meeting_id)
    if not row or row.tenant_id != ctx["tenant_id"]: raise HTTPException(404,"Committee meeting not found")
    committee=require_committee_permission(s,ctx,row.committee_id,"record"); target=body.target_status.upper()
    if target not in {"AGENDA_APPROVED","HELD","MINUTES_DRAFT","MINUTES_FINAL"}: raise HTTPException(422,"Unknown meeting status")
    allowed_transitions = {
        "SCHEDULED": {"AGENDA_APPROVED"},
        "AGENDA_APPROVED": {"HELD"},
        "HELD": {"MINUTES_DRAFT"},
        "MINUTES_DRAFT": {"MINUTES_FINAL"},
    }
    if target not in allowed_transitions.get(row.status, set()):
        raise HTTPException(409, f"Meeting cannot move from {row.status} to {target}")
    if target=="AGENDA_APPROVED" and not row.agenda.strip(): raise HTTPException(422,"Agenda is required")
    if target in {"MINUTES_DRAFT","MINUTES_FINAL"} and body.content.strip(): row.minutes=body.content.strip()
    if target=="AGENDA_APPROVED": row.agenda_status="APPROVED"
    if target=="MINUTES_DRAFT": row.minutes_status="DRAFT"
    if target=="MINUTES_FINAL": row.minutes_status="FINAL"
    previous=row.status; row.status=target; s.commit(); write_audit(s,ctx["sub"],actor_name(s,ctx),ctx["office_n"],"academic.committee.meeting.transition",f"committee_meeting:{row.id}",previous,target,body.reason or body.content)
    _committee_notice(s, committee, "Committee meeting updated", f"Committee {committee.id}; meeting {row.id} moved from {previous} to {target}.", "info", ctx["sub"])
    return {"id":row.id,"status":row.status,"agenda_status":row.agenda_status,"minutes_status":row.minutes_status}

@router.post("/academics/committees/meetings/{meeting_id}/resolutions")
def create_resolution(meeting_id:str,body:ResolutionIn,ctx=Depends(auth),s=Depends(db)):
    require(gate(s, ctx, "academics", "manage_committee", governance=True)[0])
    meeting=s.get(D.CommitteeMeeting,meeting_id)
    if not meeting or meeting.tenant_id != ctx["tenant_id"]: raise HTTPException(404,"Committee meeting not found")
    committee=require_committee_permission(s,ctx,meeting.committee_id,"record")
    if meeting.minutes_status != "FINAL": raise HTTPException(409,"Minutes must be finalized before recording a resolution")
    if not body.title.strip() or not body.decision.strip(): raise HTTPException(422,"Resolution title and decision are required")
    row=D.CommitteeResolution(id=uid(),tenant_id=TENANT,meeting_id=meeting_id,school_id=committee.school_id,dept_id=committee.dept_id,title=body.title.strip(),decision=body.decision.strip(),linked_proposal_id=body.linked_proposal_id,linked_quality_action_id=body.linked_quality_action_id,linked_planning_item_id=body.linked_planning_item_id);s.add(row);s.commit();write_audit(s,ctx["sub"],actor_name(s,ctx),ctx["office_n"],"academic.committee.resolution.create",f"committee_resolution:{row.id}","","DRAFT",body.decision)
    _committee_notice(s, committee, "Committee resolution recorded", f"Committee {committee.id}; resolution {row.id} awaits a decision.", "action", ctx["sub"])
    return {"id":row.id,"status":row.status}

@router.get("/academics/committees/{committee_id}/resolutions")
def committee_resolutions(committee_id:str,ctx=Depends(auth),s=Depends(db)):
    require(gate(s,ctx,"academics","view", governance=True)[0]); require_academic_object(s,ctx,s.get(D.AcademicCommittee,committee_id),"read","Committee")
    rows=s.query(D.CommitteeResolution).join(D.CommitteeMeeting,D.CommitteeResolution.meeting_id==D.CommitteeMeeting.id).filter(D.CommitteeMeeting.committee_id==committee_id,D.CommitteeResolution.tenant_id==TENANT).all()
    return {"resolutions":[{"id":x.id,"meeting_id":x.meeting_id,"title":x.title,"decision":x.decision,"status":x.status,"linked_proposal_id":x.linked_proposal_id,"linked_quality_action_id":x.linked_quality_action_id,"linked_planning_item_id":x.linked_planning_item_id} for x in rows]}

@router.post("/academics/committees/resolutions/{resolution_id}/transition")
def transition_resolution(resolution_id:str,body:CommitteeTransitionIn,ctx=Depends(auth),s=Depends(db)):
    require(gate(s,ctx,"academics","manage_committee", governance=True)[0]); row=s.get(D.CommitteeResolution,resolution_id)
    if not row or row.tenant_id != ctx["tenant_id"]: raise HTTPException(404,"Committee resolution not found")
    meeting=s.get(D.CommitteeMeeting,row.meeting_id); committee=require_committee_permission(s,ctx,meeting.committee_id,"approve"); target=body.target_status.upper()
    if target not in {"APPROVED","REJECTED"}: raise HTTPException(422,"Resolution must be approved or rejected")
    if row.status != "DRAFT": raise HTTPException(409,"Committee resolution has already been decided")
    previous=row.status; row.status=target; row.approved_by=ctx["sub"]; row.approved_at=datetime.utcnow(); s.commit(); write_audit(s,ctx["sub"],actor_name(s,ctx),ctx["office_n"],"academic.committee.resolution.transition",f"committee_resolution:{row.id}",previous,target,body.reason)
    _committee_notice(s, committee, "Committee resolution decided", f"Committee {committee.id}; resolution {row.id} is {target.lower()}.", "info", ctx["sub"])
    return {"id":row.id,"status":row.status}

class MemberIn(BaseModel): user_id:str; role:str="member"
@router.post("/academics/committees/{committee_id}/members")
def add_committee_member(committee_id:str,body:MemberIn,ctx=Depends(auth),s=Depends(db)):
    require(gate(s, ctx, "academics", "manage_committee", governance=True)[0])
    committee=require_academic_object(s, ctx, s.get(D.AcademicCommittee,committee_id), "create", "Committee")
    if body.role not in {"chair", "secretary", "member", "observer"}: raise HTTPException(422,"Invalid committee member role")
    if not s.get(User,body.user_id): raise HTTPException(404,"User not found")
    if s.query(D.CommitteeMember).filter(D.CommitteeMember.tenant_id == ctx["tenant_id"], D.CommitteeMember.committee_id == committee_id, D.CommitteeMember.user_id == body.user_id, D.CommitteeMember.active == True).first(): raise HTTPException(409,"User is already an active committee member")
    row=D.CommitteeMember(id=uid(),tenant_id=TENANT,committee_id=committee_id,user_id=body.user_id,role=body.role);s.add(row);s.commit();write_audit(s,ctx["sub"],actor_name(s,ctx),ctx["office_n"],"academic.committee.member.add",f"committee_member:{row.id}","","active",body.user_id)
    notify(s, body.user_id, "Committee membership assigned", f"You were added to committee {committee.id} as {body.role}.", "action")
    return {"id":row.id}

@router.delete("/academics/committees/{committee_id}/members/{member_id}")
def remove_committee_member(committee_id:str,member_id:str,ctx=Depends(auth),s=Depends(db)):
    require(gate(s,ctx,"academics","manage_committee", governance=True)[0]); require_committee_permission(s,ctx,committee_id,"assign")
    row=s.query(D.CommitteeMember).filter(D.CommitteeMember.tenant_id==TENANT,D.CommitteeMember.id==member_id,D.CommitteeMember.committee_id==committee_id,D.CommitteeMember.active==True).first()
    if not row: raise HTTPException(404,"Active committee member not found")
    row.active=False; s.commit(); write_audit(s,ctx["sub"],actor_name(s,ctx),ctx["office_n"],"academic.committee.member.remove",f"committee_member:{row.id}","active","inactive",row.user_id)
    notify(s, row.user_id, "Committee membership ended", f"Your membership in committee {committee_id} is no longer active.", "info")
    return {"id":row.id,"active":False}

@router.get("/academics/committees/{committee_id}/members")
def committee_members(committee_id:str,ctx=Depends(auth),s=Depends(db)):
    require(gate(s,ctx,"academics","view", governance=True)[0]); committee=require_academic_object(s, ctx, s.get(D.AcademicCommittee, committee_id), "read", "Committee");return {"members":[{"id":x.id,"user_id":x.user_id,"role":x.role} for x in s.query(D.CommitteeMember).filter(D.CommitteeMember.tenant_id == ctx["tenant_id"], D.CommitteeMember.committee_id==committee.id,D.CommitteeMember.active==True).all()]}

class CommitteeActionIn(BaseModel): title:str; owner_id:str; deadline:str=""
@router.post("/academics/committees/resolutions/{resolution_id}/actions")
def committee_action(resolution_id:str,body:CommitteeActionIn,ctx=Depends(auth),s=Depends(db)):
    require(gate(s, ctx, "academics", "manage_committee", governance=True)[0])
    resolution=s.get(D.CommitteeResolution,resolution_id)
    if not resolution or resolution.tenant_id != ctx["tenant_id"]: raise HTTPException(404,"Committee resolution not found")
    if resolution.status != "APPROVED": raise HTTPException(409,"Action items require an approved resolution")
    if not s.get(User, body.owner_id): raise HTTPException(404,"Action owner not found")
    meeting=s.get(D.CommitteeMeeting,resolution.meeting_id); committee=require_committee_permission(s,ctx,meeting.committee_id,"assign")
    row=D.CommitteeActionItem(id=uid(),tenant_id=TENANT,resolution_id=resolution_id,school_id=committee.school_id,dept_id=committee.dept_id,title=body.title,owner_id=body.owner_id,deadline=datetime.fromisoformat(body.deadline) if body.deadline else None);s.add(row);s.commit();write_audit(s,ctx["sub"],actor_name(s,ctx),ctx["office_n"],"academic.committee.action.create",f"committee_action:{row.id}","","OPEN",body.title)
    notify(s, body.owner_id, "Committee action assigned", f"Committee {committee.id}; action {row.id} requires your attention.", "action")
    return {"id":row.id,"status":row.status}

@router.get("/academics/committees/action-items")
def committee_action_items(ctx=Depends(auth),s=Depends(db)):
    require(gate(s,ctx,"academics","view", governance=True)[0]); rows=scoped_academic_query(s, D.CommitteeActionItem, ctx).order_by(D.CommitteeActionItem.deadline).all()
    return {"actions":[{"id":x.id,"resolution_id":x.resolution_id,"title":x.title,"owner_id":x.owner_id,"deadline":x.deadline.isoformat() if x.deadline else None,"status":x.status,"evidence":x.evidence,"verification_result":x.verification_result} for x in rows]}

@router.post("/academics/committees/action-items/{action_id}/verify")
def verify_committee_action(action_id:str,body:CommitteeTransitionIn,ctx=Depends(auth),s=Depends(db)):
    require(gate(s,ctx,"academics","manage_committee", governance=True)[0]); row=s.get(D.CommitteeActionItem,action_id)
    if not row or row.tenant_id != ctx["tenant_id"]: raise HTTPException(404,"Committee action not found")
    if row.status == "VERIFIED": raise HTTPException(409,"Committee action is already verified")
    resolution=s.get(D.CommitteeResolution,row.resolution_id); meeting=s.get(D.CommitteeMeeting,resolution.meeting_id); committee=require_committee_permission(s,ctx,meeting.committee_id,"verify")
    if not body.content.strip(): raise HTTPException(422,"Verification evidence is required")
    row.evidence=body.content.strip(); row.verification_result=body.reason.strip() or "Verified"; row.status="VERIFIED"; row.verified_by=ctx["sub"]; row.verified_at=datetime.utcnow(); s.commit(); write_audit(s,ctx["sub"],actor_name(s,ctx),ctx["office_n"],"academic.committee.action.verify",f"committee_action:{row.id}","OPEN","VERIFIED",row.verification_result)
    _committee_notice(s, committee, "Committee action verified", f"Committee {committee.id}; action {row.id} was verified.", "info", ctx["sub"])
    return {"id":row.id,"status":row.status}

@router.get("/academics/attainment")
def attainment(program_id:str="",course_id:str="",ctx=Depends(auth),s=Depends(db)):
    require(gate(s,ctx,"academics","view", governance=True)[0]);
    if program_id: require_academic_object(s, ctx, s.get(D.Program, program_id), "read", "Program")
    courses=scoped_academic_query(s, D.Course, ctx).filter(D.Course.id==course_id).all() if course_id else scoped_academic_query(s, D.Course, ctx).all(); course_ids={x.id for x in courses}; co=s.query(D.CourseOutcome).filter(D.CourseOutcome.tenant_id == ctx["tenant_id"], D.CourseOutcome.course_id.in_(course_ids),D.CourseOutcome.active==True).all() if course_ids else []; mappings=s.query(D.OutcomeMapping).filter(D.OutcomeMapping.tenant_id == ctx["tenant_id"], D.OutcomeMapping.course_outcome_id.in_([x.id for x in co])).all() if co else []; results=s.query(D.StudentSubjectResult).filter(D.StudentSubjectResult.tenant_id == ctx["tenant_id"], D.StudentSubjectResult.course_id.in_(course_ids),D.StudentSubjectResult.outcome.in_(["passed","failed"])).all() if course_ids else []
    by_course={};
    for row in results: by_course.setdefault(row.course_id,[]).append(1 if row.outcome=="passed" else 0)
    sections=s.query(D.Section).filter(D.Section.course_id.in_(course_ids)).all() if course_ids else []
    assessments=s.query(D.Assessment).filter(D.Assessment.tenant_id==ctx["tenant_id"],D.Assessment.section_id.in_([x.id for x in sections])).all() if sections else []
    assessment_ids={x.id for x in assessments}; assessment_maps=s.query(D.AssessmentOutcomeMapping).filter(D.AssessmentOutcomeMapping.tenant_id==ctx["tenant_id"],D.AssessmentOutcomeMapping.assessment_id.in_(assessment_ids)).all() if assessment_ids else []
    marks=s.query(D.Mark).filter(D.Mark.tenant_id==ctx["tenant_id"],D.Mark.assessment_id.in_(assessment_ids),D.Mark.is_valid==True).all() if assessment_ids else []
    mark_by_assessment={}
    for mark in marks: mark_by_assessment.setdefault(mark.assessment_id,[]).append(mark)
    by_co={}
    for mapping in assessment_maps:
        assessment=next((item for item in assessments if item.id==mapping.assessment_id),None)
        values=[100*mark.score/max(assessment.max_marks,1) for mark in mark_by_assessment.get(mapping.assessment_id,[])] if assessment else []
        if values: by_co.setdefault(mapping.course_outcome_id,[]).extend((value,mapping.weight) for value in values)
    co_out=[]
    for row in co:
        values=by_co.get(row.id,[]); vals=by_course.get(row.course_id,[]); value=(sum(score*weight for score,weight in values)/sum(weight for _,weight in values)) if values else (100*sum(vals)/len(vals) if vals else None); co_out.append({"id":row.id,"code":row.code,"course_id":row.course_id,"attainment":round(value,2) if value is not None else None,"evidence":"assessment_marks" if values else "published_results"})
    po_ids={x.program_outcome_id for x in mappings}; po=s.query(D.ProgramOutcome).filter(D.ProgramOutcome.id.in_(po_ids)).all() if po_ids else []
    po_out=[{"id":x.id,"code":x.code,"description":x.description,"attainment":round(sum(y["attainment"] for y in co_out if y["attainment"] is not None and any(m.program_outcome_id==x.id and m.course_outcome_id==y["id"] for m in mappings))/max(1,sum(1 for y in co_out if y["attainment"] is not None and any(m.program_outcome_id==x.id and m.course_outcome_id==y["id"] for m in mappings))),2) if any(m.program_outcome_id==x.id for m in mappings) else None} for x in po]
    return {"course_outcomes":co_out,"program_outcomes":po_out,"mapping_count":len(mappings)}

@router.get("/academics/attainment/alerts")
def attainment_alerts(program_id:str="",course_id:str="",ctx=Depends(auth),s=Depends(db)):
    data=attainment(program_id,course_id,ctx,s); alerts=[]
    targets={x.outcome_id:x for x in s.query(D.OutcomeAttainmentTarget).filter(D.OutcomeAttainmentTarget.tenant_id==TENANT).all()}
    for outcome in data["course_outcomes"] + data["program_outcomes"]:
        target=targets.get(outcome["id"]); threshold=target.threshold if target else 50
        if outcome["attainment"] is not None and outcome["attainment"] < threshold:
            alerts.append({"outcome_id":outcome["id"],"code":outcome["code"],"attainment":outcome["attainment"],"threshold":threshold,"severity":"critical" if outcome["attainment"] < threshold-10 else "warning"})
    return {"alerts":alerts,"count":len(alerts),"linked_quality_reviews":sum(1 for x in s.query(D.AcademicQualityReview).filter(D.AcademicQualityReview.metric_key=="outcome_attainment").all())}


@router.post("/academics/attainment/alerts/link-quality-reviews")
def link_attainment_alerts(ctx=Depends(auth),s=Depends(db)):
    require(gate(s,ctx,"academics","manage_quality", governance=True)[0])
    data=attainment_alerts("","",ctx,s); created=[]
    for alert in data["alerts"]:
        existing=s.query(D.AcademicQualityReview).filter(D.AcademicQualityReview.tenant_id==TENANT,D.AcademicQualityReview.metric_key=="outcome_attainment",D.AcademicQualityReview.scope_ref==alert["outcome_id"],D.AcademicQualityReview.state!="CLOSED").first()
        if existing: continue
        row=D.AcademicQualityReview(id=uid(),tenant_id=TENANT,title=f"Attainment gap: {alert['code']}",scope_level="course",scope_ref=alert["outcome_id"],metric_key="outcome_attainment",metric_value=alert["attainment"],threshold=alert["threshold"],deviation=f"{alert['code']} is below threshold",state="OPEN",created_by=ctx["sub"],updated_at=datetime.utcnow()); s.add(row); created.append(row.id)
    s.commit(); return {"created_review_ids":created,"count":len(created)}


@router.get("/academics/attainment/aggregate")
def attainment_aggregate(level:str="course",term:str="",ctx=Depends(auth),s=Depends(db)):
    require(gate(s,ctx,"academics","view", governance=True)[0])
    levels={"student","section","course","program","department","semester"}
    if level not in levels: raise HTTPException(422,"Unknown attainment aggregation level")
    sections=s.query(D.Section).filter(D.Section.tenant_id==TENANT).all(); section_map={x.id:x for x in sections}; course_map={x.id:x for x in s.query(D.Course).filter(D.Course.tenant_id==TENANT).all()}; students={x.id:x for x in s.query(D.Student).filter(D.Student.tenant_id==TENANT).all()}
    assessments=s.query(D.Assessment).filter(D.Assessment.tenant_id==TENANT).all(); assessment_map={x.id:x for x in assessments}; marks=s.query(D.Mark).filter(D.Mark.tenant_id==TENANT,D.Mark.is_valid==True).all(); aggregates={}
    for mark in marks:
        assessment=assessment_map.get(mark.assessment_id); section=section_map.get(assessment.section_id) if assessment else None
        if not section: continue
        course=course_map.get(section.course_id); student_key=mark.student_id
        if level=="student": key=student_key; label=students.get(student_key).name if students.get(student_key) else student_key
        elif level=="section": key=section.id; label=section.section_code
        elif level=="course": key=course.id if course else section.course_id; label=course.code if course else section.course_id
        elif level=="program": key=course.program_id if course else ""; label=key
        elif level=="department": key=course.dept_id if course else ""; label=key
        else: key=assessment.academic_year or term or "unspecified"; label=key
        if term and level!="semester" and (assessment.academic_year or "") != term: continue
        score=100*mark.score/max(assessment.max_marks,1); bucket=aggregates.setdefault(key,{"id":key,"label":label,"scores":[]}); bucket["scores"].append(score)
    result=[{"id":x["id"],"label":x["label"],"attainment":round(sum(x["scores"])/len(x["scores"]),2),"evidence_count":len(x["scores"]),"term":term} for x in aggregates.values()]
    return {"level":level,"term":term,"aggregates":result}


@router.get("/academics/attainment/validation")
def attainment_validation(term:str="",ctx=Depends(auth),s=Depends(db)):
    require(gate(s,ctx,"academics","view", governance=True)[0])
    assessments=s.query(D.Assessment).filter(D.Assessment.tenant_id==TENANT).all(); assessment_ids={x.id for x in assessments}
    mappings=s.query(D.AssessmentOutcomeMapping).filter(D.AssessmentOutcomeMapping.tenant_id==TENANT,D.AssessmentOutcomeMapping.assessment_id.in_(assessment_ids)).all() if assessment_ids else []
    marks=s.query(D.Mark).filter(D.Mark.tenant_id==TENANT,D.Mark.assessment_id.in_(assessment_ids),D.Mark.is_valid==True).all() if assessment_ids else []
    duplicate_keys={}
    for mark in marks: duplicate_keys[(mark.assessment_id,mark.student_id)]=duplicate_keys.get((mark.assessment_id,mark.student_id),0)+1
    unmapped_assessments=[x.id for x in assessments if not any(m.assessment_id==x.id for m in mappings)]
    return {"term":term,"assessments":len(assessments),"mapped_assessments":len(assessments)-len(unmapped_assessments),"marks":len(marks),"unmapped_assessment_ids":unmapped_assessments,"duplicate_mark_keys":[{"assessment_id":key[0],"student_id":key[1],"count":count} for key,count in duplicate_keys.items() if count>1],"valid":not unmapped_assessments and not any(count>1 for count in duplicate_keys.values())}

@router.post("/academics/timetable/readiness/{exception_id}/resolve")
def resolve_timetable_exception(exception_id:str,ctx=Depends(auth),s=Depends(db)):
    require(gate(s, ctx, "academics", "resolve_exception")[0])
    row=require_academic_object(s, ctx, s.get(D.TimetableException,exception_id), "resolve", "Timetable exception")
    if row.status == "RESOLVED": raise HTTPException(409,"Timetable exception is already resolved")
    previous=row.status; row.status="RESOLVED";row.resolved_by=ctx["sub"];row.resolved_at=datetime.utcnow();s.commit();write_audit(s,ctx["sub"],actor_name(s,ctx),ctx["office_n"],"academic.timetable.exception.resolve",f"timetable_exception:{row.id}",previous,row.status,"");return {"id":row.id,"status":row.status}

@router.get("/academics/outcomes")
def outcomes(program_id:str="",course_id:str="",ctx=Depends(auth),s=Depends(db)):
    require(gate(s,ctx,"academics","view", governance=True)[0]);
    if program_id: require_academic_object(s, ctx, s.get(D.Program, program_id), "read", "Program")
    if course_id: require_academic_object(s, ctx, s.get(D.Course, course_id), "read", "Course")
    po=s.query(D.ProgramOutcome).filter(D.ProgramOutcome.tenant_id == ctx["tenant_id"],D.ProgramOutcome.program_id==program_id).all() if program_id else []; co=s.query(D.CourseOutcome).filter(D.CourseOutcome.tenant_id == ctx["tenant_id"],D.CourseOutcome.course_id==course_id).all() if course_id else []; return {"program_outcomes":[{"id":x.id,"code":x.code,"description":x.description} for x in po],"course_outcomes":[{"id":x.id,"code":x.code,"description":x.description} for x in co]}

class OutcomeIn(BaseModel): code:str; description:str; program_id:str=""; course_id:str=""
@router.post("/academics/outcomes/program")
def add_program_outcome(body:OutcomeIn,ctx=Depends(auth),s=Depends(db)):
    require(gate(s, ctx, "academics", "manage_outcomes", governance=True)[0])
    program=require_academic_object(s, ctx, s.get(D.Program, body.program_id), "create", "Program"); row=D.ProgramOutcome(id=uid(),tenant_id=TENANT,program_id=program.id,code=body.code,description=body.description);s.add(row);s.commit();write_audit(s,ctx["sub"],actor_name(s,ctx),ctx["office_n"],"academic.outcome.program.create",f"program_outcome:{row.id}","","active",body.code);return {"id":row.id}
@router.post("/academics/outcomes/course")
def add_course_outcome(body:OutcomeIn,ctx=Depends(auth),s=Depends(db)):
    require(gate(s, ctx, "academics", "manage_outcomes", governance=True)[0])
    course=require_academic_object(s, ctx, s.get(D.Course, body.course_id), "create", "Course"); row=D.CourseOutcome(id=uid(),tenant_id=TENANT,course_id=course.id,code=body.code,description=body.description);s.add(row);s.commit();write_audit(s,ctx["sub"],actor_name(s,ctx),ctx["office_n"],"academic.outcome.course.create",f"course_outcome:{row.id}","","active",body.code);return {"id":row.id}
@router.post("/academics/outcomes/map")
def map_outcomes(body:dict,ctx=Depends(auth),s=Depends(db)):
    require(gate(s, ctx, "academics", "manage_outcomes", governance=True)[0])
    course_outcome=require_academic_object(s, ctx, s.get(D.CourseOutcome, body["course_outcome_id"]), "create", "Course outcome")
    program_outcome=require_academic_object(s, ctx, s.get(D.ProgramOutcome, body["program_outcome_id"]), "create", "Program outcome")
    row=D.OutcomeMapping(id=uid(),tenant_id=TENANT,course_outcome_id=course_outcome.id,program_outcome_id=program_outcome.id,weight=float(body.get("weight",1)));s.add(row);s.commit();write_audit(s,ctx["sub"],actor_name(s,ctx),ctx["office_n"],"academic.outcome.mapping.create",f"outcome_mapping:{row.id}","","active",f"{course_outcome.id}->{program_outcome.id}");return {"id":row.id}

@router.post("/academics/outcomes/assessment-map")
def map_assessment_outcome(body:dict,ctx=Depends(auth),s=Depends(db)):
    require(gate(s,ctx,"academics","manage_outcomes", governance=True)[0])
    assessment=require_tenant(s.get(D.Assessment,body.get("assessment_id")),ctx,"Assessment")
    outcome=require_tenant(s.get(D.CourseOutcome,body.get("course_outcome_id")),ctx,"Course outcome")
    weight=float(body.get("weight",1))
    if weight <= 0: raise HTTPException(422,"Weight must be positive")
    row=D.AssessmentOutcomeMapping(id=uid(),tenant_id=TENANT,assessment_id=assessment.id,course_outcome_id=outcome.id,weight=weight,target=float(body.get("target",60)));s.add(row);s.commit();return {"id":row.id}

@router.post("/academics/outcomes/targets")
def set_outcome_target(body:dict,ctx=Depends(auth),s=Depends(db)):
    require(gate(s,ctx,"academics","manage_outcomes", governance=True)[0])
    target=float(body.get("target",60)); threshold=float(body.get("threshold",50))
    if not 0 <= threshold <= target <= 100: raise HTTPException(422,"Targets must satisfy 0 <= threshold <= target <= 100")
    row=D.OutcomeAttainmentTarget(id=uid(),tenant_id=TENANT,outcome_type=body["outcome_type"],outcome_id=body["outcome_id"],aggregation_level=body.get("aggregation_level","course"),target=target,threshold=threshold,term=body.get("term",""));s.add(row);s.commit();return {"id":row.id,"target":row.target,"threshold":row.threshold}

class PlanIn(BaseModel):
    source_term:str
    target_term:str
    summary:str=""
    risks:list[str]=[]
    actions:list[str]=[]
    dependencies:list[str]=[]
    evidence_links:list[str]=[]
    quality_review_ids:list[str]=[]
    corrective_action_ids:list[str]=[]
    curriculum_revision_ids:list[str]=[]
    program_change_ids:list[str]=[]
    faculty_allocation_ids:list[str]=[]
    calendar_milestone_ids:list[str]=[]
    timetable_resource_ids:list[str]=[]
@router.post("/academics/next-semester-plans")
def create_next_plan(body:PlanIn,ctx=Depends(auth),s=Depends(db)):
    require(gate(s, ctx, "academics", "manage_planning", governance=True)[0])
    links={key:getattr(body,key) for key in ("quality_review_ids","corrective_action_ids","curriculum_revision_ids","program_change_ids","faculty_allocation_ids","calendar_milestone_ids","timetable_resource_ids")}
    row=D.NextSemesterPlan(id=uid(),tenant_id=TENANT,source_term=body.source_term,target_term=body.target_term,summary=body.summary,risks_json=json.dumps(body.risks),actions_json=json.dumps(body.actions),dependencies_json=json.dumps(body.dependencies),evidence_links_json=json.dumps({"evidence":body.evidence_links,"links":links}),created_by=ctx["sub"]);s.add(row);s.commit();write_audit(s,ctx["sub"],actor_name(s,ctx),ctx["office_n"],"academic.plan.create",f"next_semester_plan:{row.id}","","DRAFT",body.summary);return {"id":row.id,"state":row.state}
@router.get("/academics/next-semester-plans")
def next_plans(ctx=Depends(auth),s=Depends(db)):
    require(gate(s,ctx,"academics","view", governance=True)[0]);return {"states":["DRAFT","SUBMITTED","REVIEWED","APPROVED","EXECUTING","COMPLETED"],"plans":[{"id":x.id,"source_term":x.source_term,"target_term":x.target_term,"summary":x.summary,"state":x.state,"risks":json.loads(x.risks_json or '[]'),"actions":json.loads(x.actions_json or '[]'),"dependencies":json.loads(x.dependencies_json or '[]'),"evidence_links":json.loads(x.evidence_links_json or '[]')} for x in s.query(D.NextSemesterPlan).filter(D.NextSemesterPlan.tenant_id == ctx["tenant_id"]).order_by(desc(D.NextSemesterPlan.created_at)).all()]}

@router.get("/academics/next-semester-plans/compare")
def compare_next_plans(source_term:str, target_term:str,ctx=Depends(auth),s=Depends(db)):
    require(gate(s,ctx,"academics","view", governance=True)[0])
    rows=s.query(D.NextSemesterPlan).filter(D.NextSemesterPlan.tenant_id==TENANT,D.NextSemesterPlan.source_term==source_term,D.NextSemesterPlan.target_term==target_term).all()
    return {"source_term":source_term,"target_term":target_term,"plans":[{"id":x.id,"state":x.state,"actions":json.loads(x.actions_json or '[]'),"dependencies":json.loads(x.dependencies_json or '[]'),"evidence_links":json.loads(x.evidence_links_json or '[]')} for x in rows],"summary":{"plans":len(rows),"approved":sum(1 for x in rows if x.state=="APPROVED"),"completed":sum(1 for x in rows if x.state=="COMPLETED")}}

@router.post("/academics/next-semester-plans/{plan_id}/transition")
def transition_next_plan(plan_id:str,body:CommitteeTransitionIn,ctx=Depends(auth),s=Depends(db)):
    require(gate(s,ctx,"academics","manage_planning", governance=True)[0]); row=require_tenant(s.get(D.NextSemesterPlan,plan_id),ctx,"Next-semester plan"); target=body.target_status.upper()
    allowed={"DRAFT":"SUBMITTED","SUBMITTED":"REVIEWED","REVIEWED":"APPROVED","APPROVED":"EXECUTING","EXECUTING":"COMPLETED"}
    if allowed.get(row.state)!=target: raise HTTPException(409,f"Transition {row.state} -> {target} is not allowed")
    if target=="APPROVED" and (not json.loads(row.evidence_links_json or "{}")): raise HTTPException(409,"Prior-semester evidence is required before approval")
    row.state=target; row.approved_by=ctx["sub"] if target=="APPROVED" else row.approved_by; row.updated_at=datetime.utcnow(); s.commit(); return {"id":row.id,"state":row.state}


# Curriculum ownership sits with the academic unit.  The HOD originates a
# curriculum change and the Dean is the independent academic authority that
# reviews it.  Academic Coordinators consume approved, effective curricula to
# plan offerings and delivery; they must not originate curriculum changes.
CURRICULUM_PROPOSERS = {10}


def _publish_curriculum_version_from_approval(s, proposal, course, ctx, payload):
    """Materialise the approved course change as the single effective source
    for downstream offerings.  This is intentionally part of Dean approval so
    a coordinator can never select an unapproved curriculum snapshot.
    """
    program = s.get(D.Program, payload.get("program_id") or proposal.program_id)
    if not program or program.tenant_id != proposal.tenant_id or program.dept_id != proposal.dept_id:
        raise HTTPException(422, "An in-scope programme is required before the curriculum can become effective")

    course.program_id = program.id
    same_term = s.query(D.CurriculumVersion).filter(
        D.CurriculumVersion.tenant_id == proposal.tenant_id,
        D.CurriculumVersion.program_id == program.id,
        D.CurriculumVersion.effective_term == payload["effective_term"].strip(),
    ).order_by(desc(D.CurriculumVersion.version)).all()
    previous = next((row for row in same_term if row.status == "effective"), None)
    if previous:
        snapshot = list(json.loads(previous.snapshot_json or "[]"))
    else:
        baseline = s.query(D.Course).filter(
            D.Course.tenant_id == proposal.tenant_id,
            D.Course.dept_id == program.dept_id,
            D.Course.status == "Active",
        ).all()
        snapshot = [{"id": row.id, "code": row.code, "title": row.title,
                     "credits": row.credits, "semester": row.semester} for row in baseline]

    course_item = {"id": course.id, "code": course.code, "title": course.title,
                   "credits": course.credits, "semester": course.semester}
    snapshot = [item for item in snapshot if item.get("id") != course.id]
    snapshot.append(course_item)
    snapshot.sort(key=lambda item: (int(item.get("semester") or 0), item.get("code") or ""))
    version = (same_term[0].version + 1) if same_term else 1
    for row in same_term:
        if row.status == "effective":
            row.status = "archived"
    curriculum = D.CurriculumVersion(
        id=uid(), tenant_id=proposal.tenant_id, program_id=program.id,
        regulation=course.regulation, effective_term=payload["effective_term"].strip(),
        version=version, status="effective", snapshot_json=json.dumps(snapshot),
        source_proposal_id=proposal.id, created_by=ctx["sub"], effective_at=datetime.utcnow(),
    )
    s.add(curriculum); s.flush()
    checksum = hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()
    s.add(D.CurriculumSnapshot(id=uid(), tenant_id=proposal.tenant_id,
                                curriculum_version_id=curriculum.id,
                                course_set_json=json.dumps(snapshot), checksum=checksum))
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"],
                "academic.curriculum.version.publish", f"curriculum_version:{curriculum.id}",
                "", "effective",
                f"Generated from approved proposal {proposal.id}; programme {program.code}; version {version}",
                commit=False)
    return curriculum, program


def _curriculum_proposal_payload(s, proposal):
    result = _proposal_payload(s, proposal)
    course = s.get(D.Course, proposal.implementation_ref) if proposal.implementation_ref else None
    # Implementation readiness is derived from the records created after the
    # governed decision.  Do not present workflow guidance as if it were a
    # completed CO/PO or delivery configuration.
    if not course:
        result["implementation_status"] = {
            "course": {"complete": False, "detail": "Created only after approval"},
            "outcomes": {"complete": False, "detail": "Not available until a course record is created"},
            "delivery": {"complete": False, "detail": "Not available until a course record is created"},
        }
        return result
    outcomes = s.query(D.CourseOutcome).filter(
        D.CourseOutcome.tenant_id == course.tenant_id,
        D.CourseOutcome.course_id == course.id,
        D.CourseOutcome.active == True,
    ).all()
    outcome_ids = {row.id for row in outcomes}
    mapped_outcome_ids = {
        row.course_outcome_id for row in s.query(D.OutcomeMapping).filter(
            D.OutcomeMapping.tenant_id == course.tenant_id,
            D.OutcomeMapping.course_outcome_id.in_(outcome_ids) if outcome_ids else text("1=0"),
        ).all()
    }
    sections = s.query(D.Section).filter(
        D.Section.tenant_id == course.tenant_id, D.Section.course_id == course.id,
    ).all()
    section_ids = {row.id for row in sections}
    scheduled_section_ids = {
        row.section_id for row in s.query(D.TimetableEntry).filter(
            D.TimetableEntry.tenant_id == course.tenant_id,
            D.TimetableEntry.section_id.in_(section_ids) if section_ids else text("1=0"),
            D.TimetableEntry.status == "active",
        ).all()
    }
    assigned = sum(1 for row in sections if row.faculty_person_id)
    scheduled = sum(1 for row in sections if row.id in scheduled_section_ids)
    result["implementation_status"] = {
        "course": {"complete": True, "detail": f"{course.code} — {course.title} ({course.id})"},
        "outcomes": {
            "complete": bool(outcomes) and len(mapped_outcome_ids) == len(outcome_ids),
            "detail": f"{len(outcomes)} COs; {len(mapped_outcome_ids)}/{len(outcomes)} mapped to PO",
        },
        "delivery": {
            "complete": bool(sections) and assigned == len(sections) and scheduled == len(sections),
            "detail": f"{len(sections)} section(s); {assigned}/{len(sections)} faculty assigned; {scheduled}/{len(sections)} timetabled",
        },
    }
    return result


@router.get("/curriculum/proposals")
def curriculum_proposals(state: str = "", ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "academics", "view")[0])
    query = s.query(D.AcademicProposal).filter(D.AcademicProposal.tenant_id == ctx["tenant_id"], D.AcademicProposal.proposal_type == "curriculum")
    if state:
        query = query.filter(D.AcademicProposal.state == state.upper())
    if ctx["office_n"] != 6:
        query = query.filter(D.AcademicProposal.scope_ref == (actor_department_id(s, ctx) or "__no_scope__"))
    allowed_departments = s.query(D.Department).filter(D.Department.tenant_id == ctx["tenant_id"])
    if ctx["office_n"] != 6:
        department_id = actor_department_id(s, ctx)
        allowed_departments = allowed_departments.filter(D.Department.id == (department_id or "__no_scope__"))
    available_programs = scoped_academic_query(s, D.Program, ctx).order_by(D.Program.name).all()
    return {"proposals": [_curriculum_proposal_payload(s, row) for row in query.order_by(desc(D.AcademicProposal.updated_at)).all()],
            "can_propose": ctx["office_n"] in CURRICULUM_PROPOSERS, "can_decide": ctx["office_n"] == 6,
            "proposal_departments": [{"id": row.id, "code": row.code, "name": row.name} for row in allowed_departments.order_by(D.Department.code).all()],
            "programs": [{"id": row.id, "code": row.code, "name": row.name, "dept_id": row.dept_id} for row in available_programs]}


@router.get("/curriculum/proposals/{proposal_id}")
def curriculum_proposal_detail(proposal_id: str, ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "academics", "view", governance=True)[0])
    proposal = require_academic_object(s, ctx, s.get(D.AcademicProposal, proposal_id), "read", "Curriculum proposal")
    if proposal.proposal_type != "curriculum": raise HTTPException(404, "Curriculum proposal not found")
    return {"proposal": _curriculum_proposal_payload(s, proposal)}


@router.post("/curriculum/proposals")
def create_curriculum_proposal(body: CurriculumProposalIn, ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "academics", "view")[0])
    if ctx["office_n"] not in CURRICULUM_PROPOSERS:
        raise HTTPException(403, "Only the HOD can propose curriculum changes")
    dept = require_academic_object(s, ctx, s.query(D.Department).filter(D.Department.tenant_id == ctx["tenant_id"], D.Department.code == body.dept_code.strip()).first(), "create", "Department")
    program = require_academic_object(s, ctx, s.get(D.Program, body.program_id), "create", "Programme")
    if program.tenant_id != ctx["tenant_id"] or program.dept_id != dept.id:
        raise HTTPException(403, "The selected programme is outside the selected department")
    existing = require_academic_object(s, ctx, s.get(D.Course, body.course_id), "create", "Course") if body.course_id else None
    if existing and existing.dept_id != dept.id: raise HTTPException(403, "Course is outside the selected department scope")
    code = body.code.strip().upper()
    duplicate = s.query(D.Course).filter(D.Course.tenant_id == ctx["tenant_id"], func.upper(D.Course.code) == code).first()
    if duplicate and (not existing or duplicate.id != existing.id):
        raise HTTPException(409, f"Subject code '{code}' already exists in this institute. Choose a different code for a new subject.")
    payload = body.model_dump()
    payload["code"] = code; payload["dept_id"] = dept.id
    title = f"{'Revise' if existing else 'Add'} {code} — {body.title.strip()}"
    now = datetime.utcnow()
    proposal = D.AcademicProposal(id=uid(), tenant_id=TENANT, proposal_type="curriculum", title=title,
                                  scope_level="department", scope_ref=dept.id, school_id=dept.school_id, dept_id=dept.id, program_id=program.id, state="DRAFT", version_no=1, submitted_by=ctx["sub"], submitted_office_n=ctx["office_n"],
                                  assigned_to_office_n=6, due_at=now + timedelta(days=10), created_at=now, updated_at=now)
    s.add(proposal); s.flush()
    s.add(D.AcademicProposalVersion(id=uid(), tenant_id=TENANT, proposal_id=proposal.id, version_no=1,
                                    payload_json=json.dumps(payload), rationale=body.rationale.strip(), created_by=ctx["sub"]))
    _proposal_event(s, proposal, ctx, "", "DRAFT", body.rationale)
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "academic.curriculum.proposal.create", f"academic_proposal:{proposal.id}", "", "DRAFT", body.rationale, commit=False); s.commit()
    return {"proposal": _curriculum_proposal_payload(s, proposal)}


@router.post("/curriculum/proposals/{proposal_id}/submit")
def submit_curriculum_proposal(proposal_id: str, body: AcademicProposalTransitionIn, ctx=Depends(auth), s=Depends(db)):
    if ctx["office_n"] not in CURRICULUM_PROPOSERS:
        raise HTTPException(403, "Only the HOD can submit or resubmit curriculum changes")
    proposal = require_academic_object(s, ctx, s.get(D.AcademicProposal, proposal_id), "submit", "Curriculum proposal")
    if not proposal or proposal.proposal_type != "curriculum": raise HTTPException(404, "Curriculum proposal not found")
    if proposal.submitted_by != ctx["sub"] or proposal.state not in {"DRAFT", "RETURNED", "CLARIFICATION_REQUIRED"}: raise HTTPException(409, "Proposal cannot be submitted in its current state")
    if proposal.status_version != body.expected_status_version: raise HTTPException(409, "Proposal changed; reload before submitting")
    previous = proposal.state; proposal.state = "RESUBMITTED" if previous != "DRAFT" else "SUBMITTED"; proposal.status_version += 1; proposal.updated_at = datetime.utcnow()
    _proposal_event(s, proposal, ctx, previous, proposal.state, body.reason)
    dean = s.query(User).filter(User.office_n == 6).first()
    if dean: _proposal_notice(s, dean.id, "Curriculum decision required", proposal.title)
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "academic.curriculum.proposal.submit", f"academic_proposal:{proposal.id}", previous, proposal.state, body.reason, commit=False); s.commit()
    return {"proposal": _curriculum_proposal_payload(s, proposal)}


@router.post("/curriculum/proposals/{proposal_id}/decision/{decision}")
def decide_curriculum_proposal(proposal_id: str, decision: str, body: AcademicProposalTransitionIn, ctx=Depends(auth), s=Depends(db)):
    # A VP can never become an alternate approver merely because it has a
    # general academic approval entitlement. Curriculum remains a Dean-owned
    # academic governance decision.
    if ctx["office_n"] != 6:
        raise HTTPException(403, "Only Dean Academics may decide a curriculum proposal")
    require(gate(s, ctx, "academics", "approve_proposal" if decision.lower() == "approve" else "reject_proposal")[0])
    proposal = require_academic_object(s, ctx, s.query(D.AcademicProposal).filter(D.AcademicProposal.id == proposal_id).with_for_update().first(), "approve", "Curriculum proposal")
    prevent_self_approval(proposal, ctx)
    if proposal.proposal_type != "curriculum": raise HTTPException(404, "Curriculum proposal not found")
    proposer = s.get(User, proposal.submitted_by)
    if proposal.submitted_office_n not in CURRICULUM_PROPOSERS or not proposer or proposer.office_n not in CURRICULUM_PROPOSERS:
        raise HTTPException(409, "This legacy curriculum proposal was not originated by the HOD and must be recreated through the current workflow")
    target = {"approve": "APPROVED", "reject": "REJECTED", "return": "RETURNED", "clarification": "CLARIFICATION_REQUIRED", "escalate": "ESCALATED"}.get(decision.lower())
    if not target or proposal.state not in {"SUBMITTED", "RESUBMITTED"}: raise HTTPException(409, "Invalid curriculum decision")
    validate_transition(s, proposal, target, body.expected_status_version, ctx, body.reason)
    if proposal.status_version != body.expected_status_version: raise HTTPException(409, "Proposal changed; reload before deciding")
    claim_proposal_transition(s, proposal, body.expected_status_version, {"SUBMITTED", "RESUBMITTED"})
    if target != "APPROVED" and not body.reason.strip(): raise HTTPException(422, "A decision reason is required")
    previous = proposal.state; proposal.state = target; proposal.status_version += 1; proposal.updated_at = datetime.utcnow()
    if target == "APPROVED":
        payload = json.loads(_proposal_version(s, proposal).payload_json)
        required_fields = ("dept_id", "code", "title", "credits", "semester")
        missing_fields = [field for field in required_fields if payload.get(field) in (None, "")]
        if missing_fields:
            s.rollback()
            raise HTTPException(422, f"Curriculum proposal is missing required fields: {', '.join(missing_fields)}")
        course = s.get(D.Course, payload.get("course_id")) if payload.get("course_id") else None
        if not course:
            course = D.Course(id=uid(), tenant_id=TENANT, dept_id=payload["dept_id"]); s.add(course)
        for key in ("code", "title", "credits", "semester", "regulation", "course_type", "category", "ltp", "prerequisite", "description"):
            setattr(course, key, payload.get(key, getattr(course, key, "")))
        course.status = "Active"; s.flush(); proposal.implementation_ref = course.id
        curriculum, program = _publish_curriculum_version_from_approval(s, proposal, course, ctx, payload)
        _notify_timetable_office(s, 17, "Approved curriculum ready for course offerings",
                                 f"Curriculum proposal {proposal.id} created effective version {curriculum.id} for {program.code}, {curriculum.effective_term}.")
    elif target == "ESCALATED": proposal.escalated_to_office_n = 4
    _proposal_event(s, proposal, ctx, previous, target, body.reason)
    submitter = s.get(User, proposal.submitted_by)
    if submitter: _proposal_notice(s, submitter.id, f"Curriculum proposal {target.lower().replace('_', ' ')}", proposal.title, "info" if target == "APPROVED" else "action")
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "academic.curriculum.proposal.decision", f"academic_proposal:{proposal.id}", previous, target, body.reason, commit=False); s.commit()
    return {"proposal": _curriculum_proposal_payload(s, proposal)}


@router.post("/curriculum/proposals/{proposal_id}/materialize")
def materialize_approved_curriculum_proposal(proposal_id: str, body: CurriculumMaterializeIn, ctx=Depends(auth), s=Depends(db)):
    """One-time controlled remediation for an approved legacy proposal that
    predates programme-bound effective curriculum versions.  It cannot approve
    a proposal or alter its academic payload; it only completes downstream
    versioning after an explicit Dean programme selection.
    """
    if ctx["office_n"] != 6:
        raise HTTPException(403, "Only Dean Academics may complete legacy curriculum versioning")
    proposal = require_academic_object(s, ctx, s.query(D.AcademicProposal).filter(D.AcademicProposal.id == proposal_id).with_for_update().first(), "approve", "Curriculum proposal")
    if not proposal or proposal.proposal_type != "curriculum":
        raise HTTPException(404, "Curriculum proposal not found")
    proposer = s.get(User, proposal.submitted_by)
    if proposal.state != "APPROVED" or proposal.submitted_office_n not in CURRICULUM_PROPOSERS or not proposer or proposer.office_n not in CURRICULUM_PROPOSERS:
        raise HTTPException(409, "Only an HOD-originated approved curriculum proposal can be materialized")
    if s.query(D.CurriculumVersion).filter(D.CurriculumVersion.tenant_id == proposal.tenant_id, D.CurriculumVersion.source_proposal_id == proposal.id).first():
        raise HTTPException(409, "An effective curriculum version already exists for this proposal")
    course = s.get(D.Course, proposal.implementation_ref)
    if not course:
        raise HTTPException(409, "The approved proposal has no course record to materialize")
    payload = json.loads(_proposal_version(s, proposal).payload_json)
    payload["program_id"] = body.program_id
    proposal.program_id = body.program_id
    curriculum, program = _publish_curriculum_version_from_approval(s, proposal, course, ctx, payload)
    _notify_timetable_office(s, 17, "Approved curriculum ready for course offerings",
                             f"Curriculum proposal {proposal.id} created effective version {curriculum.id} for {program.code}, {curriculum.effective_term}.")
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"],
                "academic.curriculum.version.materialize", f"academic_proposal:{proposal.id}",
                "APPROVED", "APPROVED", f"Materialized effective curriculum version {curriculum.id}", commit=False)
    s.commit()
    return {"proposal_id": proposal.id, "curriculum_version_id": curriculum.id,
            "program_id": program.id, "status": curriculum.status, "version": curriculum.version}


@router.post("/academics/courses")
def create_course(body: CourseIn, ctx=Depends(auth), s=Depends(db)):
    if not is_operational_superadmin(ctx):
        raise HTTPException(410, "Curriculum changes must be submitted as governed proposals")
    dec, _ = gate(s, ctx, "academics", "create_course")
    require(dec)
    code = body.code.strip().upper()
    if not code or not body.title.strip() or body.credits < 1 or body.semester not in range(1, 9):
        raise HTTPException(400, "Provide a course code, title, valid credits, and semester (1–8).")
    if s.query(D.Course).filter(D.Course.code == code).first():
        raise HTTPException(400, "A course with this code already exists.")
    dept = s.query(D.Department).filter(D.Department.code == body.dept_code).first()
    if not dept:
        raise HTTPException(400, "Choose a valid department.")
    program = s.query(D.Program).filter(D.Program.dept_id == dept.id, D.Program.level == "UG").first()
    course = D.Course(id=uid(), tenant_id=TENANT, dept_id=dept.id, program_id=program.id if program else None,
                      code=code, title=body.title.strip(), credits=body.credits, semester=body.semester,
                      description=body.description.strip(), regulation=body.regulation.strip() or "R2023",
                      course_type=body.course_type, category=body.category.strip() or "Professional Core",
                      ltp=body.ltp.strip(), prerequisite=body.prerequisite.strip(), status="Active")
    s.add(course); s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "course.create", f"course:{course.id}", "", "Active", f"Created {code} — {course.title}")
    return {"id": course.id, "decision": dec.as_dict()}


class CourseOfferingIn(BaseModel):
    course_id: str
    program_id: str
    # Required when creating an offering. Kept optional in this shared update
    # contract so legacy offerings can still receive non-curriculum edits.
    curriculum_version_id: str = ""
    academic_year: str
    term: str
    semester: int
    course_start_date: str | None = None
    expected_completion_date: str | None = None


class CourseOfferingStatusIn(BaseModel):
    status: str


def _prefetch_offering_payloads(s, rows):
    """Return a request-scoped read model for the execution board.

    The board can contain many offerings.  Fetching each related record inside
    its serializer made a remote PostgreSQL deployment issue hundreds of small
    round trips and could exhaust the proxy timeout.
    """
    offering_ids = [row.id for row in rows]
    if not offering_ids:
        return {}
    course_ids = {row.course_id for row in rows}
    program_ids = {row.program_id for row in rows}
    terms = {row.term for row in rows}
    courses = {item.id: item for item in s.query(D.Course).filter(D.Course.id.in_(course_ids)).all()}
    programs = {item.id: item for item in s.query(D.Program).filter(D.Program.id.in_(program_ids)).all()}
    departments = {item.id: item for item in s.query(D.Department).filter(D.Department.id.in_({program.dept_id for program in programs.values() if program.dept_id})).all()}
    hods = {item.offering_id: item for item in s.query(D.HODInput).filter(D.HODInput.offering_id.in_(offering_ids)).all()}
    sections_by_offering = {}
    sections = s.query(D.Section).filter(D.Section.offering_id.in_(offering_ids)).all()
    for item in sections:
        sections_by_offering.setdefault(item.offering_id, []).append(item)
    section_ids = [item.id for item in sections]
    section_to_offering = {item.id: item.offering_id for item in sections}
    allocations_by_offering, global_allocations_by_term = {}, {}
    allocation_predicates = [D.FacultyAllocation.offering_id.in_(offering_ids), D.FacultyAllocation.term.in_(terms)]
    if section_ids:
        allocation_predicates.append(D.FacultyAllocation.section_id.in_(section_ids))
    for item in s.query(D.FacultyAllocation).filter(D.FacultyAllocation.tenant_id == TENANT, or_(*allocation_predicates)).all():
        target_offering = item.offering_id or section_to_offering.get(item.section_id)
        if target_offering in offering_ids:
            allocations_by_offering.setdefault(target_offering, []).append(item)
        if item.section_id is None and item.term in terms:
            global_allocations_by_term.setdefault(item.term, []).append(item)
    plans_by_offering = {}
    for item in s.query(D.TimetablePlanWorkflow).filter(D.TimetablePlanWorkflow.tenant_id == TENANT, D.TimetablePlanWorkflow.offering_id.in_(offering_ids)).order_by(desc(D.TimetablePlanWorkflow.updated_at)).all():
        plans_by_offering.setdefault(item.offering_id, []).append(item)
    sessions_by_offering = {offering_id: [] for offering_id in offering_ids}
    if section_ids:
        for item in s.query(D.ClassSession).filter(D.ClassSession.tenant_id == TENANT, D.ClassSession.section_id.in_(section_ids)).all():
            sessions_by_offering.setdefault(section_to_offering.get(item.section_id), []).append(item)
    issues_by_offering = {offering_id: [] for offering_id in offering_ids}
    for item in s.query(D.CurriculumExecutionIssue).filter(D.CurriculumExecutionIssue.offering_id.in_(offering_ids)).order_by(desc(D.CurriculumExecutionIssue.updated_at)).all():
        issues_by_offering.setdefault(item.offering_id, []).append(item)
    enrollment_counts = dict(s.query(D.Enrollment.section_id, func.count(D.Enrollment.id)).filter(D.Enrollment.section_id.in_(section_ids) if section_ids else false(), D.Enrollment.status == "enrolled").group_by(D.Enrollment.section_id).all())
    faculty_ids = {item.faculty_person_id for item in sections if item.faculty_person_id}
    faculty_ids.update(item.faculty_person_id for values in allocations_by_offering.values() for item in values)
    faculty_ids.update(item.faculty_person_id for values in global_allocations_by_term.values() for item in values)
    staff = {item.id: item for item in s.query(D.StaffMember).filter(D.StaffMember.id.in_(faculty_ids) if faculty_ids else false()).all()}
    return {"courses": courses, "programs": programs, "departments": departments, "hods": hods, "sections": sections_by_offering,
            "allocations": allocations_by_offering, "global_allocations": global_allocations_by_term,
            "plans": plans_by_offering, "sessions": sessions_by_offering, "issues": issues_by_offering,
            "enrollment_counts": enrollment_counts, "staff": staff}


def _course_offering_payload(s, row):
    cache = s.info.get("offering_payload_cache")
    if cache is not None:
        course = cache["courses"].get(row.course_id)
        program = cache["programs"].get(row.program_id)
        hod = cache["hods"].get(row.id)
        sections = cache["sections"].get(row.id, [])
        allocations = [item for item in cache["allocations"].get(row.id, []) + cache["global_allocations"].get(row.term, []) if item.term == row.term]
        plans = cache["plans"].get(row.id, [])
        sessions = cache["sessions"].get(row.id, [])
    else:
        course, program = s.get(D.Course, row.course_id), s.get(D.Program, row.program_id)
        hod = s.query(D.HODInput).filter_by(offering_id=row.id).first()
        sections = s.query(D.Section).filter_by(offering_id=row.id).all()
        section_ids = [x.id for x in sections]
        allocation_scope = [D.FacultyAllocation.offering_id == row.id]
        if section_ids:
            allocation_scope.append(D.FacultyAllocation.section_id.in_(section_ids))
        allocations = s.query(D.FacultyAllocation).filter(D.FacultyAllocation.tenant_id == row.tenant_id, or_(*allocation_scope)).all()
        offering_allocations = s.query(D.FacultyAllocation).filter(D.FacultyAllocation.tenant_id == TENANT, D.FacultyAllocation.section_id.is_(None), D.FacultyAllocation.term == row.term).all()
        allocations = [item for item in allocations + offering_allocations if item.term == row.term]
        plans = s.query(D.TimetablePlanWorkflow).filter_by(tenant_id=row.tenant_id, offering_id=row.id).order_by(desc(D.TimetablePlanWorkflow.updated_at)).all()
        sessions = s.query(D.ClassSession).filter(D.ClassSession.tenant_id == row.tenant_id, D.ClassSession.section_id.in_(section_ids) if section_ids else text("1=0")).all()
    section_capacity = sum(x.capacity or 0 for x in sections)
    faculty_complete = bool(hod and len([a for a in allocations if str(a.status).upper() in {"ASSIGNED", "CONFIRMED", "APPROVED"}]) >= hod.required_faculty_count)
    sections_defined = bool(hod and len(sections) >= hod.required_sections and section_capacity >= hod.expected_capacity)
    ready = bool(hod and hod.status == "Submitted" and sections_defined and faculty_complete)
    plan = plans[0] if plans else None
    plan_state = plan.status if plan else "Draft"
    workflow = [
        {"key": "offering_created", "label": "Offering created", "state": "completed", "completed": True},
        {"key": "hod_input", "label": "HOD review submitted", "state": "completed" if hod and hod.status == "Submitted" else "pending", "completed": bool(hod and hod.status == "Submitted")},
        {"key": "faculty_allocation", "label": "Faculty allocation approved", "state": "completed" if faculty_complete else "pending", "completed": faculty_complete},
        {"key": "section", "label": "Section created", "state": "completed" if sections_defined else "pending", "completed": sections_defined},
        {"key": "timetable", "label": "Timetable submitted", "state": "completed" if plan else "pending", "completed": bool(plan)},
        {"key": "hod_review", "label": "Timetable HOD review", "state": "completed" if plan_state not in {"Draft", "HOD Review", "HOD Returned"} else ("active" if plan_state == "HOD Review" else "pending"), "completed": plan_state not in {"Draft", "HOD Review", "HOD Returned"}},
        {"key": "dean_review", "label": "Dean review", "state": "completed" if plan_state not in {"Draft", "HOD Review", "HOD Returned", "Dean Review", "Dean Returned"} else ("active" if plan_state == "Dean Review" else "pending"), "completed": plan_state not in {"Draft", "HOD Review", "HOD Returned", "Dean Review", "Dean Returned"}},
        {"key": "vp_review", "label": "VP review", "state": "completed" if plan_state in {"Approved", "Published", "Closed"} else ("active" if plan_state == "VP Review" else "pending"), "completed": plan_state in {"Approved", "Published", "Closed"}},
        {"key": "approved", "label": "Approved", "state": "completed" if plan_state in {"Approved", "Published", "Closed"} else "pending", "completed": plan_state in {"Approved", "Published", "Closed"}},
        {"key": "published", "label": "Published", "state": "completed" if plan_state in {"Published", "Closed"} else "pending", "completed": plan_state in {"Published", "Closed"}},
        {"key": "session_created", "label": "Session created", "state": "completed" if sessions else "pending", "completed": bool(sessions)},
        {"key": "session_completed", "label": "Session completed", "state": "completed" if any((x.status or "").lower() == "completed" for x in sessions) else "pending", "completed": any((x.status or "").lower() == "completed" for x in sessions)},
    ]
    def staff_name(staff_id):
        if not staff_id:
            return ""
        person = cache["staff"].get(staff_id) if cache is not None else s.get(D.StaffMember, staff_id)
        return person.name if person else ""

    def enrolled_count(section_id):
        if cache is not None:
            return cache["enrollment_counts"].get(section_id, 0)
        return s.query(D.Enrollment).filter_by(section_id=section_id, status="enrolled").count()

    return {"id": row.id, "course_id": row.course_id, "curriculum_version_id": row.curriculum_version_id or "", "course_code": course.code if course else "",
            "course_title": course.title if course else "", "program_id": row.program_id,
            "program": program.name if program else "", "program_code": program.code if program else "",
            "academic_year": row.academic_year, "term": row.term, "semester": row.semester,
            "course_start_date": row.course_start_date.isoformat() if row.course_start_date else "",
            "expected_completion_date": row.expected_completion_date.isoformat() if row.expected_completion_date else "",
            "lab_marks": row.lab_marks, "mid_marks": row.mid_marks, "semester_marks": row.semester_marks,
            "status": row.status, "created_by": row.created_by, "updated_by": row.updated_by,
            "created_at": row.created_at.isoformat() if row.created_at else "",
            "updated_at": row.updated_at.isoformat() if row.updated_at else "",
            "hod_input": {"id": hod.id, "required_faculty_count": hod.required_faculty_count, "required_sections": hod.required_sections, "expected_capacity": hod.expected_capacity, "delivery_type": hod.delivery_type, "remarks": hod.remarks, "status": hod.status} if hod else None,
            "faculty_allocations": [{"id": a.id, "faculty_id": a.faculty_person_id, "offering_id": a.offering_id, "section_id": a.section_id, "status": a.status, "faculty": staff_name(a.faculty_person_id)} for a in allocations],
            "sections": [{"id": x.id, "section": x.section_code, "faculty": staff_name(x.faculty_person_id) or "—", "room": x.room, "schedule": x.schedule, "capacity": x.capacity, "enrolled": enrolled_count(x.id), "status": "Ready" if x.faculty_person_id else "Pending"} for x in sections],
            "section_readiness": {"required_sections": hod.required_sections if hod else 0, "created_sections": len(sections), "required_capacity": hod.expected_capacity if hod else 0, "total_capacity": section_capacity, "faculty_assigned": faculty_complete},
            "readiness": {"ready": ready, "hod_submitted": bool(hod and hod.status == "Submitted"), "faculty_complete": faculty_complete, "sections_defined": sections_defined},
            "workflow": workflow, "next_expected_action": next((step["label"] for step in workflow if not step["completed"]), "Workflow complete")}


def _hod_department_ids(s, ctx):
    if ctx.get("office_n") not in {10, 17}:
        return None
    user = s.get(User, ctx.get("sub"))
    # The authenticated HOD/Academic Coordinator department boundary is
    # persisted on the user record. Keep the scope check aligned with the
    # same department identifier that is used elsewhere in academic routing.
    if user and user.scope_ref:
        department = s.get(D.Department, user.scope_ref)
        if department:
            return {department.id}
    return set()


def _offering_in_academic_scope(s, offering, ctx):
    if is_operational_superadmin(ctx):
        return True
    allowed = _hod_department_ids(s, ctx)
    if allowed is None:
        return True
    program = s.get(D.Program, offering.program_id) if offering else None
    course = s.get(D.Course, offering.course_id) if offering else None
    return bool((program and program.dept_id in allowed) or (course and course.dept_id in allowed))


class HODInputIn(BaseModel):
    required_faculty_count: int = Field(ge=0)
    required_sections: int = Field(ge=0)
    expected_capacity: int = Field(ge=0)
    delivery_type: str = "theory"
    remarks: str = ""


class FacultyAllocationIn(BaseModel):
    faculty_id: str
    section_id: str = ""


@router.get("/academics/course-offerings/{offering_id}/superadmin-faculty")
def superadmin_offering_faculty(offering_id: str, ctx=Depends(auth), s=Depends(db)):
    if not is_operational_superadmin(ctx): raise HTTPException(403, "Super Admin access required")
    offering = s.query(D.CourseOffering).filter_by(id=offering_id, tenant_id=ctx["tenant_id"]).first()
    course = s.get(D.Course, offering.course_id) if offering else None
    if not course: raise HTTPException(404, "Course offering not found")
    staff = s.query(D.StaffMember).filter(D.StaffMember.tenant_id == ctx["tenant_id"], D.StaffMember.dept_id == course.dept_id, D.StaffMember.office_n.in_([11, 12, 13, 14]), D.StaffMember.status == "active").order_by(D.StaffMember.name).all()
    return {"faculty": [{"id": member.id, "name": member.name, "employee_id": member.emp_id} for member in staff]}


@router.post("/academics/course-offerings/{offering_id}/superadmin-faculty")
def superadmin_assign_offering_faculty(offering_id: str, body: FacultyAllocationIn, ctx=Depends(auth), s=Depends(db)):
    if not is_operational_superadmin(ctx): raise HTTPException(403, "Super Admin access required")
    offering = s.query(D.CourseOffering).filter_by(id=offering_id, tenant_id=ctx["tenant_id"]).first()
    section = s.query(D.Section).filter_by(id=body.section_id, offering_id=offering_id, tenant_id=ctx["tenant_id"]).with_for_update().first()
    faculty = s.query(D.StaffMember).filter_by(id=body.faculty_id, tenant_id=ctx["tenant_id"], status="active").first()
    if not offering or not section: raise HTTPException(404, "Section for this offering not found")
    if not faculty or faculty.dept_id != section.dept_id or faculty.office_n not in {11, 12, 13, 14}:
        raise HTTPException(422, "Choose an active teaching faculty member from this department")
    course = s.get(D.Course, section.course_id)
    now = datetime.utcnow()
    for old in s.query(D.FacultyAllocation).filter_by(tenant_id=ctx["tenant_id"], section_id=section.id).filter(D.FacultyAllocation.status.in_(["ASSIGNED", "CONFIRMED", "APPROVED"])).all():
        old.status, old.updated_at = "REPLACED", now
    for old in s.query(D.TeachingAllocation).filter_by(tenant_id=ctx["tenant_id"], section_id=section.id, status="active").all():
        old.status, old.updated_at = "inactive", now
    section.faculty_person_id = faculty.id
    s.add(D.FacultyAllocation(id=uid(), tenant_id=ctx["tenant_id"], offering_id=offering.id, section_id=section.id, faculty_person_id=faculty.id, term=section.term, workload_units=1, status="APPROVED", created_by=ctx["sub"], approved_by=ctx["sub"], created_at=now, updated_at=now))
    s.add(D.TeachingAllocation(id=uid(), tenant_id=ctx["tenant_id"], faculty_id=faculty.id, course_id=section.course_id, section_id=section.id, academic_year=offering.academic_year, term=section.term, allocation_type="primary", lecture_hours=float(course.credits if course else 0), workload_units=float(course.credits if course else 1), assigned_by=ctx["sub"], effective_from=offering.course_start_date, effective_to=offering.expected_completion_date, status="active", created_at=now, updated_at=now))
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "academic.allocation.superadmin", f"section:{section.id}", "", "APPROVED", f"Assigned faculty {faculty.emp_id} to section {section.section_code}", commit=False)
    s.commit()
    return {"ok": True}


@router.get("/academics/course-offerings/{offering_id}/hod-input")
def get_hod_input(offering_id: str, ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "academics", "view")[0]); offering = s.query(D.CourseOffering).filter_by(id=offering_id, tenant_id=TENANT).first()
    if not offering or not _offering_in_academic_scope(s, offering, ctx): raise HTTPException(404, "Course offering not found")
    row = s.query(D.HODInput).filter_by(offering_id=offering_id).first()
    return {"hod_input": {"id": row.id, "required_faculty_count": row.required_faculty_count, "required_sections": row.required_sections, "expected_capacity": row.expected_capacity, "delivery_type": row.delivery_type, "remarks": row.remarks, "status": row.status} if row else None}


@router.put("/academics/course-offerings/{offering_id}/hod-input")
def save_hod_input(offering_id: str, body: HODInputIn, ctx=Depends(auth), s=Depends(db)):
    if ctx["office_n"] != 10 and not is_operational_superadmin(ctx): raise HTTPException(403, "Only the HOD office or institute Super Admin may maintain HOD input")
    dec, _ = gate(s, ctx, "academics", "edit"); require(dec); offering = s.query(D.CourseOffering).filter_by(id=offering_id).first()
    if not offering: raise HTTPException(404, "Course offering not found")
    if not _offering_in_academic_scope(s, offering, ctx): raise HTTPException(404, "Course offering not found")
    if offering.status not in {"Draft", "HOD Input Pending", "Ready"}:
        raise HTTPException(409, "HOD requirements cannot be changed after the offering enters timetable review")
    row = s.query(D.HODInput).filter_by(offering_id=offering_id).first() or D.HODInput(id=uid(), tenant_id=TENANT, offering_id=offering_id, created_by=ctx["sub"])
    if row.status == "Submitted":
        raise HTTPException(409, "Submitted HOD requirements are locked. Ask the Academic Coordinator to return the offering for revision if a change is required.")
    row.required_faculty_count, row.required_sections, row.expected_capacity, row.delivery_type, row.remarks = body.required_faculty_count, body.required_sections, body.expected_capacity, body.delivery_type, body.remarks.strip()
    row.updated_by, row.updated_at = ctx["sub"], datetime.utcnow(); s.add(row); s.commit(); return {"hod_input": {"id": row.id, "status": row.status}, "decision": dec.as_dict()}


@router.post("/academics/course-offerings/{offering_id}/hod-input/submit")
def submit_hod_input(offering_id: str, ctx=Depends(auth), s=Depends(db)):
    if ctx["office_n"] != 10 and not is_operational_superadmin(ctx): raise HTTPException(403, "HOD submission is restricted to the HOD office or institute Super Admin")
    dec, _ = gate(s, ctx, "academics", "edit"); require(dec); row = s.query(D.HODInput).filter_by(offering_id=offering_id).first()
    offering = s.query(D.CourseOffering).filter_by(id=offering_id, tenant_id=TENANT).first()
    if not offering or not _offering_in_academic_scope(s, offering, ctx): raise HTTPException(404, "Course offering not found")
    if not row: raise HTTPException(404, "Save HOD input before submitting")
    if row.status == "Submitted":
        raise HTTPException(409, "HOD requirements have already been submitted for this offering")
    if offering.status not in {"Draft", "HOD Input Pending", "Ready"}:
        raise HTTPException(409, "This offering is no longer awaiting HOD requirements")
    if row.required_sections < 1:
        raise HTTPException(422, "HOD requirements must request at least one section")
    previous = offering.status
    now = datetime.utcnow()
    row.status, row.updated_by, row.updated_at = "Submitted", ctx["sub"], now
    offering.status, offering.updated_by, offering.updated_at = "Ready", actor_name(s, ctx), now
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "course_offering.hod_requirements_submit", f"course_offering:{offering.id}", previous, offering.status, "HOD requirements submitted; offering ready for section planning")
    _notify_timetable_office(s, 17, "Course offering HOD input completed", f"Offering {offering.id} is ready for section planning.")
    return {"status": row.status, "offering_status": offering.status, "decision": dec.as_dict()}


@router.get("/academics/course-offerings/{offering_id}/faculty-allocations")
def list_faculty_allocations(offering_id: str, ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "academics", "view")[0]); return {"allocations": _course_offering_payload(s, s.query(D.CourseOffering).get(offering_id))["faculty_allocations"]}


@router.post("/academics/course-offerings/{offering_id}/faculty-allocations")
def create_faculty_allocation(offering_id: str, body: FacultyAllocationIn, ctx=Depends(auth), s=Depends(db)):
    raise HTTPException(410, "Direct faculty assignment is retired. Create and submit a governed faculty allocation proposal for the section.")
    dec, _ = gate(s, ctx, "academics", "assign_faculty"); require(dec); offering = s.query(D.CourseOffering).filter_by(id=offering_id).first(); faculty = s.get(D.StaffMember, body.faculty_id)
    if not offering or not faculty: raise HTTPException(404, "Offering or faculty not found")
    section = s.query(D.Section).filter_by(id=body.section_id, offering_id=offering_id, course_id=offering.course_id).first() if body.section_id else None
    if body.section_id and not section: raise HTTPException(400, "Section does not belong to this offering")
    if section and faculty.dept_id != section.dept_id:
        raise HTTPException(403, "Faculty member is outside the section department scope")
    if faculty.status and faculty.status.lower() != "active":
        raise HTTPException(409, "Faculty member is not active")
    existing = s.query(D.FacultyAllocation).filter(
        D.FacultyAllocation.section_id == body.section_id,
        D.FacultyAllocation.faculty_person_id == body.faculty_id,
        D.FacultyAllocation.status.in_(["PROPOSED", "APPROVED"]),
    ).first()
    if existing: raise HTTPException(409, "Faculty is already assigned to this section")
    row = D.FacultyAllocation(id=uid(), tenant_id=TENANT, offering_id=offering_id, section_id=body.section_id or None,
                              faculty_person_id=body.faculty_id, term=offering.term,
                              workload_units=1, status="PROPOSED", created_by=ctx["sub"])
    s.add(row); s.commit(); return {"id": row.id, "status": row.status, "decision": dec.as_dict()}


@router.put("/academics/course-offerings/{offering_id}/faculty-allocations/{allocation_id}")
def update_faculty_allocation(offering_id: str, allocation_id: str, body: FacultyAllocationIn, ctx=Depends(auth), s=Depends(db)):
    raise HTTPException(410, "Direct faculty assignment is retired. Submit a revised governed faculty allocation proposal instead.")
    dec, _ = gate(s, ctx, "academics", "assign_faculty"); require(dec)
    offering = s.query(D.CourseOffering).filter_by(id=offering_id, tenant_id=TENANT).first()
    faculty = s.get(D.StaffMember, body.faculty_id)
    row = s.query(D.FacultyAllocation).filter_by(id=allocation_id, tenant_id=TENANT).first()
    if not offering or not faculty or not row or row.term != offering.term:
        raise HTTPException(404, "Offering, allocation, or faculty not found")
    if body.section_id and not s.query(D.Section).filter_by(id=body.section_id, offering_id=offering_id, course_id=offering.course_id).first():
        raise HTTPException(400, "Section does not belong to this offering")
    duplicate = s.query(D.FacultyAllocation).filter(
        D.FacultyAllocation.tenant_id == TENANT,
        D.FacultyAllocation.id != allocation_id,
        D.FacultyAllocation.section_id == (body.section_id or None),
        D.FacultyAllocation.faculty_person_id == body.faculty_id,
        D.FacultyAllocation.status.in_(["PROPOSED", "APPROVED"]),
    ).first()
    if duplicate:
        raise HTTPException(409, "Faculty is already assigned to this section")
    row.faculty_person_id, row.section_id, row.updated_by, row.updated_at = body.faculty_id, body.section_id or None, ctx["sub"], datetime.utcnow()
    s.commit()
    return {"id": row.id, "status": row.status, "decision": dec.as_dict()}


@router.get("/academics/course-offerings/{offering_id}/readiness")
def course_offering_readiness(offering_id: str, ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "academics", "view")[0]); offering = s.query(D.CourseOffering).filter_by(id=offering_id).first()
    if not offering: raise HTTPException(404, "Course offering not found")
    return {"readiness": _course_offering_payload(s, offering)["readiness"]}


class CurriculumExecutionIssueIn(BaseModel):
    offering_id: str = ""
    course_id: str = ""
    curriculum_version_id: str = ""
    issue_type: str
    description: str = ""
    responsible_role: str = "Curriculum Officer"
    status: str = "Open"

class CurriculumExecutionUpdateIn(BaseModel):
    course_start_date: str | None = None
    expected_completion_date: str | None = None
    execution_duration_months: int | None = Field(default=None, ge=1, le=60)
    execution_status: str = ""
    execution_remarks: str = ""
    lab_marks: int | None = Field(default=None, ge=0)
    mid_marks: int | None = Field(default=None, ge=0)
    semester_marks: int | None = Field(default=None, ge=0)
    mid1_completion_percentage: int | None = Field(default=None, ge=0, le=100)
    mid2_remaining_syllabus_percentage: int | None = Field(default=None, ge=0, le=100)


def _execution_payload(s, offering):
    cache = s.info.get("offering_payload_cache")
    base = _course_offering_payload(s, offering)
    plans = cache["plans"].get(offering.id, []) if cache is not None else s.query(D.TimetablePlanWorkflow).filter_by(offering_id=offering.id).all()
    timetable = "Ready" if any(p.status in {"Approved", "Published", "Closed"} for p in plans) else ("In Review" if plans else "Not Ready")
    issues = cache["issues"].get(offering.id, []) if cache is not None else s.query(D.CurriculumExecutionIssue).filter_by(offering_id=offering.id).order_by(desc(D.CurriculumExecutionIssue.updated_at)).all()
    issue_payload = [{"id": i.id, "issue_type": i.issue_type, "description": i.description, "status": i.status,
                      "responsible_role": i.responsible_role, "created_by": i.created_by,
                      "created_at": i.created_at.isoformat() if i.created_at else "",
                      "updated_at": i.updated_at.isoformat() if i.updated_at else ""} for i in issues]
    readiness = base["readiness"]
    sessions = cache["sessions"].get(offering.id, []) if cache is not None else s.query(D.ClassSession).filter(
        D.ClassSession.section_id.in_([x.id for x in s.query(D.Section.id).filter(D.Section.offering_id == offering.id).all()])
    ).all()
    completed_sessions = sum(x.status in {"Completed", "Complete"} for x in sessions)
    progress = round(completed_sessions * 100 / len(sessions)) if sessions else 0
    open_issue = any(i.status != "Resolved" for i in issues)
    pipeline_gap = (not base["hod_input"] or base["hod_input"].get("status") != "Submitted" or not base["sections"] or not readiness["faculty_complete"] or timetable == "Not Ready")
    if offering.actual_completion_date:
        derived = "Completed"
    elif open_issue:
        derived = "Gap / Issue"
    elif pipeline_gap:
        derived = "Gap / Issue"
    elif offering.expected_completion_date and offering.expected_completion_date < date.today():
        derived = "Delayed"
    elif offering.execution_status in {"In Progress", "On Track"}:
        derived = offering.execution_status
    else:
        derived = "Not Started"
    allocations = base.get("faculty_allocations", [])
    faculty_names = ", ".join(dict.fromkeys(a["faculty"] for a in allocations if a.get("faculty")))
    course = cache["courses"].get(offering.course_id) if cache is not None else s.get(D.Course, offering.course_id)
    program = cache["programs"].get(offering.program_id) if cache is not None else s.get(D.Program, offering.program_id)
    department = cache["departments"].get(program.dept_id) if cache is not None and program else (s.get(D.Department, program.dept_id) if program else None)
    return {**base, "curriculum_status": getattr(course, "status", "Unknown"),
            "department_id": program.dept_id if program else "",
            "department": department.name if department else "",
            "student_year": (int(offering.semester) + 1) // 2 if offering.semester else None,
            "faculty": faculty_names or "—",
            "curriculum_version_id": offering.curriculum_version_id or "", "faculty_readiness": "Ready" if readiness["faculty_complete"] else "Not Ready",
            "timetable_readiness": timetable, "execution_issues": issue_payload,
            "execution_status": derived, "course_start_date": offering.course_start_date.isoformat() if offering.course_start_date else "",
            "expected_completion_date": offering.expected_completion_date.isoformat() if offering.expected_completion_date else "",
            "execution_duration_months": offering.execution_duration_months,
            "lab_marks": offering.lab_marks,
            "mid_marks": offering.mid_marks,
            "semester_marks": offering.semester_marks,
            "mid1_completion_percentage": offering.mid1_completion_percentage,
            "mid2_remaining_syllabus_percentage": offering.mid2_remaining_syllabus_percentage,
            "actual_completion_date": offering.actual_completion_date.isoformat() if offering.actual_completion_date else "", "progress": progress,
            "execution_remarks": offering.execution_remarks or "", "class_sessions": [{"id": x.id, "status": x.status, "date": x.session_date.isoformat() if x.session_date else ""} for x in sessions]}


@router.get("/academics/curriculum-execution")
def curriculum_execution(academic_year: str = "", student_year: int | None = None, program_id: str = "", department_id: str = "", term: str = "", faculty_id: str = "", execution_status: str = "", ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "academics", "view")[0])
    rows = s.query(D.CourseOffering).filter_by(tenant_id=TENANT).order_by(desc(D.CourseOffering.updated_at)).all()
    # This is request-scoped.  It makes the serializer and scope checks reuse
    # a bounded set of batched records instead of issuing a query per card.
    s.info["offering_payload_cache"] = _prefetch_offering_payloads(s, rows)
    items = [_execution_payload(s, row) for row in rows if _offering_in_academic_scope(s, row, ctx)]
    # An effective curriculum is the source of execution.  Surface courses
    # omitted from term setup as actionable upstream gaps, instead of hiding
    # them until an offering happens to exist.
    offered = {(row.curriculum_version_id, row.course_id) for row in rows}
    versions = s.query(D.CurriculumVersion).filter_by(tenant_id=ctx["tenant_id"], status="effective").all()
    curriculum_courses = {version.id: [snapshot.get("id") for snapshot in json.loads(version.snapshot_json or "[]") if snapshot.get("id")] for version in versions}
    curriculum_course_ids = {course_id for course_ids in curriculum_courses.values() for course_id in course_ids}
    curriculum_course_map = {course.id: course for course in s.query(D.Course).filter(D.Course.id.in_(curriculum_course_ids) if curriculum_course_ids else false()).all()}
    curriculum_program_ids = {version.program_id for version in versions}
    curriculum_program_map = {program.id: program for program in s.query(D.Program).filter(D.Program.id.in_(curriculum_program_ids) if curriculum_program_ids else false()).all()}
    gap_issues_by_course = {}
    for issue in s.query(D.CurriculumExecutionIssue).filter(D.CurriculumExecutionIssue.tenant_id == TENANT, D.CurriculumExecutionIssue.offering_id.is_(None), D.CurriculumExecutionIssue.curriculum_version_id.in_([version.id for version in versions] if versions else [""])).all():
        gap_issues_by_course.setdefault((issue.curriculum_version_id, issue.course_id), []).append(issue)
    actor_department = actor_department_id(s, ctx)
    for version in versions:
        program = curriculum_program_map.get(version.program_id)
        if not program or (actor_department and program.dept_id != actor_department):
            continue
        for course_id in curriculum_courses.get(version.id, []):
            course = curriculum_course_map.get(course_id)
            if not course or (version.id, course.id) in offered:
                continue
            gap_issues = gap_issues_by_course.get((version.id, course.id), [])
            items.append({"id": f"curriculum-gap:{version.id}:{course.id}", "course_id": course.id, "course_code": course.code, "course_title": course.title, "program_id": program.id, "program": program.name, "program_code": program.code, "department_id": program.dept_id, "academic_year": "", "term": version.effective_term, "semester": course.semester, "student_year": (course.semester + 1) // 2, "curriculum_version_id": version.id, "hod_input": None, "faculty": "No faculty assigned", "faculty_allocations": [], "faculty_readiness": "Not Ready", "timetable_readiness": "Not Ready", "execution_status": "Gap / Issue", "execution_remarks": "No course offering exists for this effective curriculum course.", "execution_issues": [{"id": i.id, "issue_type": i.issue_type, "description": i.description, "status": i.status, "responsible_role": i.responsible_role} for i in gap_issues], "progress": 0, "class_sessions": []})
    if ctx["office_n"] in {11, 12, 13, 14}:
        staff = s.query(D.StaffMember).filter_by(user_id=ctx["sub"], tenant_id=TENANT).first()
        section_ids = {x.section_id for x in active_allocations_for_faculty(s, staff.id)} if staff else set()
        sections_by_offering = s.info["offering_payload_cache"]["sections"]
        items = [x for x in items if any(section.id in section_ids for section in sections_by_offering.get(x["id"], []))]
    elif ctx["office_n"] == 36:
        student = s.query(D.Student).filter(or_(D.Student.user_id == ctx["sub"], D.Student.id == ctx.get("scope_ref"))).first()
        enrolled_offering_ids = set()
        if student:
            enrolled_sections = s.query(D.Section).join(D.Enrollment, D.Enrollment.section_id == D.Section.id).filter(
                D.Enrollment.student_id == student.id,
                D.Enrollment.status == "enrolled",
            ).all()
            enrolled_offering_ids = {section.offering_id for section in enrolled_sections if section.offering_id}
        items = [x for x in items if x["id"] in enrolled_offering_ids and x.get("student_year") == ((int(student.semester) + 1) // 2 if student and student.semester else None)]
    items = [x for x in items if (not academic_year or x.get("academic_year") == academic_year) and (not student_year or x.get("student_year") == student_year) and (not program_id or x.get("program_id") == program_id) and (not department_id or x.get("department_id") == department_id) and (not term or x.get("term") == term) and (not faculty_id or any(str(a.get("faculty_id")) == str(faculty_id) for a in x.get("faculty_allocations", []))) and (not execution_status or x.get("execution_status") == execution_status)]
    return {"items": items, "can_manage": can(s, ctx, "academics", "edit"), "summary": {k: sum(1 for x in items if x["execution_status"] == v) for k,v in {"total":"__all__","not_started":"Not Started","in_progress":"In Progress","on_track":"On Track","delayed":"Delayed","completed":"Completed","gap":"Gap / Issue"}.items()}}

@router.put("/academics/curriculum-execution/{offering_id}")
def update_curriculum_execution(offering_id: str, body: CurriculumExecutionUpdateIn, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "academics", "edit"); require(dec)
    row = s.query(D.CourseOffering).filter_by(id=offering_id, tenant_id=TENANT).first()
    if not row or not _offering_in_academic_scope(s, row, ctx): raise HTTPException(404, "Course offering not found")
    try:
        start = date.fromisoformat(body.course_start_date) if body.course_start_date else row.course_start_date
        expected = date.fromisoformat(body.expected_completion_date) if body.expected_completion_date else row.expected_completion_date
    except ValueError:
        raise HTTPException(400, "Use valid ISO dates (YYYY-MM-DD)")
    if start and expected and expected < start: raise HTTPException(400, "Expected completion cannot be before the course start date")
    if body.course_start_date is not None and body.expected_completion_date is None:
        expected = row.expected_completion_date
    if body.expected_completion_date is not None and body.course_start_date is None:
        start = row.course_start_date
    if start and body.execution_duration_months:
        month = start.month - 1 + body.execution_duration_months
        year, month = start.year + month // 12, month % 12 + 1
        import calendar
        calculated = date(year, month, min(start.day, calendar.monthrange(year, month)[1]))
        if expected and expected != calculated: raise HTTPException(400, "Expected date conflicts with the configured duration")
        expected = calculated
    if body.course_start_date is not None or body.expected_completion_date is not None or body.execution_duration_months is not None:
        row.course_start_date, row.execution_duration_months, row.expected_completion_date = start, body.execution_duration_months, expected
    row.lab_marks, row.mid_marks, row.semester_marks = body.lab_marks, body.mid_marks, body.semester_marks
    row.mid1_completion_percentage = body.mid1_completion_percentage
    row.mid2_remaining_syllabus_percentage = body.mid2_remaining_syllabus_percentage
    if body.execution_remarks is not None: row.execution_remarks = body.execution_remarks.strip()
    if body.execution_status in {"Not Started", "In Progress", "On Track"}: row.execution_status = body.execution_status
    if body.execution_status == "Completed": row.actual_completion_date, row.execution_completed_by, row.execution_completed_at, row.execution_status = date.today(), ctx["sub"], datetime.utcnow(), "Completed"
    row.updated_by, row.updated_at = ctx["sub"], datetime.utcnow(); s.commit()
    return {"item": _execution_payload(s, row), "decision": dec.as_dict()}


@router.post("/academics/curriculum-execution/issues")
def create_curriculum_execution_issue(body: CurriculumExecutionIssueIn, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "academics", "edit"); require(dec)
    if body.status not in {"Open", "Under Review", "Resolved"}: raise HTTPException(400, "Invalid issue status")
    offering = s.query(D.CourseOffering).filter_by(id=body.offering_id, tenant_id=TENANT).first() if body.offering_id else None
    course = s.get(D.Course, body.course_id) if body.course_id else None
    version = s.get(D.CurriculumVersion, body.curriculum_version_id) if body.curriculum_version_id else None
    if not offering and (not course or not version or version.status != "effective" or course.id not in {x.get("id") for x in json.loads(version.snapshot_json or "[]")}): raise HTTPException(404, "Offering or effective curriculum course not found")
    now, who = datetime.utcnow(), actor_name(s, ctx)
    row = D.CurriculumExecutionIssue(id=uid(), tenant_id=TENANT, offering_id=offering.id if offering else None, course_id=course.id if course else None, curriculum_version_id=version.id if version else None,
        issue_type=body.issue_type.strip(), description=body.description.strip(), status=body.status,
        responsible_role=body.responsible_role.strip() or "Curriculum Officer", created_by=who, updated_by=who,
        created_at=now, updated_at=now)
    s.add(row); s.commit()
    write_audit(s, ctx["sub"], who, ctx["office_n"], "curriculum_execution.issue", f"issue:{row.id}", "", row.status, row.issue_type)
    if row.status != "Resolved":
        _notify_timetable_office(s, 10, "Curriculum execution gap requires HOD action", f"Issue {row.id}; offering {offering.id if offering else 'missing'}; curriculum {(offering.curriculum_version_id if offering else version.id)}; {row.issue_type}.")
    return {"issue": {"id": row.id, "status": row.status, "issue_type": row.issue_type}, "decision": dec.as_dict()}


@router.put("/academics/curriculum-execution/issues/{issue_id}")
def update_curriculum_execution_issue(issue_id: str, body: CurriculumExecutionIssueIn, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "academics", "edit"); require(dec)
    if body.status not in {"Open", "Under Review", "Resolved"}: raise HTTPException(400, "Invalid issue status")
    row = s.query(D.CurriculumExecutionIssue).filter_by(id=issue_id, tenant_id=TENANT).first()
    if not row: raise HTTPException(404, "Issue not found")
    previous = row.status; row.issue_type, row.description, row.status, row.responsible_role = body.issue_type.strip(), body.description.strip(), body.status, body.responsible_role.strip() or row.responsible_role
    row.updated_by, row.updated_at = actor_name(s, ctx), datetime.utcnow(); s.commit()
    write_audit(s, ctx["sub"], row.updated_by, ctx["office_n"], "curriculum_execution.issue", f"issue:{row.id}", previous, row.status, row.issue_type)
    offering = s.get(D.CourseOffering, row.offering_id)
    if ctx["office_n"] == 10 and row.status in {"Under Review", "Resolved"}:
        _notify_timetable_office(s, 17, "HOD updated curriculum execution gap", f"Issue {row.id}; offering {row.offering_id}; status {row.status}.")
    if row.status == "Under Review" and row.responsible_role.lower().startswith("dean"):
        _notify_timetable_office(s, 6, "Curriculum execution gap escalated", f"Issue {row.id}; offering {row.offering_id}; curriculum {offering.curriculum_version_id if offering else ''}.")
    return {"status": row.status, "decision": dec.as_dict()}


def _visible_course_offerings(s, ctx):
    """Return offerings visible to an actor without per-row scope queries."""
    # Operational queues are chronological: a newly created offering must be
    # the first record every actor sees after saving or refreshing.
    query = s.query(D.CourseOffering).filter_by(tenant_id=TENANT)
    allowed_departments = _hod_department_ids(s, ctx)
    if allowed_departments is not None:
        # Apply HOD/Coordinator scope in SQL.  The former Python loop called
        # s.get() for the course and programme of every offering.
        query = (query.outerjoin(D.Program, D.CourseOffering.program_id == D.Program.id)
                 .outerjoin(D.Course, D.CourseOffering.course_id == D.Course.id)
                 .filter(or_(D.Program.dept_id.in_(allowed_departments),
                             D.Course.dept_id.in_(allowed_departments))))
    rows = query.order_by(desc(D.CourseOffering.created_at), desc(D.CourseOffering.id)).all()
    if ctx["office_n"] in {11, 12, 13, 14}:
        staff = s.query(D.StaffMember).filter_by(user_id=ctx["sub"], tenant_id=TENANT).first()
        section_ids = {x.section_id for x in active_allocations_for_faculty(s, staff.id)} if staff else set()
        visible_offering_ids = {
            offering_id for offering_id, in s.query(D.Section.offering_id).filter(
                D.Section.offering_id.in_([row.id for row in rows]),
                D.Section.id.in_(section_ids),
            ).distinct().all()
        } if section_ids and rows else set()
        rows = [row for row in rows if row.id in visible_offering_ids]
    elif ctx["office_n"] == 36:
        rows = []
    return rows


def _course_offering_readiness_summary(s, rows):
    """Minimal read model used by the Coordinator landing dashboard."""
    offering_ids = [row.id for row in rows]
    if not offering_ids:
        return []
    hods = {row.offering_id: row for row in s.query(D.HODInput).filter(D.HODInput.offering_id.in_(offering_ids)).all()}
    section_rows = s.query(D.Section).filter(D.Section.offering_id.in_(offering_ids)).all()
    sections_by_offering = {}
    section_to_offering = {}
    for section in section_rows:
        sections_by_offering.setdefault(section.offering_id, []).append(section)
        section_to_offering[section.id] = section.offering_id
    approved_by_offering, approved_global_by_term = {}, {}
    terms = {row.term for row in rows}
    predicates = [D.FacultyAllocation.offering_id.in_(offering_ids),
                  D.FacultyAllocation.term.in_(terms)]
    if section_to_offering:
        predicates.append(D.FacultyAllocation.section_id.in_(section_to_offering))
    allocations = s.query(D.FacultyAllocation).filter(
        D.FacultyAllocation.tenant_id == TENANT,
        D.FacultyAllocation.status.in_(["ASSIGNED", "CONFIRMED", "APPROVED"]),
        or_(*predicates),
    ).all()
    for allocation in allocations:
        offering_id = allocation.offering_id or section_to_offering.get(allocation.section_id)
        if offering_id in offering_ids:
            approved_by_offering[offering_id] = approved_by_offering.get(offering_id, 0) + 1
        if allocation.section_id is None and allocation.term in terms:
            approved_global_by_term[allocation.term] = approved_global_by_term.get(allocation.term, 0) + 1
    result = []
    for offering in rows:
        hod = hods.get(offering.id)
        sections = sections_by_offering.get(offering.id, [])
        capacity = sum(section.capacity or 0 for section in sections)
        faculty_complete = bool(hod and approved_by_offering.get(offering.id, 0) + approved_global_by_term.get(offering.term, 0) >= hod.required_faculty_count)
        sections_defined = bool(hod and len(sections) >= hod.required_sections and capacity >= hod.expected_capacity)
        result.append({
            "id": offering.id,
            "readiness": {
                "ready": bool(hod and hod.status == "Submitted" and sections_defined and faculty_complete),
                "hod_submitted": bool(hod and hod.status == "Submitted"),
                "faculty_complete": faculty_complete,
                "sections_defined": sections_defined,
            },
            "section_readiness": {
                "required_sections": hod.required_sections if hod else 0,
                "created_sections": len(sections),
                "required_capacity": hod.expected_capacity if hod else 0,
                "total_capacity": capacity,
                "faculty_assigned": faculty_complete,
            },
        })
    return result


@router.get("/academics/course-offerings")
def list_course_offerings(ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "academics", "view")[0])
    rows = _visible_course_offerings(s, ctx)
    # One bounded set of queries replaces the previous per-offering and
    # per-section lookups. This route is used by several landing dashboards,
    # so it must remain predictable as live data grows.
    s.info["offering_payload_cache"] = _prefetch_offering_payloads(s, rows)
    try:
        offerings = [_course_offering_payload(s, row) for row in rows]
    finally:
        s.info.pop("offering_payload_cache", None)
    return {"offerings": offerings,
            "can_create": can(s, ctx, "academics", "create_course"), "can_edit": can(s, ctx, "academics", "edit"),
            "can_approve": False, "can_publish": False}


@router.get("/academics/course-offerings-summary")
def course_offerings_summary(ctx=Depends(auth), s=Depends(db)):
    """Fast dashboard aggregate; use the full list only for the detail screen."""
    require(gate(s, ctx, "academics", "view")[0])
    return {"offerings": _course_offering_readiness_summary(s, _visible_course_offerings(s, ctx))}


@router.get("/academics/course-offerings/{offering_id}")
def get_course_offering(offering_id: str, ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "academics", "view")[0])
    row = s.query(D.CourseOffering).filter_by(id=offering_id, tenant_id=TENANT).first()
    if not row: raise HTTPException(404, "Course offering not found")
    if not _offering_in_academic_scope(s, row, ctx): raise HTTPException(404, "Course offering not found")
    return {"offering": _course_offering_payload(s, row)}


@router.post("/academics/course-offerings")
def create_course_offering(body: CourseOfferingIn, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "academics", "create_course")
    require(dec)
    course, program = s.get(D.Course, body.course_id), s.get(D.Program, body.program_id)
    if not course or not program or course.tenant_id != ctx['tenant_id'] or program.tenant_id != ctx['tenant_id']:
        raise HTTPException(404, 'Course or programme not found in this institute')
    course = require_academic_object(s, ctx, course, 'create', 'Course')
    program = require_academic_object(s, ctx, program, 'create', 'Programme')
    curriculum = s.get(D.CurriculumVersion, body.curriculum_version_id)
    if not curriculum or curriculum.tenant_id != ctx["tenant_id"] or curriculum.status != "effective": raise HTTPException(409, "An effective curriculum version is required")
    if curriculum.effective_term.strip() != body.term.strip(): raise HTTPException(400, "Curriculum version is not effective for the selected term")
    if curriculum.program_id != program.id: raise HTTPException(400, "Curriculum version does not belong to the selected programme")
    if course.id not in {item.get("id") for item in json.loads(curriculum.snapshot_json or "[]")}: raise HTTPException(400, "Course is not included in the effective curriculum version")
    if not course or not program or course.program_id not in (None, program.id): raise HTTPException(400, "Choose a valid course and program")
    if course.dept_id and program.dept_id and course.dept_id != program.dept_id:
        raise HTTPException(400, "Choose a course and program from the same department")
    if body.semester != course.semester or body.semester not in range(1, 9): raise HTTPException(400, "Semester must match the catalog course")
    academic_year = body.academic_year.strip()
    if not academic_year or not body.term.strip(): raise HTTPException(400, "Academic year and term are required")
    year_parts = academic_year.split("-")
    if len(year_parts) != 2 or not all(part.isdigit() for part in year_parts) or len(year_parts[0]) != 4 or len(year_parts[1]) != 2 or int(year_parts[1]) != (int(year_parts[0]) + 1) % 100:
        raise HTTPException(400, "Academic year must use YYYY-YY consecutive-year format")
    actor_dept = actor_department_id(s, ctx)
    if actor_dept and (program.dept_id or course.dept_id) and (program.dept_id or course.dept_id) != actor_dept:
        raise HTTPException(403, "Course offering is outside your department scope")
    if s.query(D.CourseOffering).filter_by(tenant_id=TENANT, course_id=course.id, program_id=program.id, academic_year=body.academic_year.strip(), term=body.term.strip()).first(): raise HTTPException(409, "This course is already offered for the selected term")
    try:
        start = date.fromisoformat(body.course_start_date) if body.course_start_date else None
        expected = date.fromisoformat(body.expected_completion_date) if body.expected_completion_date else None
    except ValueError:
        raise HTTPException(400, "Use valid ISO dates (YYYY-MM-DD)")
    if start and expected and expected < start:
        raise HTTPException(400, "Expected completion cannot be before the course start date")
    now, who = datetime.utcnow(), actor_name(s, ctx)
    row = D.CourseOffering(id=uid(), tenant_id=TENANT, course_id=course.id, program_id=program.id, curriculum_version_id=curriculum.id, academic_year=body.academic_year.strip(), term=body.term.strip(), semester=body.semester, course_start_date=start, expected_completion_date=expected, status="HOD Input Pending", created_by=who, updated_by=who, created_at=now, updated_at=now)
    s.add(row); s.commit(); write_audit(s, ctx["sub"], who, ctx["office_n"], "course_offering.create", f"course_offering:{row.id}", "", row.status, course.code)
    department = s.get(D.Department, program.dept_id or course.dept_id)
    hod = (s.query(User).filter_by(tenant_id=ctx["tenant_id"], person_id=department.hod_person_id,
                                  office_n=10, status="active").first()
           if department and department.hod_person_id else None)
    if hod:
        notify(s, hod.id, "Course offering requires HOD input",
               f"{course.code} — {course.title} ({program.code}, {row.academic_year}, {row.term}) awaits your review. Open Course Offerings to submit department requirements.", "action")
    return {"offering": _course_offering_payload(s, row), "decision": dec.as_dict()}


@router.put("/academics/course-offerings/{offering_id}")
def update_course_offering(offering_id: str, body: CourseOfferingIn, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "academics", "edit")
    require(dec)
    row = s.query(D.CourseOffering).filter_by(id=offering_id, tenant_id=TENANT).first()
    if not row: raise HTTPException(404, "Course offering not found")
    if row.status not in {"Draft", "HOD Input Pending", "Ready"}: raise HTTPException(409, "Only editable offerings can be updated")
    course, program = s.get(D.Course, body.course_id), s.get(D.Program, body.program_id)
    if not course or not program or body.semester != course.semester: raise HTTPException(400, "Choose a valid course, program, and catalog semester")
    previous = row.status
    if body.curriculum_version_id and body.curriculum_version_id != row.curriculum_version_id:
        curriculum = s.get(D.CurriculumVersion, body.curriculum_version_id)
        if not curriculum or curriculum.tenant_id != ctx["tenant_id"] or curriculum.status != "effective":
            raise HTTPException(409, "An effective curriculum version is required")
        if curriculum.program_id != program.id or curriculum.effective_term.strip() != body.term.strip():
            raise HTTPException(400, "Curriculum version is not compatible with this offering")
        if course.id not in {item.get("id") for item in json.loads(curriculum.snapshot_json or "[]")}:
            raise HTTPException(400, "Course is not included in the effective curriculum version")
        row.curriculum_version_id = curriculum.id
    row.course_id, row.program_id, row.academic_year, row.term, row.semester = course.id, program.id, body.academic_year.strip(), body.term.strip(), body.semester
    row.updated_by, row.updated_at = actor_name(s, ctx), datetime.utcnow(); s.commit()
    write_audit(s, ctx["sub"], row.updated_by, ctx["office_n"], "course_offering.update", f"course_offering:{row.id}", previous, row.status, course.code)
    return {"offering": _course_offering_payload(s, row), "decision": dec.as_dict()}


@router.post("/academics/course-offerings/{offering_id}/status")
def change_course_offering_status(offering_id: str, body: CourseOfferingStatusIn, ctx=Depends(auth), s=Depends(db)):
    allowed = {"Draft", "HOD Input Pending", "Ready", "Approved", "Published", "Closed"}
    if body.status not in allowed: raise HTTPException(400, "Invalid offering status")
    if body.status in {"Approved", "Published", "Closed"}: raise HTTPException(403, "This status requires an approval/publishing capability not granted to Office 17")
    dec, _ = gate(s, ctx, "academics", "edit"); require(dec)
    row = s.query(D.CourseOffering).filter_by(id=offering_id, tenant_id=TENANT).first()
    if not row: raise HTTPException(404, "Course offering not found")
    if row.status == "Closed": raise HTTPException(409, "Closed offerings cannot change status")
    previous = row.status; row.status, row.updated_by, row.updated_at = body.status, actor_name(s, ctx), datetime.utcnow(); s.commit()
    write_audit(s, ctx["sub"], row.updated_by, ctx["office_n"], "course_offering.status", f"course_offering:{row.id}", previous, row.status, "Offering status changed")
    return {"offering": _course_offering_payload(s, row), "decision": dec.as_dict()}


def _legacy_list_sections(ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "academics", "view")[0])
    course_map = {c.id: (c.code, c.title, c.semester) for c in s.query(D.Course).all()}
    program_map = {p.id: p for p in s.query(D.Program).all()}
    offering_map = {o.id: o for o in s.query(D.CourseOffering).all()}
    department_map = {d.id: d for d in s.query(D.Department).all()}
    fac_map = {f.id: f.name for f in s.query(D.StaffMember).all()}
    rows = s.query(D.Section).limit(200).all()
    rows = [r for r in rows if not r.offering_id or _offering_in_academic_scope(s, s.get(D.CourseOffering, r.offering_id), ctx)]
    course_map = {c.id: (c.code, c.title, c.semester) for c in scoped_academic_query(s, D.Course, ctx).all()}
    fac_map = {f.id: f.name for f in s.query(D.StaffMember).filter(D.StaffMember.tenant_id == ctx["tenant_id"]).all()}
    section_query = scoped_academic_query(s, D.Section, ctx)
    if ctx["office_n"] in {11, 12, 13, 14}:
        staff = s.query(D.StaffMember).filter_by(user_id=ctx["sub"], tenant_id=TENANT).first()
        section_ids = {x.section_id for x in active_allocations_for_faculty(s, staff.id)} if staff else set()
        section_query = section_query.filter(D.Section.id.in_(section_ids)) if section_ids else section_query.filter(text("1=0"))
    elif ctx["office_n"] == 36:
        student = s.query(D.Student).filter(or_(D.Student.user_id == ctx["sub"], D.Student.id == ctx.get("scope_ref"))).first()
        section_ids = [x.section_id for x in s.query(D.Enrollment).filter_by(student_id=student.id, status="enrolled").all()] if student else []
        # Enrollment is the student's authoritative academic scope. Do not
        # apply coordinator/HOD department scoping before this relationship.
        section_query = s.query(D.Section).filter(D.Section.tenant_id == ctx["tenant_id"], D.Section.id.in_(section_ids)) if section_ids else s.query(D.Section).filter(text("1=0"))
        # The course labels are part of the enrolled-section projection, so
        # resolve them from those sections instead of the staff-facing scope.
        course_map = {c.id: (c.code, c.title, c.semester) for c in s.query(D.Course).filter(D.Course.tenant_id == ctx["tenant_id"]).all()}
    rows = section_query.limit(200).all()
    out = []
    for r in rows:
        cc, ct, semester = course_map.get(r.course_id, ("", "", None))
        offering = offering_map.get(r.offering_id)
        program = program_map.get(offering.program_id) if offering else None
        department = department_map.get(program.dept_id) if program else department_map.get(r.dept_id)
        enrolled = s.query(D.Enrollment).filter(D.Enrollment.section_id == r.id,
                                                D.Enrollment.status == "enrolled").count()
        out.append({"id": r.id, "offering_id": r.offering_id, "course_code": cc, "course_title": ct, "semester": semester,
                    "program_id": program.id if program else "", "program_code": program.code if program else "",
                    "program": program.name if program else "", "department_id": department.id if department else "",
                    "department": department.name if department else "",
                    "section": r.section_code, "term": r.term,
                    "faculty": fac_map.get(r.faculty_person_id, "—"),
                    "room": r.room, "schedule": r.schedule,
                    "enrolled": enrolled, "capacity": r.capacity})
    return {"sections": out,
            "can_create": can(s, ctx, "academics", "create_section"),
            "can_assign": can(s, ctx, "academics", "assign_faculty")}


@router.get("/academics/sections")
def list_sections_page(
    limit: int = Query(default=200, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    include_timetable: bool = Query(default=False),
    ctx=Depends(auth),
    s=Depends(db),
):
    """Return a scoped section page without loading whole tables or N+1 counts."""
    require(gate(s, ctx, "academics", "view")[0])
    tenant_id = ctx["tenant_id"]
    section_query = scoped_academic_query(s, D.Section, ctx)

    if ctx["office_n"] in {11, 12, 13, 14}:
        staff = (s.query(D.StaffMember)
                 .filter(D.StaffMember.tenant_id == tenant_id, D.StaffMember.user_id == ctx["sub"])
                 .first())
        section_ids = {item.section_id for item in active_allocations_for_faculty(s, staff.id)} if staff else set()
        section_query = section_query.filter(D.Section.id.in_(section_ids)) if section_ids else section_query.filter(false())
    elif ctx["office_n"] == 36:
        student = (s.query(D.Student)
                   .filter(D.Student.tenant_id == tenant_id,
                           or_(D.Student.user_id == ctx["sub"], D.Student.id == ctx.get("scope_ref")))
                   .first())
        enrolled_section_ids = (s.query(D.Enrollment.section_id)
                                .filter(D.Enrollment.tenant_id == tenant_id,
                                        D.Enrollment.student_id == student.id,
                                        D.Enrollment.status == "enrolled")) if student else None
        # Enrollment is authoritative for students; do not apply a staff
        # department scope before this relationship is resolved.
        section_query = (s.query(D.Section)
                         .filter(D.Section.tenant_id == tenant_id,
                                 D.Section.id.in_(enrolled_section_ids))) if enrolled_section_ids is not None else s.query(D.Section).filter(false())

    total = section_query.order_by(None).count()
    enrollment_counts = (s.query(D.Enrollment.section_id.label("section_id"),
                                 func.sum(case((D.Enrollment.status == "enrolled", 1), else_=0)).label("enrolled"),
                                 func.sum(case((D.Enrollment.status == "provisional", 1), else_=0)).label("provisional"))
                         .filter(D.Enrollment.tenant_id == tenant_id,
                                 D.Enrollment.status.in_(("enrolled", "provisional")))
                         .group_by(D.Enrollment.section_id)
                         .subquery())
    rows = (section_query
            .outerjoin(D.Course, and_(D.Course.id == D.Section.course_id,
                                      D.Course.tenant_id == tenant_id))
            .outerjoin(D.CourseOffering, and_(D.CourseOffering.id == D.Section.offering_id,
                                              D.CourseOffering.tenant_id == tenant_id))
            .outerjoin(D.Program, and_(D.Program.id == D.CourseOffering.program_id,
                                       D.Program.tenant_id == tenant_id))
            .outerjoin(D.Department, and_(D.Department.id == func.coalesce(D.Program.dept_id, D.Section.dept_id),
                                          D.Department.tenant_id == tenant_id))
            .outerjoin(D.StaffMember, and_(D.StaffMember.id == D.Section.faculty_person_id,
                                           D.StaffMember.tenant_id == tenant_id))
            .outerjoin(enrollment_counts, enrollment_counts.c.section_id == D.Section.id)
            .with_entities(
                D.Section, D.Course.code, D.Course.title, D.Course.semester,
                D.Program.id, D.Program.code, D.Program.name,
                D.Department.id, D.Department.name, D.StaffMember.name,
                func.coalesce(enrollment_counts.c.enrolled, 0),
                func.coalesce(enrollment_counts.c.provisional, 0),
            )
            .order_by(D.Section.term.desc(), D.Section.section_code, D.Section.id)
            .offset(offset).limit(limit).all())
    sections = [{
        "id": section.id, "offering_id": section.offering_id, "student_section_id": section.student_section_id,
        "course_code": course_code or "", "course_title": course_title or "", "semester": semester,
        "program_id": program_id or "", "program_code": program_code or "", "program": program_name or "",
        "department_id": department_id or "", "department": department_name or "",
        "section": section.section_code, "term": section.term,
        "faculty": faculty_name or "—", "room": section.room, "schedule": section.schedule,
        "enrolled": int(enrolled or 0), "provisional": int(provisional or 0), "capacity": section.capacity,
    } for (section, course_code, course_title, semester, program_id, program_code, program_name,
           department_id, department_name, faculty_name, enrolled, provisional) in rows]
    # Timetable screens used to fetch this data once per section from the
    # browser.  Return it in one scoped query when explicitly requested.
    # Keeping this opt-in preserves the light-weight default list response.
    if include_timetable and sections:
        section_ids = [item[0].id for item in rows]
        entries_by_section = {section_id: [] for section_id in section_ids}
        for entry in (s.query(D.TimetableEntry)
                      .filter(D.TimetableEntry.tenant_id == tenant_id,
                              D.TimetableEntry.section_id.in_(section_ids))
                      .order_by(D.TimetableEntry.day_of_week, D.TimetableEntry.start_time).all()):
            entries_by_section[entry.section_id].append({
                "id": entry.id, "section_id": entry.section_id,
                "day_of_week": entry.day_of_week, "start_time": entry.start_time,
                "end_time": entry.end_time, "room": entry.room,
                "building": entry.building, "effective_from": entry.effective_from.isoformat() if entry.effective_from else "",
                "effective_to": entry.effective_to.isoformat() if entry.effective_to else "",
                "status": entry.status,
            })
        for item in sections:
            item["timetable"] = entries_by_section.get(item["id"], [])
    return {
        "sections": sections,
        "pagination": {"offset": offset, "limit": limit, "total": total,
                       "has_more": offset + len(sections) < total},
        "can_create": can(s, ctx, "academics", "create_section"),
        "can_assign": can(s, ctx, "academics", "assign_faculty"),
    }


class SectionIn(BaseModel):
    course_id: str
    offering_id: str = Field(min_length=1)
    section_code: str = Field(default="A", min_length=1, max_length=12)
    faculty_id: str = ""
    room: str = ""
    room_id: str | None = None
    schedule: str = "Mon/Wed 10:00"
    capacity: int = Field(default=60, ge=1, le=1000)


@router.post("/academics/sections")
def create_section(body: SectionIn, ctx=Depends(auth), s=Depends(db)):
    dec, verb = gate(s, ctx, "academics", "create_section")
    require(dec)
    c = s.query(D.Course).get(body.course_id)
    if not c:
        raise HTTPException(400, "Unknown course")
    offering = s.query(D.CourseOffering).filter_by(id=body.offering_id, tenant_id=TENANT).first()
    if not offering or offering.course_id != c.id: raise HTTPException(400, "Section course does not match the selected offering")
    if not _offering_in_academic_scope(s, offering, ctx): raise HTTPException(404, "Course offering not found")
    section_code = body.section_code.strip().upper()
    if not section_code:
        raise HTTPException(422, "Section code is required")
    existing = s.query(D.Section).filter_by(offering_id=offering.id, section_code=section_code).first()
    if existing: raise HTTPException(409, "This section already exists for the offering")
    hod_input = s.query(D.HODInput).filter_by(offering_id=offering.id).first()
    if not is_operational_superadmin(ctx):
        if not hod_input or hod_input.status != "Submitted": raise HTTPException(409, "Submit HOD requirements before creating sections")
        if hod_input.required_sections < 1: raise HTTPException(409, "HOD requirements must request at least one section")
        if s.query(D.Section).filter_by(offering_id=offering.id).count() >= hod_input.required_sections:
            raise HTTPException(409, "The required number of sections for this offering already exists")
    c = require_academic_object(s, ctx, s.get(D.Course, body.course_id), "create", "Course")
    room_name = body.room
    if body.room_id:
        from campus_rooms import resolve_section_room
        room_name = resolve_section_room(s, ctx['tenant_id'], c.dept_id, body.room_id)
    sid = uid()
    s.add(D.Section(id=sid, tenant_id=TENANT, course_id=c.id, offering_id=offering.id, dept_id=c.dept_id,
                    term=offering.term, section_code=section_code,
                    faculty_person_id=None, room=room_name, room_id=body.room_id or None,
                    schedule=body.schedule, capacity=body.capacity, scope_ref=c.dept_id))
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "section.create",
                f"section:{sid}", "", "open", f"Section {c.code}-{section_code}")
    return {"id": sid, "decision": dec.as_dict()}


@router.get("/student/registration/sections")
def student_registration_sections(ctx=Depends(auth), s=Depends(db)):
    if ctx["office_n"] != 36: raise HTTPException(403, "Only students may access self-registration")
    student = s.query(D.Student).filter(or_(D.Student.user_id == ctx["sub"], D.Student.id == ctx.get("scope_ref"))).first()
    if not student or str(student.status).lower() != "active": raise HTTPException(403, "Active student profile required")
    rows = []
    for section in s.query(D.Section).filter(D.Section.tenant_id == ctx["tenant_id"]).all():
        offering = s.get(D.CourseOffering, section.offering_id)
        course = s.get(D.Course, section.course_id)
        if not offering or not course or offering.status != "Ready" or not section.faculty_person_id or student.program_id != offering.program_id: continue
        enrolled = s.query(D.Enrollment).filter_by(tenant_id=ctx["tenant_id"], student_id=student.id, section_id=section.id, status="enrolled").first()
        count = s.query(D.Enrollment).filter_by(tenant_id=ctx["tenant_id"], section_id=section.id, status="enrolled").count()
        faculty = s.get(D.StaffMember, section.faculty_person_id)
        rows.append({"id":section.id,"course":course.title,"course_code":course.code,"section":section.section_code,"program":offering.program_id,"term":offering.term,"academic_year":offering.academic_year,"faculty":faculty.name if faculty else "","capacity":section.capacity,"enrolled":count,"status":"Already Enrolled" if enrolled else ("Section Full" if count >= section.capacity else "Available")})
    return {"sections": rows}


@router.post("/student/registration/sections/{section_id}/enroll")
def student_self_enroll(section_id: str, ctx=Depends(auth), s=Depends(db)):
    if ctx["office_n"] != 36: raise HTTPException(403, "Only students may self-enroll")
    student = s.query(D.Student).filter(or_(D.Student.user_id == ctx["sub"], D.Student.id == ctx.get("scope_ref"))).first()
    section = s.query(D.Section).filter_by(id=section_id, tenant_id=ctx["tenant_id"]).first()
    if not student or str(student.status).lower() != "active": raise HTTPException(403, "Active student profile required")
    if not section: raise HTTPException(404, "Section not found")
    offering = s.get(D.CourseOffering, section.offering_id)
    if not offering or offering.status != "Ready" or not section.faculty_person_id: raise HTTPException(409, "This section is not available for enrollment")
    if student.program_id != offering.program_id: raise HTTPException(403, "You are not eligible for this programme section")
    if student.semester and offering.semester and student.semester != offering.semester:
        raise HTTPException(403, "You are not eligible for this semester's section")
    if s.query(D.Enrollment).filter_by(tenant_id=ctx["tenant_id"],student_id=student.id,section_id=section.id).first(): raise HTTPException(409, "Already enrolled in this section")
    if s.query(D.Enrollment).filter_by(tenant_id=ctx["tenant_id"],section_id=section.id,status="enrolled").count() >= section.capacity: raise HTTPException(409, "This section is full")
    row=D.Enrollment(id=uid(),tenant_id=ctx["tenant_id"],student_id=student.id,section_id=section.id,status="enrolled",requested_at=datetime.utcnow()); s.add(row); s.commit()
    write_audit(s,ctx["sub"],actor_name(s,ctx),ctx["office_n"],"enrollment.self_register",f"enrollment:{row.id}","","enrolled",f"section:{section.id}; offering:{offering.id}; term:{offering.term}")
    return {"enrollment":{"id":row.id,"section_id":section.id,"offering_id":offering.id,"status":row.status}}

class TimetableChangeIn(BaseModel):
    timetable_entry_id: str
    class_session_id: str = ""
    change_type: str
    reason: str
    room: str = ""
    start_time: str = ""
    end_time: str = ""
    expected_version: int = Field(ge=1)


def _timetable_change_risk(s, section, entry, kind, session):
    """Classify a published-entry change using persisted impact, never client input.

    Low risk is intentionally narrow: an unenrolled, room-only correction
    before any session has started or been completed. Published timetables
    deliberately materialize future sessions, so treating their mere presence
    as academic impact would make the low-risk route unreachable. Future
    scheduled sessions are synchronized when the approved change is published.
    """
    enrolled = s.query(D.Enrollment).filter_by(
        tenant_id=section.tenant_id, section_id=section.id, status="enrolled"
    ).count()
    has_started_or_completed_session = s.query(D.ClassSession).filter(
        D.ClassSession.timetable_entry_id == entry.id,
        D.ClassSession.status.in_(("Open", "In Progress", "Completed", "checked_in", "completed")),
    ).first() is not None
    if kind == "cancellation":
        return (
            "INSTITUTIONAL",
            "Cancelling a published teaching slot requires institutional operational review.",
            "Academic Coordinator → HOD → Dean Academics → Vice Principal → Academic Coordinator publishes",
        )
    if kind == "room_change" and enrolled == 0 and not has_started_or_completed_session:
        return (
            "LOW",
            "Room-only correction with no enrolled students and no started or completed class session.",
            "Academic Coordinator → HOD → Academic Coordinator publishes",
        )
    return (
        "ACADEMIC",
        f"{kind.replace('_', ' ').title()} affects published teaching delivery" + (f" for {enrolled} enrolled student(s)." if enrolled else "."),
        "Academic Coordinator → HOD → Dean Academics → Academic Coordinator publishes",
    )

@router.get("/academics/timetable-changes")
def list_timetable_changes(ctx=Depends(auth), s=Depends(db)):
    require(gate(s,ctx,"academics","view")[0])
    rows=s.query(D.TimetableException).filter(D.TimetableException.tenant_id==ctx["tenant_id"],D.TimetableException.timetable_entry_id.is_not(None)).order_by(desc(D.TimetableException.detected_at)).all()
    out=[]
    for x in rows:
        entry=s.get(D.TimetableEntry,x.timetable_entry_id); section=s.get(D.Section,x.section_id); offering=s.get(D.CourseOffering,section.offering_id) if section else None; course=s.get(D.Course,offering.course_id) if offering else None; faculty=s.get(D.StaffMember,section.faculty_person_id) if section and section.faculty_person_id else None
        if offering and not _offering_in_academic_scope(s,offering,ctx): continue
        out.append({"id":x.id,"entry_id":x.timetable_entry_id,"plan_id":x.timetable_plan_id,"session_id":x.class_session_id,"status":x.status,"type":x.kind,"reason":x.message,"base_version":x.base_version,"workflow_version_no":getattr(x,"workflow_version_no",1),"risk_level":getattr(x,"risk_level","ACADEMIC"),"risk_reason":getattr(x,"risk_reason","") or "Risk was not classified on this legacy request.","approval_route":getattr(x,"approval_route","") or "Academic Coordinator → HOD → Dean Academics → Vice Principal → Academic Coordinator publishes","requested_by":x.requested_by,"payload":json.loads(x.change_payload_json or "{}"),"created_at":x.detected_at.isoformat() if x.detected_at else "","course":course.code if course else "","section":section.section_code if section else "","faculty":faculty.name if faculty else "","enrolled":s.query(D.Enrollment).filter_by(section_id=x.section_id,status="enrolled").count(),"current":{"room":entry.room if entry else "","start_time":entry.start_time if entry else "","end_time":entry.end_time if entry else "","version":entry.version_no if entry else 0}})
    return {"changes":out}

@router.post("/academics/timetable-changes")
def create_timetable_change(body: TimetableChangeIn, ctx=Depends(auth), s=Depends(db)):
    if ctx["office_n"] not in {10,17,43}: raise HTTPException(403,"Only HOD, Academic Coordinator, or Timetable Officer may request a change")
    entry=s.query(D.TimetableEntry).filter_by(id=body.timetable_entry_id,tenant_id=ctx["tenant_id"]).first(); section=s.get(D.Section,entry.section_id) if entry else None
    plan=s.query(D.TimetablePlanWorkflow).filter_by(timetable_entry_id=body.timetable_entry_id,status="Published").first()
    if not entry or not section or not plan: raise HTTPException(409,"A published timetable entry is required")
    if not _offering_in_academic_scope(s,s.get(D.CourseOffering,section.offering_id),ctx): raise HTTPException(403,"Timetable is outside your academic scope")
    if entry.version_no != body.expected_version: raise HTTPException(409,"This timetable has changed; reload before requesting a change")
    kind=body.change_type.lower()
    if kind not in {"room_change","time_change","cancellation"}: raise HTTPException(422,"Unsupported timetable change type")
    if not body.reason.strip() or (kind=="room_change" and not body.room.strip()): raise HTTPException(422,"Reason and proposed room are required")
    if kind in {"time_change", "room_change"}:
        # A change request is not a new timetable-entry form.  Keep the
        # published entry's effective range while validating the proposed
        # time, so optional effective dates cannot turn a user validation
        # problem into an unhandled server error.
        proposed_slot = type("ProposedTimetableSlot", (), {
            "day_of_week": entry.day_of_week,
            "start_time": body.start_time or entry.start_time,
            "end_time": body.end_time or entry.end_time,
            "room": body.room.strip() if kind == "room_change" else entry.room,
            "effective_from": entry.effective_from.isoformat() if entry.effective_from else "",
            "effective_to": entry.effective_to.isoformat() if entry.effective_to else "",
        })()
        _validate_timetable_slot(s, section, proposed_slot, entry.id)
    session=s.get(D.ClassSession,body.class_session_id) if body.class_session_id else s.query(D.ClassSession).filter_by(timetable_entry_id=entry.id).first()
    risk_level, risk_reason, approval_route = _timetable_change_risk(s, section, entry, kind, session)
    row=D.TimetableException(id=uid(),tenant_id=ctx["tenant_id"],section_id=section.id,timetable_entry_id=entry.id,timetable_plan_id=plan.id,class_session_id=session.id if session else None,kind=kind,severity="change",message=body.reason.strip(),status="DRAFT",requested_by=ctx["sub"],change_payload_json=json.dumps({"room":body.room,"start_time":body.start_time,"end_time":body.end_time}),base_version=entry.version_no,risk_level=risk_level,risk_reason=risk_reason,approval_route=approval_route)
    s.add(row);s.commit();write_audit(s,ctx["sub"],actor_name(s,ctx),ctx["office_n"],"timetable_change.create",f"timetable_exception:{row.id}","","DRAFT",f"{row.message}; risk={risk_level}; route={approval_route}");return {"id":row.id,"status":row.status,"base_version":row.base_version,"workflow_version_no":row.workflow_version_no,"risk_level":risk_level,"risk_reason":risk_reason,"approval_route":approval_route}

@router.post("/academics/timetable-changes/{change_id}/{action}")
def transition_timetable_change(change_id:str,action:str,body: dict | None = None,ctx=Depends(auth),s=Depends(db)):
    row=s.query(D.TimetableException).filter_by(id=change_id,tenant_id=ctx["tenant_id"]).first(); entry=s.get(D.TimetableEntry,row.timetable_entry_id) if row else None
    if not row or not entry: raise HTTPException(404,"Timetable change not found")
    section=s.get(D.Section,row.section_id)
    offering=s.get(D.CourseOffering,section.offering_id) if section else None
    if not _offering_in_academic_scope(s,offering,ctx): raise HTTPException(403,"Timetable change is outside your academic scope")
    # Publication is Coordinator-owned.  Enforce that boundary before exposing
    # workflow or timetable-version state to another office.
    if action=="publish" and ctx["office_n"] != 17:
        raise HTTPException(403,"Only the Academic Coordinator may publish a timetable change")
    risk_level = getattr(row, "risk_level", "INSTITUTIONAL") or "INSTITUTIONAL"
    # Route targets are derived from the persisted server-calculated risk,
    # never from a request parameter or a UI-selected approval path.
    hod_target = "APPROVED" if risk_level == "LOW" else "DEAN_REVIEW"
    dean_target = "APPROVED" if risk_level == "ACADEMIC" else "VP_REVIEW"
    rules={"submit":({"DRAFT","RETURNED"},"HOD_REVIEW",{10,17,43}),"hod_approve":({"HOD_REVIEW"},hod_target,{10}),"dean_approve":({"DEAN_REVIEW"},dean_target,{6}),"vp_approve":({"VP_REVIEW"},"APPROVED",{5}),"return":({"HOD_REVIEW","DEAN_REVIEW","VP_REVIEW"},"RETURNED",{10,6,5}),"reject":({"HOD_REVIEW","DEAN_REVIEW","VP_REVIEW"},"REJECTED",{10,6,5})}
    if action != "publish":
        if action not in rules: raise HTTPException(422,"Unsupported change action")
        if ctx["office_n"] not in rules[action][2]: raise HTTPException(403,"This office is not authorized for this timetable-change action")
    expected_version=(body or {}).get("expected_version")
    if expected_version is not None and int(expected_version) != entry.version_no:
        raise HTTPException(409,"This timetable has changed; refresh before deciding")
    expected_workflow_version=(body or {}).get("expected_workflow_version")
    if expected_workflow_version is not None and int(expected_workflow_version) != getattr(row,"workflow_version_no",1):
        raise HTTPException(409,"Timetable-change workflow version is stale; refresh before deciding")
    if action=="publish":
        if row.status != "APPROVED": raise HTTPException(409,"Only an approved timetable change can be published")
        if entry.version_no!=row.base_version: raise HTTPException(409,"This timetable has changed since this request was created. Review the latest version before publishing this change.")
        if expected_version is not None and int(expected_version) != entry.version_no:
            raise HTTPException(409,"This timetable has changed; refresh before publishing this change")
        p=json.loads(row.change_payload_json or "{}"); session=s.get(D.ClassSession,row.class_session_id) if row.class_session_id else None
        if row.kind=="cancellation":
            entry.status="cancelled"
            if session: session.status="Cancelled"
        else:
            entry.room=p.get("room") or entry.room; entry.start_time=p.get("start_time") or entry.start_time; entry.end_time=p.get("end_time") or entry.end_time
            if session: session.room=entry.room
        if session and row.kind == "time_change":
            session.scheduled_start = datetime.combine(session.session_date, datetime.strptime(entry.start_time, "%H:%M").time())
            session.scheduled_end = datetime.combine(session.session_date, datetime.strptime(entry.end_time, "%H:%M").time())
        entry.version_no+=1;row.status="PUBLISHED";row.workflow_version_no=(getattr(row,"workflow_version_no",1) or 1)+1;row.published_at=datetime.utcnow();s.commit();write_audit(s,ctx["sub"],actor_name(s,ctx),17,"timetable_change.publish",f"timetable_exception:{row.id}","APPROVED","PUBLISHED",row.message)
        section=s.get(D.Section,row.section_id); faculty=s.get(D.StaffMember,section.faculty_person_id) if section else None
        if faculty and faculty.user_id: notify(s,faculty.user_id,"Timetable change published",f"Change {row.id}; entry {entry.id}; session {row.class_session_id or ''}.","info")
        for enrollment in s.query(D.Enrollment).filter_by(section_id=row.section_id,status="enrolled").all():
            student=s.get(D.Student,enrollment.student_id)
            if student and student.user_id: notify(s,student.user_id,"Timetable change published",f"Change {row.id}; entry {entry.id}; session {row.class_session_id or ''}.","info")
        return {"id":row.id,"status":row.status,"entry_version":entry.version_no,"workflow_version_no":row.workflow_version_no}
    states,target,roles=rules[action]
    if row.status not in states: raise HTTPException(409,"Change is not at this workflow stage")
    reason = str((body or {}).get("reason", "")).strip()
    if action in {"return", "reject"} and not reason:
        raise HTTPException(422, "A reason is required when returning or rejecting a timetable change")
    if action.endswith("approve") and row.requested_by==ctx["sub"]: raise HTTPException(403,"Requester cannot approve their own change")
    previous = row.status
    row.status=target; row.workflow_version_no=(getattr(row,"workflow_version_no",1) or 1)+1; s.commit();write_audit(s,ctx["sub"],actor_name(s,ctx),ctx["office_n"],"timetable_change."+action,f"timetable_exception:{row.id}",previous,target,reason or row.message)
    recipients={"HOD_REVIEW":10,"DEAN_REVIEW":6,"VP_REVIEW":5}.get(target)
    body_msg=f"Change {row.id}; entry {row.timetable_entry_id}; plan {row.timetable_plan_id}; session {row.class_session_id or ''}."
    if recipients:
        _notify_timetable_office(s,recipients,"Timetable change requires review",body_msg)
    elif target=="APPROVED": notify(s,row.requested_by,"Timetable change ready to publish",body_msg,"action")
    elif target in {"RETURNED","REJECTED"}: notify(s,row.requested_by,f"Timetable change {target.lower()}",body_msg,"action")
    return {"id":row.id,"status":row.status,"workflow_version_no":row.workflow_version_no}


@router.get("/academics/section/{section_id}/timetable")
def section_timetable(section_id: str, ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "academics", "view")[0])
    section = _section_or_404(s, section_id)
    # Students may read only their own enrolled sections.  Check that explicit
    # relationship before applying staff/office scope rules.
    if ctx["office_n"] == 36:
        student = s.query(D.Student).filter(or_(D.Student.user_id == ctx["sub"], D.Student.id == ctx.get("scope_ref"))).first()
        enrolled = s.query(D.Enrollment).filter_by(student_id=student.id, section_id=section.id, status="enrolled").first() if student else None
        if not enrolled:
            raise HTTPException(403, "Section is not assigned to this student")
    else:
        section = require_academic_object(s, ctx, section, "read", "Section")
    if ctx["office_n"] in {11, 12, 13, 14}:
        staff = s.query(D.StaffMember).filter_by(user_id=ctx["sub"], tenant_id=TENANT).first()
        if not staff or not any(row.section_id == section.id for row in active_allocations_for_faculty(s, staff.id)):
            raise HTTPException(403, "Not your section")
    rows = (s.query(D.TimetableEntry)
            .filter(D.TimetableEntry.section_id == section.id)
            .order_by(D.TimetableEntry.day_of_week, D.TimetableEntry.start_time).all())
    return {
        "entries": [{
            "id": row.id,
            "day_of_week": row.day_of_week,
            "start_time": row.start_time,
            "end_time": row.end_time,
            "room": row.room,
            "building": row.building,
            "status": row.status,
            "effective_from": row.effective_from.isoformat() if row.effective_from else "",
            "effective_to": row.effective_to.isoformat() if row.effective_to else "",
            "slot": _format_time_label(row.start_time, row.end_time),
        } for row in rows],
        "can_manage": can(s, ctx, "academics", "manage_timetable"),
    }


def _clock_minutes(value: str) -> int:
    try:
        hours, minutes = (int(part) for part in str(value or '').split(':', 1))
        return hours * 60 + minutes
    except (TypeError, ValueError):
        return -1


@router.get("/academics/conflicts")
def academic_conflicts(academic_year: str = "", student_year: int | None = None, program_id: str = "", department_id: str = "", conflict_type: str = "", severity: str = "", status: str = "", resolved: str = "", ctx=Depends(auth), s=Depends(db)):
    """Compute current timetable conflicts from persisted active entries.

    This is deliberately read-only: re-planning remains subject to the existing
    timetable mutation capability and section ownership checks.
    """
    require(gate(s, ctx, "academics", "view")[0])
    sections = {row.id: row for row in s.query(D.Section).all()}
    courses = {row.id: row for row in s.query(D.Course).all()}
    entries = [row for row in s.query(D.TimetableEntry).filter(D.TimetableEntry.status == "active").all()
               if row.section_id in sections]
    conflicts = []
    for index, left in enumerate(entries):
        left_section = sections[left.section_id]
        left_course = courses.get(left_section.course_id)
        left_start, left_end = _clock_minutes(left.start_time), _clock_minutes(left.end_time)
        if left_start < 0 or left_end <= left_start:
            continue
        for right in entries[index + 1:]:
            if left.day_of_week != right.day_of_week:
                continue
            right_start, right_end = _clock_minutes(right.start_time), _clock_minutes(right.end_time)
            if right_start < 0 or right_end <= right_start or left_start >= right_end or right_start >= left_end:
                continue
            right_section = sections[right.section_id]
            right_course = courses.get(right_section.course_id)
            kinds = []
            if left_section.faculty_person_id and left_section.faculty_person_id == right_section.faculty_person_id:
                kinds.append("faculty_overlap")
            if left.room and right.room and left.room.strip().lower() == right.room.strip().lower():
                kinds.append("lab_conflict" if "lab" in left.room.lower() else "room_conflict")
            same_group = left_section.student_section_id and left_section.student_section_id == right_section.student_section_id
            legacy_group = (not left_section.student_section_id and not right_section.student_section_id
                and left_section.dept_id == right_section.dept_id and left_section.term == right_section.term
                and left_section.section_code == right_section.section_code and left_course and right_course
                and left_course.semester == right_course.semester and left_course.program_id == right_course.program_id)
            if same_group or legacy_group:
                kinds.append("student_cohort_overlap")
            kinds = list(dict.fromkeys(kinds))
            for kind in kinds:
                    key = f"{kind}:{min(left.id, right.id)}:{max(left.id, right.id)}"
                    severity_value = "Critical" if kind == "student_cohort_overlap" else ("High" if kind in {"faculty_overlap", "lab_conflict"} else "Medium")
                    saved = s.query(D.TimetableConflict).filter(D.TimetableConflict.conflict_key == key).first()
                    if not saved:
                        saved = D.TimetableConflict(id=uid(), tenant_id=TENANT, conflict_key=key, conflict_type=kind, severity=severity_value, left_entry_id=left.id, right_entry_id=right.id, detected_at=datetime.utcnow(), updated_at=datetime.utcnow())
                        s.add(saved)
                    elif saved.status != "Resolved":
                        saved.severity = severity_value
                    conflicts.append({
                    "id": saved.id, "conflict_key": key, "type": kind,
                    "severity": saved.severity, "status": saved.status, "detected_at": (saved.detected_at or datetime.utcnow()).isoformat(),
                    "day_of_week": left.day_of_week, "start_time": max(left.start_time, right.start_time),
                    "end_time": min(left.end_time, right.end_time),
                    "resolution_note": saved.resolution_note, "resolved_by": saved.resolved_by, "resolved_at": saved.resolved_at.isoformat() if saved.resolved_at else "",
                    "academic_year": getattr(left_section, "academic_year", "") or left_section.term, "student_year": getattr(left_section, "year", None),
                    "program_id": getattr(left_section, "program_id", "") or (s.get(D.CourseOffering, left_section.offering_id).program_id if left_section.offering_id and s.get(D.CourseOffering, left_section.offering_id) else ""), "department_id": left_section.dept_id,
                    "department_name": s.get(D.Department, left_section.dept_id).name if s.get(D.Department, left_section.dept_id) else "",
                    "program_name": s.get(D.Program, getattr(left_section, "program_id", "") or (s.get(D.CourseOffering, left_section.offering_id).program_id if left_section.offering_id and s.get(D.CourseOffering, left_section.offering_id) else "")).name if s.get(D.Program, getattr(left_section, "program_id", "") or (s.get(D.CourseOffering, left_section.offering_id).program_id if left_section.offering_id and s.get(D.CourseOffering, left_section.offering_id) else "")) else "",
                    "left": {"entry_id": left.id, "section_id": left.section_id, "section": left_section.section_code, "course": left_course.code if left_course else "", "course_name": left_course.title if left_course else "", "faculty": left_section.faculty_person_id or "", "room": left.room},
                    "right": {"entry_id": right.id, "section_id": right.section_id, "section": right_section.section_code, "course": right_course.code if right_course else "", "course_name": right_course.title if right_course else "", "faculty": right_section.faculty_person_id or "", "room": right.room},
                    })
    s.commit()
    if ctx.get("office_n") == 10:
        allowed = set(_hod_department_ids(s, ctx))
        conflicts = [x for x in conflicts if x["department_id"] in allowed or x["right"]["section_id"] in {z.section_id for z in entries if z.section_id and sections[z.section_id].dept_id in allowed}]
    if academic_year: conflicts = [x for x in conflicts if x["academic_year"] == academic_year]
    if student_year is not None: conflicts = [x for x in conflicts if x["student_year"] == student_year]
    if program_id: conflicts = [x for x in conflicts if x["program_id"] == program_id]
    if department_id: conflicts = [x for x in conflicts if x["department_id"] == department_id]
    if conflict_type: conflicts = [x for x in conflicts if x["type"] == conflict_type]
    if severity: conflicts = [x for x in conflicts if x["severity"] == severity]
    if status: conflicts = [x for x in conflicts if x["status"] == status]
    if resolved in {"true", "1", "yes"}: conflicts = [x for x in conflicts if x["status"] == "Resolved"]
    elif resolved in {"false", "0", "no"}: conflicts = [x for x in conflicts if x["status"] != "Resolved"]
    summary = {"total_active": sum(x["status"] != "Resolved" for x in conflicts), "critical": sum(x["severity"] == "Critical" for x in conflicts), "high": sum(x["severity"] == "High" for x in conflicts), "faculty": sum(x["type"] == "faculty_overlap" for x in conflicts), "room": sum(x["type"] == "room_conflict" for x in conflicts), "student": sum(x["type"] == "student_cohort_overlap" for x in conflicts), "lab": sum(x["type"] == "lab_conflict" for x in conflicts), "resolved": sum(x["status"] == "Resolved" for x in conflicts)}
    return {"conflicts": conflicts, "summary": summary, "can_manage": can(s, ctx, "academics", "manage_timetable")}


class ConflictResolveIn(BaseModel):
    note: str = ""

@router.post("/academics/conflicts/{conflict_id}/resolve")
def resolve_academic_conflict(conflict_id: str, body: ConflictResolveIn, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "academics", "manage_timetable"); require(dec)
    row = s.get(D.TimetableConflict, conflict_id)
    if not row: raise HTTPException(404, "Conflict not found")
    if ctx.get("office_n") == 10:
        allowed = set(_hod_department_ids(s, ctx)); left = s.get(D.TimetableEntry, row.left_entry_id); right = s.get(D.TimetableEntry, row.right_entry_id)
        if not left or not right or s.get(D.Section, left.section_id).dept_id not in allowed:
            raise HTTPException(403, "You are not authorized to resolve this conflict")
    if not body.note.strip(): raise HTTPException(400, "Resolution note is required")
    row.status, row.resolution_note, row.resolved_by, row.resolved_at, row.updated_at = "Resolved", body.note.strip(), ctx["sub"], datetime.utcnow(), datetime.utcnow()
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "academics.conflict.resolve", f"conflict:{row.id}", "Active", "Resolved", body.note.strip())
    return {"status": row.status, "decision": dec.as_dict()}


class TimetableEntryIn(BaseModel):
    day_of_week: int
    start_time: str
    end_time: str
    room: str = ""
    building: str = ""
    effective_from: str = ""
    effective_to: str = ""


def _validate_timetable_slot(s, section, body, exclude_id=""):
    """Validate time ranges and prevent section, room, or faculty clashes."""
    from datetime import datetime as _dt
    if int(body.day_of_week) not in range(7):
        raise HTTPException(422, "Teaching day must be between Monday (0) and Sunday (6)")
    try:
        start = _dt.strptime(body.start_time, "%H:%M").time()
        end = _dt.strptime(body.end_time, "%H:%M").time()
    except ValueError:
        raise HTTPException(422, "Start and end time must use HH:MM format")
    if end <= start:
        raise HTTPException(422, "End time must be later than start time")
    room_value = (body.room or section.room or "").strip()
    if not room_value:
        raise HTTPException(422, "A teaching room is required")
    try:
        effective_from_value = getattr(body, "effective_from", "") or ""
        effective_to_value = getattr(body, "effective_to", "") or ""
        effective_from = date.fromisoformat(effective_from_value) if effective_from_value else None
        effective_to = date.fromisoformat(effective_to_value) if effective_to_value else None
    except ValueError:
        raise HTTPException(422, "Effective dates must use YYYY-MM-DD format")
    if effective_from and effective_to and effective_to < effective_from:
        raise HTTPException(422, "Effective end date cannot be earlier than the start date")
    rows = s.query(D.TimetableEntry, D.Section).join(D.Section, D.Section.id == D.TimetableEntry.section_id).filter(
        D.TimetableEntry.tenant_id == section.tenant_id,
        D.TimetableEntry.status == "active",
        D.TimetableEntry.day_of_week == int(body.day_of_week),
    ).all()
    room = room_value.lower()
    for row, other in rows:
        if row.id == exclude_id or row.start_time >= body.end_time or row.end_time <= body.start_time:
            continue
        same_section = other.id == section.id or bool(section.student_section_id and other.student_section_id == section.student_section_id)
        same_room = room and (row.room or "").strip().lower() == room
        same_faculty = section.faculty_person_id and other.faculty_person_id == section.faculty_person_id
        if same_section or same_room or same_faculty:
            kind = "section" if same_section else ("room" if same_room else "faculty")
            raise HTTPException(409, f"Timetable conflict: overlapping {kind} slot")


def _validate_existing_timetable_entry(s, entry, section):
    from types import SimpleNamespace
    _validate_timetable_slot(s, section, SimpleNamespace(
        day_of_week=entry.day_of_week, start_time=entry.start_time,
        end_time=entry.end_time, room=entry.room,
        effective_from=entry.effective_from.isoformat() if entry.effective_from else "",
        effective_to=entry.effective_to.isoformat() if entry.effective_to else "",
    ), exclude_id=entry.id)


@router.post("/academics/section/{section_id}/timetable")
def create_timetable_entry(section_id: str, body: TimetableEntryIn, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "academics", "manage_timetable")
    require(dec)
    section = require_academic_object(s, ctx, _section_or_404(s, section_id), "create", "Section")
    if not _can_manage_section_for_timetable(s, ctx, section):
        raise HTTPException(403, "You are not authorized to manage the timetable for this section")
    if section.student_section_id and not section.faculty_person_id:
        raise HTTPException(409, "Approve the subject teacher allocation before creating timetable slots")
    _validate_timetable_slot(s, section, body)
    who = actor_name(s, ctx)
    row = D.TimetableEntry(
        id=uid(), tenant_id=TENANT, section_id=section.id,
        day_of_week=max(0, min(6, int(body.day_of_week))),
        start_time=body.start_time, end_time=body.end_time,
        room=body.room or section.room, building=body.building,
        effective_from=date.fromisoformat(body.effective_from) if body.effective_from else None,
        effective_to=date.fromisoformat(body.effective_to) if body.effective_to else None,
        status="active", created_by=who, updated_by=who,
    )
    s.add(row)
    s.commit()
    write_audit(s, ctx["sub"], who, ctx["office_n"], "timetable.create",
                f"timetable:{row.id}", "", "active",
                f"Created timetable entry for section {section.section_code}")
    return {"id": row.id, "decision": dec.as_dict()}


@router.put("/academics/timetable/{entry_id}")
def update_timetable_entry(entry_id: str, body: TimetableEntryIn, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "academics", "manage_timetable")
    require(dec)
    row = s.query(D.TimetableEntry).filter(D.TimetableEntry.tenant_id == ctx["tenant_id"], D.TimetableEntry.id == entry_id).first()
    if not row:
        raise HTTPException(404, "Timetable entry not found")
    section = require_academic_object(s, ctx, _section_or_404(s, row.section_id), "edit", "Section")
    if not _can_manage_section_for_timetable(s, ctx, section):
        raise HTTPException(403, "You are not authorized to manage the timetable for this section")
    _validate_timetable_slot(s, section, body, row.id)
    changed = any((
        row.day_of_week != max(0, min(6, int(body.day_of_week))), row.start_time != body.start_time,
        row.end_time != body.end_time, row.room != (body.room or section.room), row.building != body.building,
        (row.effective_from.isoformat() if row.effective_from else "") != (body.effective_from or ""),
        (row.effective_to.isoformat() if row.effective_to else "") != (body.effective_to or ""),
    ))
    plan = s.query(D.TimetablePlanWorkflow).filter_by(timetable_entry_id=row.id).first()
    if changed and plan and plan.status in {"Published", "Closed"}:
        raise HTTPException(409, "A published timetable cannot be changed. Use the timetable exception workflow.")
    prev_state = row.status
    row.day_of_week = max(0, min(6, int(body.day_of_week)))
    row.start_time = body.start_time
    row.end_time = body.end_time
    row.room = body.room or section.room
    row.building = body.building
    row.effective_from = date.fromisoformat(body.effective_from) if body.effective_from else None
    row.effective_to = date.fromisoformat(body.effective_to) if body.effective_to else None
    row.updated_by = actor_name(s, ctx)
    row.updated_at = datetime.utcnow()
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "timetable.update",
                f"timetable:{row.id}", prev_state, row.status,
                f"Updated timetable entry for section {section.section_code}")
    # A changed draft must travel through every governance stage again.  Keep the
    # same plan identity so reviewers and the audit history retain the version lineage.
    if changed and plan and plan.status in {"HOD Review", "Dean Review", "VP Review", "Approved"}:
        before = plan.status
        plan.status, plan.last_action, plan.reason = "HOD Returned", "Timetable changed; re-submission required", "Timetable changed after submission; HOD, Dean, and VP review are required again."
        plan.updated_by, plan.updated_at = ctx["sub"], datetime.utcnow()
        s.commit()
        write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "timetable_plan.invalidate", f"timetable_plan:{plan.id}", before, plan.status, plan.reason)
        notify(s, plan.submitted_by, "Timetable re-review required", f"A timetable you submitted was changed and must be re-submitted for HOD, Dean, and VP review.", "action")
    return {"id": row.id, "decision": dec.as_dict()}


@router.post("/academics/timetable/{entry_id}/deactivate")
def deactivate_timetable_entry(entry_id: str, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "academics", "manage_timetable")
    require(dec)
    row = s.query(D.TimetableEntry).filter(D.TimetableEntry.tenant_id == ctx["tenant_id"], D.TimetableEntry.id == entry_id).first()
    if not row:
        raise HTTPException(404, "Timetable entry not found")
    section = require_academic_object(s, ctx, _section_or_404(s, row.section_id), "edit", "Section")
    if not _can_manage_section_for_timetable(s, ctx, section):
        raise HTTPException(403, "You are not authorized to manage the timetable for this section")
    plan = s.query(D.TimetablePlanWorkflow).filter_by(timetable_entry_id=row.id).first()
    if plan and plan.status not in {"Draft", "HOD Returned", "Dean Returned", "VP Returned"}:
        raise HTTPException(409, "Only draft or returned timetable slots may be removed; use the timetable change workflow")
    prev_state = row.status
    row.status = "inactive"
    row.updated_by = actor_name(s, ctx)
    row.updated_at = datetime.utcnow()
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "timetable.update",
                f"timetable:{row.id}", prev_state, row.status,
                f"Deactivated timetable entry for section {section.section_code}")
    return {"status": row.status, "decision": dec.as_dict()}


def _timetable_plan_payload(row, s=None):
    payload = {"id": row.id, "offering_id": row.offering_id, "section_id": row.section_id, "timetable_entry_id": row.timetable_entry_id, "status": row.status, "last_action": row.last_action, "reason": row.reason, "submitted_by": row.submitted_by, "updated_by": row.updated_by, "updated_at": row.updated_at.isoformat() if row.updated_at else "", "version_no": getattr(row, "version_no", 1)}
    if not s:
        return payload
    offering, section, entry = s.get(D.CourseOffering, row.offering_id), s.get(D.Section, row.section_id), s.get(D.TimetableEntry, row.timetable_entry_id)
    course = s.get(D.Course, offering.course_id) if offering else None
    program = s.get(D.Program, offering.program_id) if offering else None
    faculty = s.get(D.StaffMember, section.faculty_person_id) if section and section.faculty_person_id else None
    submitted = s.get(User, row.submitted_by)
    return {**payload, "offering": {"course_code": course.code if course else "", "course_title": course.title if course else "", "program": program.name if program else "", "term": offering.term if offering else ""},
            "section": section.section_code if section else "", "faculty": faculty.name if faculty else "", "faculty_id": faculty.id if faculty else "",
            "timetable": {"day_of_week": entry.day_of_week, "start_time": entry.start_time, "end_time": entry.end_time, "room": entry.room, "building": entry.building} if entry else None,
            "submitted_actor": (getattr(submitted, "name", "") or getattr(submitted, "username", "") or row.submitted_by)}


def _notify_timetable_office(s, office_n, title, body):
    for user in s.query(User).filter(User.office_n == office_n, User.status == "active").all():
        notify(s, user.id, title, body, "action")


def _notify_timetable_recipients(s, plan):
    section = s.get(D.Section, plan.section_id)
    if not section:
        return
    faculty = s.get(D.StaffMember, section.faculty_person_id) if section.faculty_person_id else None
    if faculty and faculty.user_id:
        notify(s, faculty.user_id, "Timetable published", f"Timetable plan {plan.id}; entry {plan.timetable_entry_id}; section {section.section_code} is published.", "info")
    for enrollment in s.query(D.Enrollment).filter_by(section_id=section.id, status="enrolled").all():
        student = s.get(D.Student, enrollment.student_id)
        if student and student.user_id:
            notify(s, student.user_id, "Timetable published", f"Timetable plan {plan.id}; entry {plan.timetable_entry_id}; section {section.section_code} is published.", "info")


def _materialize_published_timetable_sessions(s, plan):
    """Create the bounded, recurring session register for a published slot.

    A timetable is operational only when professors can see concrete class
    sessions.  The materialization is idempotent and bounded by the configured
    effective range (or a 16-week planning horizon when no end date is given).
    """
    entry = s.get(D.TimetableEntry, plan.timetable_entry_id)
    if not entry or entry.status != "active":
        return 0
    allocation = active_allocation_for_section(s, entry.section_id, entry.effective_from or date.today())
    if not allocation:
        return 0
    start = entry.effective_from or date.today()
    end = entry.effective_to or (start + timedelta(days=111))
    if end < start:
        return 0
    first = start + timedelta(days=(entry.day_of_week - start.weekday()) % 7)
    created = 0
    current = first
    while current <= end:
        exists = s.query(D.ClassSession).filter(
            D.ClassSession.timetable_entry_id == entry.id,
            D.ClassSession.session_date == current,
        ).first()
        if not exists and class_session_for_timetable(s, entry, current, allocation):
            created += 1
        current += timedelta(days=7)
    return created


@router.get("/academics/timetable-plans")
def list_timetable_plans(ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "academics", "view")[0])
    tenant_id = ctx["tenant_id"]
    # The former implementation performed up to six ORM lookups per plan,
    # then another two per plan while applying HOD scope.  Resolve the review
    # queue as one joined query instead.
    allowed_departments = _hod_department_ids(s, ctx)
    query = (s.query(D.TimetablePlanWorkflow, D.CourseOffering, D.Section,
                     D.TimetableEntry, D.Course, D.Program, D.StaffMember)
             .outerjoin(D.CourseOffering, and_(D.CourseOffering.id == D.TimetablePlanWorkflow.offering_id,
                                               D.CourseOffering.tenant_id == tenant_id))
             .outerjoin(D.Section, and_(D.Section.id == D.TimetablePlanWorkflow.section_id,
                                        D.Section.tenant_id == tenant_id))
             .outerjoin(D.TimetableEntry, and_(D.TimetableEntry.id == D.TimetablePlanWorkflow.timetable_entry_id,
                                               D.TimetableEntry.tenant_id == tenant_id))
             .outerjoin(D.Course, and_(D.Course.id == D.CourseOffering.course_id, D.Course.tenant_id == tenant_id))
             .outerjoin(D.Program, and_(D.Program.id == D.CourseOffering.program_id, D.Program.tenant_id == tenant_id))
             .outerjoin(D.StaffMember, and_(D.StaffMember.id == D.Section.faculty_person_id,
                                            D.StaffMember.tenant_id == tenant_id))
             .filter(D.TimetablePlanWorkflow.tenant_id == tenant_id))
    if allowed_departments is not None:
        query = query.filter(or_(D.Program.dept_id.in_(allowed_departments), D.Course.dept_id.in_(allowed_departments))) if allowed_departments else query.filter(false())
    rows = query.order_by(D.TimetablePlanWorkflow.updated_at.desc()).all()
    submitter_ids = {plan.submitted_by for plan, *_ in rows if plan.submitted_by}
    submitters = {u.id: (getattr(u, "name", "") or u.username or u.id) for u in s.query(User).filter(User.id.in_(submitter_ids)).all()} if submitter_ids else {}
    plans = []
    for plan, offering, section, entry, course, program, faculty in rows:
        payload = _timetable_plan_payload(plan)
        payload.update({
            "offering": {"course_code": course.code if course else "", "course_title": course.title if course else "",
                         "program": program.name if program else "", "term": offering.term if offering else ""},
            "section": section.section_code if section else "", "faculty": faculty.name if faculty else "",
            "faculty_id": faculty.id if faculty else "",
            "timetable": {"id": entry.id, "day_of_week": entry.day_of_week, "start_time": entry.start_time,
                          "end_time": entry.end_time, "room": entry.room, "building": entry.building} if entry else None,
            "submitted_actor": submitters.get(plan.submitted_by, plan.submitted_by),
        })
        plans.append(payload)
    return {"plans": plans}


@router.post("/academics/timetable-plans/submit")
def submit_timetable_plan(body: dict, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "academics", "manage_timetable"); require(dec)
    if ctx["office_n"] not in {17, 43} and not is_operational_superadmin(ctx): raise HTTPException(403, "Only the Academic Coordinator or Timetable Officer may submit a timetable for review")
    entry = s.get(D.TimetableEntry, body.get("timetable_entry_id")); section = s.get(D.Section, body.get("section_id"))
    if not entry or not section or entry.section_id != section.id:
        raise HTTPException(404, "The timetable entry does not belong to the selected section. Refresh the workspace and try again.")
    if entry.status != "active":
        raise HTTPException(409, "Only an active timetable entry can be submitted for review.")
    if not section.faculty_person_id:
        raise HTTPException(409, "Faculty allocation must be approved by Dean Academics before HOD timetable review can begin.")
    missing = [
        label for label, value in (
            ("room", entry.room),
            ("teaching day", entry.day_of_week is not None and entry.day_of_week >= 0),
            ("start time", entry.start_time),
            ("end time", entry.end_time),
        ) if not value
    ]
    if missing:
        raise HTTPException(422, f"Complete the timetable entry before review: {', '.join(missing)}.")
    offering_id = body.get("offering_id") or section.offering_id
    if not offering_id: raise HTTPException(400, "Timetable plan must belong to a course offering")
    if offering_id != section.offering_id or section.tenant_id != ctx["tenant_id"] or entry.tenant_id != ctx["tenant_id"]: raise HTTPException(400, "Timetable must belong to the selected offering and institute")
    if not _offering_in_academic_scope(s, s.get(D.CourseOffering, offering_id), ctx): raise HTTPException(404, "Course offering not found")
    _validate_existing_timetable_entry(s, entry, section)
    # Existing conflict engine is authoritative; reject any active overlap involving this entry.
    others = s.query(D.TimetableEntry).filter(D.TimetableEntry.status == "active", D.TimetableEntry.day_of_week == entry.day_of_week, D.TimetableEntry.id != entry.id).all()
    for other in others:
        if other.day_of_week == entry.day_of_week and _clock_minutes(entry.start_time) < _clock_minutes(other.end_time) and _clock_minutes(other.start_time) < _clock_minutes(entry.end_time):
            other_section = s.get(D.Section, other.section_id)
            if entry.room and entry.room == other.room:
                raise HTTPException(
                    409,
                    f"Room conflict: {entry.room} is already booked on this day from {other.start_time} to {other.end_time}. Choose another room or time.",
                )
            if section.faculty_person_id and other_section and section.faculty_person_id == other_section.faculty_person_id:
                faculty = s.get(D.StaffMember, section.faculty_person_id)
                course = s.get(D.Course, other_section.course_id)
                assignment = f"{course.code} · Section {other_section.section_code}" if course else f"Section {other_section.section_code}"
                raise HTTPException(
                    409,
                    f"Faculty conflict: {(faculty.name if faculty else 'The assigned faculty member')} is already scheduled for {assignment} from {other.start_time} to {other.end_time} on this day. Choose another time or submit a revised allocation.",
                )
    row = s.query(D.TimetablePlanWorkflow).filter_by(timetable_entry_id=entry.id).first() or D.TimetablePlanWorkflow(id=uid(), tenant_id=TENANT, offering_id=offering_id, section_id=section.id, timetable_entry_id=entry.id, created_at=datetime.utcnow())
    if row.status in {"Published", "Closed"}:
        raise HTTPException(409, "A published timetable cannot be re-submitted")
    before = row.status or "Draft"
    row.status, row.last_action, row.reason, row.submitted_by, row.updated_by, row.updated_at = "HOD Review", "Submitted for HOD review", "", ctx["sub"], ctx["sub"], datetime.utcnow(); s.add(row); s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "timetable_plan.submit", f"timetable_plan:{row.id}", before, row.status, "Submitted for HOD review")
    _notify_timetable_office(s, 10, "Timetable awaiting HOD review", f"Timetable plan {row.id} is ready for HOD review.")
    return {"plan": _timetable_plan_payload(row), "decision": dec.as_dict()}


@router.post("/academics/timetable-plans/{plan_id}/hod-decision")
def timetable_hod_decision(plan_id: str, body: dict, ctx=Depends(auth), s=Depends(db)):
    if ctx["office_n"] != 10 and not is_operational_superadmin(ctx): raise HTTPException(403, "Only the HOD office may review this stage")
    dec, _ = gate(s, ctx, "approvals", "approve" if body.get("action") == "approve" else "reject"); require(dec)
    row = s.get(D.TimetablePlanWorkflow, plan_id)
    if not row or row.status != "HOD Review": raise HTTPException(409, "Plan is not awaiting HOD review")
    if not _offering_in_academic_scope(s, s.get(D.CourseOffering, row.offering_id), ctx): raise HTTPException(404, "Timetable plan not found")
    action = body.get("action")
    if action not in {"approve", "return"}: raise HTTPException(422, "Action must be approve or return")
    if action == "return" and not body.get("reason", "").strip(): raise HTTPException(422, "A return reason is required")
    if body.get("expected_version") is not None and int(body.get("expected_version")) != row.version_no:
        raise HTTPException(409, "Timetable plan version is stale; refresh before deciding")
    row.status = "Dean Review" if action == "approve" else "HOD Returned"
    row.last_action, row.reason, row.updated_by, row.updated_at = f"HOD {action}", body.get("reason", "").strip(), ctx["sub"], datetime.utcnow()
    row.version_no = (row.version_no or 1) + 1
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "timetable_plan.hod_decision", f"timetable_plan:{row.id}", "HOD Review", row.status, row.reason)
    if action == "approve": _notify_timetable_office(s, 6, "Timetable awaiting Dean review", f"Timetable plan {row.id} passed HOD review and awaits academic-governance review.")
    else: notify(s, row.submitted_by, "Timetable returned by HOD", row.reason, "action")
    return {"plan": _timetable_plan_payload(row), "decision": dec.as_dict()}


@router.post("/academics/timetable-plans/{plan_id}/dean-decision")
def timetable_dean_decision(plan_id: str, body: dict, ctx=Depends(auth), s=Depends(db)):
    if ctx["office_n"] != 6 and not is_operational_superadmin(ctx): raise HTTPException(403, "Only the Dean Academics office may review this stage")
    dec, _ = gate(s, ctx, "approvals", "approve" if body.get("action") == "approve" else "reject"); require(dec)
    row = s.get(D.TimetablePlanWorkflow, plan_id)
    if not row or row.status != "Dean Review": raise HTTPException(409, "Plan is not awaiting Dean review")
    if not _offering_in_academic_scope(s, s.get(D.CourseOffering, row.offering_id), ctx): raise HTTPException(404, "Timetable plan not found")
    action = body.get("action")
    if action not in {"approve", "return"}: raise HTTPException(422, "Action must be approve or return")
    if action == "return" and not body.get("reason", "").strip(): raise HTTPException(422, "A return reason is required")
    if body.get("expected_version") is not None and int(body.get("expected_version")) != row.version_no:
        raise HTTPException(409, "Timetable plan version is stale; refresh before deciding")
    row.status = "VP Review" if action == "approve" else "Dean Returned"
    row.last_action, row.reason, row.updated_by, row.updated_at = f"Dean {action}", body.get("reason", "").strip(), ctx["sub"], datetime.utcnow()
    row.version_no = (row.version_no or 1) + 1
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "timetable_plan.dean_decision", f"timetable_plan:{row.id}", "Dean Review", row.status, row.reason)
    if action == "approve": _notify_timetable_office(s, 5, "Timetable awaiting VP approval", f"Timetable plan {row.id} passed HOD and Dean review and awaits operational approval.")
    else: notify(s, row.submitted_by, "Timetable returned by Dean", row.reason, "action")
    return {"plan": _timetable_plan_payload(row), "decision": dec.as_dict()}


@router.post("/academics/timetable-plans/{plan_id}/vp-decision")
def timetable_vp_decision(plan_id: str, body: dict, ctx=Depends(auth), s=Depends(db)):
    if ctx["office_n"] != 5 and not is_operational_superadmin(ctx): raise HTTPException(403, "Only the Vice Principal office may review this stage")
    dec, _ = gate(s, ctx, "approvals", "approve" if body.get("action") == "approve" else "reject"); require(dec)
    row = s.get(D.TimetablePlanWorkflow, plan_id)
    if not row or row.status != "VP Review": raise HTTPException(409, "Plan is not awaiting VP review")
    if not _offering_in_academic_scope(s, s.get(D.CourseOffering, row.offering_id), ctx): raise HTTPException(404, "Timetable plan not found")
    action = body.get("action")
    if action not in {"approve", "return"}: raise HTTPException(422, "Action must be approve or return")
    if action == "return" and not body.get("reason", "").strip(): raise HTTPException(422, "A return reason is required")
    expected_version = body.get("expected_version")
    if expected_version is not None and int(expected_version) != row.version_no:
        raise HTTPException(409, "Timetable plan version is stale; refresh before deciding")
    row.status = "Approved" if action == "approve" else "VP Returned"
    row.last_action, row.reason, row.updated_by, row.updated_at = f"VP {action}", body.get("reason", "").strip(), ctx["sub"], datetime.utcnow()
    row.version_no = (row.version_no or 1) + 1
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "timetable_plan.vp_decision", f"timetable_plan:{row.id}", "VP Review", row.status, row.reason)
    if action == "approve": notify(s, row.submitted_by, "Timetable ready to publish", f"Timetable plan {row.id} has HOD, Dean, and VP approval. Publish it when ready.", "action")
    else: notify(s, row.submitted_by, "Timetable returned by VP", row.reason, "action")
    return {"plan": _timetable_plan_payload(row), "decision": dec.as_dict()}


@router.post("/academics/timetable-plans/{plan_id}/publish")
def publish_timetable_plan(plan_id: str, ctx=Depends(auth), s=Depends(db)):
    if ctx["office_n"] != 17 and not is_operational_superadmin(ctx): raise HTTPException(403, "Only the Academic Coordinator may publish an approved timetable")
    dec, _ = gate(s, ctx, "academics", "manage_timetable"); require(dec)
    row = s.get(D.TimetablePlanWorkflow, plan_id)
    if not row or row.status != "Approved": raise HTTPException(409, "Only approved plans can be published")
    if not _offering_in_academic_scope(s, s.get(D.CourseOffering, row.offering_id), ctx): raise HTTPException(404, "Timetable plan not found")
    row.status, row.last_action, row.updated_by, row.updated_at = "Published", "Timetable published", ctx["sub"], datetime.utcnow()
    sessions_generated = _materialize_published_timetable_sessions(s, row)
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "timetable_plan.publish", f"timetable_plan:{row.id}", "Approved", "Published", "Timetable published")
    _notify_timetable_recipients(s, row)
    return {"plan": _timetable_plan_payload(row), "sessions_generated": sessions_generated, "decision": dec.as_dict()}


@router.post("/academics/timetable-plans/{plan_id}/close")
def close_timetable_plan(plan_id: str, ctx=Depends(auth), s=Depends(db)):
    if ctx["office_n"] != 5: raise HTTPException(403, "Only the Vice Principal office may close a timetable")
    dec, _ = gate(s, ctx, "approvals", "approve"); require(dec)
    row = s.get(D.TimetablePlanWorkflow, plan_id)
    if not row or row.status != "Published": raise HTTPException(409, "Only published plans can be closed")
    row.status, row.last_action, row.updated_by, row.updated_at = "Closed", "Timetable closed", ctx["sub"], datetime.utcnow(); s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "timetable_plan.close", f"timetable_plan:{row.id}", "Published", "Closed", "Timetable closed")
    return {"plan": _timetable_plan_payload(row), "decision": dec.as_dict()}


def _session_payload(x, s=None):
    start = getattr(x, "start_time", None)
    end = getattr(x, "end_time", None)
    scheduled_start = getattr(x, "scheduled_start", None)
    scheduled_end = getattr(x, "scheduled_end", None)
    plan = s.query(D.TimetablePlanWorkflow).filter_by(timetable_entry_id=x.timetable_entry_id).first() if s and x.timetable_entry_id else None
    return {
        "id": x.id,
        "timetable_plan_id": getattr(x, "timetable_plan_id", None) or (plan.id if plan else None),
        "timetable_entry_id": getattr(x, "timetable_entry_id", None),
        "offering_id": getattr(x, "offering_id", None) or (plan.offering_id if plan else None),
        "section_id": x.section_id,
        "faculty_id": x.faculty_id,
        "room": x.room or "",
        "session_date": x.session_date.isoformat() if x.session_date else "",
        "start_time": start or (scheduled_start.isoformat() if scheduled_start else ""),
        "end_time": end or (scheduled_end.isoformat() if scheduled_end else ""),
        "scheduled_start": scheduled_start.isoformat() if scheduled_start else None,
        "scheduled_end": scheduled_end.isoformat() if scheduled_end else None,
        "status": x.status,
        "checked_in_at": x.checked_in_at.isoformat() if x.checked_in_at else None,
        "checked_in_by": x.checked_in_by or "",
        "finalized_at": x.finalized_at.isoformat() if x.finalized_at else None,
        "finalized_by": x.finalized_by or "",
        "created_by": getattr(x, "created_by", ""),
        "updated_at": x.updated_at.isoformat() if x.updated_at else "",
    }


@router.get("/academics/class-sessions")
def list_class_sessions(ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "academics", "view")[0]); return {"sessions": [_session_payload(x, s) for x in s.query(D.ClassSession).filter_by(tenant_id=TENANT).order_by(D.ClassSession.session_date.desc()).all()]}


@router.get("/academics/class-sessions/{session_id}")
def get_class_session(session_id: str, ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "academics", "view")[0]); x = s.query(D.ClassSession).get(session_id)
    if not x: raise HTTPException(404, "Class session not found")
    return {"session": _session_payload(x, s)}


@router.post("/academics/class-sessions/generate")
def generate_class_sessions(body: dict, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "academics", "manage_timetable"); require(dec)
    plan = s.query(D.TimetablePlanWorkflow).filter_by(id=body.get("timetable_plan_id"), tenant_id=ctx["tenant_id"], status="Published").first()
    if not plan: raise HTTPException(409, "Only published timetable plans can generate class sessions")
    entry, section = s.get(D.TimetableEntry, plan.timetable_entry_id), s.get(D.Section, plan.section_id)
    if not entry or not section: raise HTTPException(404, "Timetable section not found")
    if not _can_manage_section_for_timetable(s, ctx, section): raise HTTPException(403, "You cannot manage this section")
    try: d = date.fromisoformat(body.get("session_date", ""))
    except ValueError: raise HTTPException(422, "Choose a valid session date")
    if d.weekday() != entry.day_of_week: raise HTTPException(422, "Session date must match the timetable day")
    if (entry.effective_from and d < entry.effective_from) or (entry.effective_to and d > entry.effective_to): raise HTTPException(422, "Session date must be within the timetable effective dates")
    existing = s.query(D.ClassSession).filter_by(timetable_entry_id=entry.id, session_date=d).first()
    if existing: return {"session": _session_payload(existing, s), "decision": dec.as_dict()}
    allocation = active_allocation_for_section(s, section.id, d)
    if not allocation: raise HTTPException(409, "An active faculty allocation is required on the session date")
    x = class_session_for_timetable(s, entry, d, allocation)
    s.commit(); write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "class_session.generate", f"class_session:{x.id}", "", x.status, "Generated from published timetable"); return {"session": _session_payload(x, s), "decision": dec.as_dict()}


@router.post("/academics/class-sessions/{session_id}/transition")
def transition_class_session(session_id: str, body: dict, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "academics", "manage_timetable"); require(dec); x = s.query(D.ClassSession).get(session_id)
    if not x or x.tenant_id != ctx["tenant_id"]: raise HTTPException(404, "Class session not found")
    section = s.get(D.Section, x.section_id)
    if not section or not _can_manage_section_for_timetable(s, ctx, section): raise HTTPException(403, "You cannot manage this session")
    allowed = {"Planned": {"Open", "Cancelled"}, "Open": {"In Progress", "Cancelled"}, "In Progress": {"Completed", "Cancelled"}, "scheduled": {"Open", "Cancelled"}, "Completed": set(), "Cancelled": set()}
    if body.get("status") not in allowed.get(x.status, set()): raise HTTPException(409, "Invalid class session transition")
    previous=x.status; x.status=body["status"]; x.updated_by=ctx["sub"]; x.updated_at=datetime.utcnow(); s.commit(); write_audit(s,ctx["sub"],actor_name(s,ctx),ctx["office_n"],"class_session.status",f"class_session:{x.id}",previous,x.status,"Class session status changed"); return {"session": _session_payload(x, s), "decision": dec.as_dict()}


@router.get("/portal/faculty/class-sessions")
def faculty_class_sessions(ctx=Depends(auth), s=Depends(db)):
    staff = s.query(D.StaffMember).filter_by(user_id=ctx["sub"]).first()
    if not staff: raise HTTPException(403, "Faculty profile not found")
    rows = s.query(D.ClassSession).filter_by(tenant_id=TENANT, faculty_id=staff.id).order_by(D.ClassSession.session_date, D.ClassSession.scheduled_start).all()
    return {"sessions": [_session_payload(x, s) for x in rows]}


@router.post("/portal/faculty/class-sessions/{session_id}/check-in")
def faculty_check_in_session(session_id: str, ctx=Depends(auth), s=Depends(db)):
    staff = s.query(D.StaffMember).filter_by(user_id=ctx["sub"]).first(); x = s.query(D.ClassSession).get(session_id)
    if not staff or not x or x.faculty_id != staff.id: raise HTTPException(403, "This class session is not assigned to you")
    if x.status != "Open": raise HTTPException(409, "Only open sessions can be checked in")
    if s.query(D.ClassSessionCheckIn).filter_by(session_id=x.id).first(): raise HTTPException(409, "Session is already checked in")
    now = datetime.utcnow(); s.add(D.ClassSessionCheckIn(id=uid(), tenant_id=TENANT, session_id=x.id, faculty_id=staff.id, created_by=ctx["sub"])); x.status="In Progress"; x.checked_in_at=now; x.checked_in_by=ctx["sub"]; x.updated_at=now; s.commit(); write_audit(s,ctx["sub"],actor_name(s,ctx),ctx["office_n"],"class_session.check_in",f"class_session:{x.id}","Open","In Progress","Faculty checked in"); return {"session": _session_payload(x, s)}


@router.post("/portal/faculty/class-sessions/{session_id}/complete")
def faculty_complete_session(session_id: str, ctx=Depends(auth), s=Depends(db)):
    staff = s.query(D.StaffMember).filter_by(user_id=ctx["sub"]).first(); x = s.query(D.ClassSession).get(session_id)
    if not staff or not x or x.faculty_id != staff.id: raise HTTPException(403, "This class session is not assigned to you")
    if x.status != "In Progress": raise HTTPException(409, "Only in-progress sessions can be completed")
    now = datetime.utcnow(); x.status="Completed"; x.actual_end=now; x.finalized_at=now; x.finalized_by=ctx["sub"]; x.updated_at=now; s.commit(); write_audit(s,ctx["sub"],actor_name(s,ctx),ctx["office_n"],"class_session.complete",f"class_session:{x.id}","In Progress","Completed","Faculty completed class session"); return {"session": _session_payload(x, s)}


@router.get("/academics/section/{section_id}/assignments")
def section_assignments(section_id: str, ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "academics", "view")[0])
    require_academic_object(s, ctx, _section_or_404(s, section_id), "read", "Section")
    rows = (s.query(D.Assignment)
            .filter(D.Assignment.tenant_id == ctx["tenant_id"], D.Assignment.section_id == section_id)
            .order_by(desc(D.Assignment.due_at), desc(D.Assignment.assigned_at)).all())
    return {"assignments": [{
        "id": row.id,
        "title": row.title,
        "description": row.description,
        "status": row.status,
        "assigned_at": row.assigned_at.isoformat() if row.assigned_at else "",
        "due_at": row.due_at.isoformat() if row.due_at else "",
    } for row in rows]}


class AssignmentIn(BaseModel):
    title: str
    description: str = ""
    due_at: str = ""
    status: str = "published"
    reference_url: str = ""


@router.post("/academics/section/{section_id}/assignments")
def create_assignment(section_id: str, body: AssignmentIn, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "academics", "create_task")
    require(dec)
    section = require_academic_object(s, ctx, _section_or_404(s, section_id), "create", "Section")
    if not _can_manage_section_for_tasks(s, ctx, section):
        raise HTTPException(403, "You cannot create tasks for this section")
    who = actor_name(s, ctx)
    row = D.Assignment(
        id=uid(), tenant_id=TENANT, section_id=section.id,
        title=body.title.strip(), description=body.description.strip(),
        assigned_at=datetime.utcnow(),
        due_at=datetime.fromisoformat(body.due_at) if body.due_at else None,
        status=body.status or "published", reference_url=body.reference_url.strip(),
        created_by=who, updated_by=who,
    )
    s.add(row)
    s.commit()
    write_audit(s, ctx["sub"], who, ctx["office_n"], "assignment.create",
                f"assignment:{row.id}", "", row.status,
                f"Created task '{row.title}' for section {section.section_code}")
    return {"id": row.id, "decision": dec.as_dict()}


@router.put("/academics/assignments/{assignment_id}")
def update_assignment(assignment_id: str, body: AssignmentIn, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "academics", "edit_task")
    require(dec)
    row = s.query(D.Assignment).filter(D.Assignment.tenant_id == ctx["tenant_id"], D.Assignment.id == assignment_id).first()
    if not row:
        raise HTTPException(404, "Assignment not found")
    section = require_academic_object(s, ctx, _section_or_404(s, row.section_id), "edit", "Section")
    if not _can_manage_section_for_tasks(s, ctx, section):
        raise HTTPException(403, "You cannot update tasks for this section")
    prev_state = row.status
    row.title = body.title.strip()
    row.description = body.description.strip()
    row.due_at = datetime.fromisoformat(body.due_at) if body.due_at else None
    row.status = body.status or row.status
    row.reference_url = body.reference_url.strip()
    row.updated_by = actor_name(s, ctx)
    row.updated_at = datetime.utcnow()
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "assignment.update",
                f"assignment:{row.id}", prev_state, row.status,
                f"Updated task '{row.title}'")
    return {"id": row.id, "decision": dec.as_dict()}


class AnnouncementIn(BaseModel):
    title: str
    body: str
    audience: str = "department"
    department_id: str | None = None
    program_id: str | None = None
    section_id: str | None = None
    student_id: str | None = None
    expires_at: str = ""


class DirectMessageIn(BaseModel):
    recipient_id: str
    title: str = Field(min_length=2, max_length=200)
    body: str = Field(min_length=1, max_length=2000)


def _announcement_payload(s, row):
    department = s.get(D.Department, row.department_id) if row.department_id else None
    program = s.get(D.Program, row.program_id) if row.program_id else None
    section = s.get(D.Section, row.section_id) if row.section_id else None
    return {"id": row.id, "title": row.title, "body": row.body, "audience": row.audience,
            "department": department.name if department else "", "program": program.name if program else "",
            "section": section.section_code if section else "", "status": row.status,
            "created_by": row.created_by, "owner_office_n": row.owner_office_n,
            "published_at": row.published_at.isoformat() if row.published_at else "",
            "expires_at": row.expires_at.isoformat() if row.expires_at else "",
            "created_at": row.created_at.isoformat() if row.created_at else "",
            "updated_at": row.updated_at.isoformat() if row.updated_at else ""}


@router.get("/academics/announcements")
def list_academic_announcements(ctx=Depends(auth), s=Depends(db)):
    rows = (s.query(D.Announcement).filter(D.Announcement.tenant_id == TENANT,
                                           D.Announcement.status != "deleted")
            .order_by(desc(D.Announcement.created_at)).all())
    can_manage = is_operational_superadmin(ctx) or "announcements" in modules_for_office(ctx["office_n"])
    return {"announcements": [_announcement_payload(s, row) for row in rows], "can_publish": can_manage,
            "can_delete": can_manage}


@router.delete("/academics/announcements/{announcement_id}")
def delete_announcement(announcement_id: str, ctx=Depends(auth), s=Depends(db)):
    row = s.get(D.Announcement, announcement_id)
    if not row or row.status == "deleted":
        raise HTTPException(404, "Announcement not found")
    if not is_operational_superadmin(ctx) and row.created_by != ctx["sub"]:
        raise HTTPException(403, "You can delete only announcements you created")
    row.status, row.updated_at = "deleted", datetime.utcnow()
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "announcement.delete", f"announcement:{row.id}", "published", "deleted", f"Deleted announcement '{row.title}'")
    return {"ok": True}


@router.get("/messages")
def messages_workspace(ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "messages", "view")[0])
    rows = s.query(Notification).filter(Notification.user_id == ctx["sub"]).order_by(desc(Notification.created_at)).limit(100).all()
    recipients = [{"id": user.id, "name": person.name if person else user.username, "role": user.role}
                  for user, person in s.query(User, Person).outerjoin(Person, Person.id == User.person_id)
                  .filter(User.status == "active", User.id != ctx["sub"]).order_by(Person.name).all()]
    return {"messages": [{"id": row.id, "title": row.title, "body": row.body, "created_at": row.created_at.isoformat() if row.created_at else ""} for row in rows],
            "recipients": recipients,
            "can_send": is_operational_superadmin(ctx) or "messages" in modules_for_office(ctx["office_n"])}


@router.post("/messages")
def send_direct_message(body: DirectMessageIn, ctx=Depends(auth), s=Depends(db)):
    if not is_operational_superadmin(ctx) and "messages" not in modules_for_office(ctx["office_n"]):
        raise HTTPException(403, "Messages are not available for this role")
    recipient = s.get(User, body.recipient_id)
    if not recipient or recipient.status != "active":
        raise HTTPException(404, "Active recipient not found")
    row = Notification(id=uid(), tenant_id=TENANT, user_id=recipient.id, severity="info", title=body.title.strip(), body=body.body.strip())
    s.add(row); s.commit()
    # Keep a sender-side copy so the creator can immediately see that the
    # message was sent and can remove that copy from their own inbox.
    recipient_name = s.get(Person, recipient.person_id)
    s.add(Notification(id=uid(), tenant_id=TENANT, user_id=ctx["sub"], severity="info",
                       title=f"Sent: {body.title.strip()}",
                       body=f"To {recipient_name.name if recipient_name else recipient.username}: {body.body.strip()}"))
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "message.send", f"message:{row.id}", "", "sent", f"Sent message to {recipient.id}: {row.title}")
    return {"message": "Message sent"}


@router.delete("/messages/{message_id}")
def delete_message(message_id: str, ctx=Depends(auth), s=Depends(db)):
    row = s.get(Notification, message_id)
    if not row:
        raise HTTPException(404, "Message not found")
    if row.user_id != ctx["sub"] and not is_operational_superadmin(ctx):
        raise HTTPException(403, "You can delete only your own messages")
    s.delete(row); s.commit()
    return {"ok": True}


@router.post("/academics/announcements")
def create_announcement(body: AnnouncementIn, ctx=Depends(auth), s=Depends(db)):
    if not is_operational_superadmin(ctx) and "announcements" not in modules_for_office(ctx["office_n"]):
        raise HTTPException(403, "Announcements are not available for this role")
    who = actor_name(s, ctx)
    audience = (body.audience or "department").strip().lower()
    row = D.Announcement(
        id=uid(), tenant_id=TENANT, title=body.title.strip(), body=body.body.strip(),
        audience=audience, campus="", department_id=body.department_id, program_id=body.program_id,
        section_id=body.section_id, student_id=body.student_id, published_at=datetime.utcnow(),
        expires_at=datetime.fromisoformat(body.expires_at) if body.expires_at else None,
        status="published", created_by=ctx["sub"], owner_office_n=ctx["office_n"],
    )
    s.add(row)
    s.commit()
    write_audit(s, ctx["sub"], who, ctx["office_n"], "announcement.publish",
                f"announcement:{row.id}", "", row.status,
                f"Published announcement '{row.title}'")
    return {"id": row.id}


# --------------------------------------------------------------------------- #
#  ATTENDANCE
# --------------------------------------------------------------------------- #
@router.get("/attendance/sections")
def attendance_sections(ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "attendance", "view")[0])
    course_map = {c.id: (c.code, c.title) for c in scoped_academic_query(s, D.Course, ctx).all()}
    rows = scoped_academic_query(s, D.Section, ctx).limit(100).all()
    out = []
    for r in rows:
        cc, ct = course_map.get(r.course_id, ("", ""))
        total = s.query(D.AttendanceRecord).filter(D.AttendanceRecord.section_id == r.id).count()
        present = s.query(D.AttendanceRecord).filter(D.AttendanceRecord.section_id == r.id,
                                                     D.AttendanceRecord.present == True).count()
        pct = round(100 * present / total) if total else None
        out.append({"id": r.id, "course_code": cc, "course_title": ct,
                    "section": r.section_code, "schedule": r.schedule,
                    "records": total, "attendance_pct": pct})
    return {"sections": out, "can_mark": can(s, ctx, "attendance", "mark")}


@router.get("/attendance/roster/{section_id}")
def attendance_roster(section_id: str, class_session_id: str = "", ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "attendance", "view")[0])
    require_academic_object(s, ctx, _section_or_404(s, section_id), "read", "Section")
    session = _session_or_404(s, class_session_id) if class_session_id else None
    if session:
        staff = _faculty_or_403(s, ctx)
        if session.section_id != section_id or session.faculty_id != staff.id or not faculty_owns_section(s, staff.id, section_id, session.session_date):
            raise HTTPException(403, "You are not assigned to this class session")
        if not session.checked_in_at:
            raise HTTPException(409, "Check in to this class session before opening its roster")
    enr = s.query(D.Enrollment).filter(D.Enrollment.tenant_id == ctx["tenant_id"], D.Enrollment.section_id == section_id,
                                       D.Enrollment.status == "enrolled").all()
    stu_map = {st.id: st for st in s.query(D.Student).all()}
    out = []
    for e in enr:
        st = stu_map.get(e.student_id)
        if not st:
            continue
        total = s.query(D.AttendanceRecord).filter(D.AttendanceRecord.section_id == section_id,
                                                   D.AttendanceRecord.student_id == st.id).count()
        present = s.query(D.AttendanceRecord).filter(D.AttendanceRecord.section_id == section_id,
                                                     D.AttendanceRecord.student_id == st.id,
                                                     D.AttendanceRecord.present == True).count()
        record = s.query(D.AttendanceRecord).filter(D.AttendanceRecord.class_session_id == session.id, D.AttendanceRecord.student_id == st.id).first() if session else None
        out.append({"student_id": st.id, "roll_no": st.roll_no, "name": st.name,
                    "present": present, "total": total,
                    "pct": round(100 * present / total) if total else None,
                    "attendance_record_id": record.id if record else "",
                    "session_status": record.status if record else ""})
    return {"roster": out, "can_mark": can(s, ctx, "attendance", "mark")}


class MarkAttendanceIn(BaseModel):
    section_id: str
    session_id: str = ""
    class_session_id: str
    present_ids: list[str] = []
    absent_ids: list[str] = []
    statuses: dict[str, str] = {}
    on_date: str = ""
@router.post("/attendance/mark")
def mark_attendance(body: MarkAttendanceIn, ctx=Depends(auth), s=Depends(db)):
    dec, verb = gate(s, ctx, "attendance", "mark")
    require(dec)
    section = require_academic_object(s, ctx, _section_or_404(s, body.section_id), "edit", "Section")
    enrolled_ids = {row.student_id for row in s.query(D.Enrollment).filter(D.Enrollment.tenant_id == ctx["tenant_id"], D.Enrollment.section_id == section.id, D.Enrollment.status == "enrolled").all()}
    if set(body.present_ids).union(body.absent_ids) - enrolled_ids:
        raise HTTPException(403, "Attendance includes a student outside this section")
    d = date.fromisoformat(body.on_date) if body.on_date else date.today()
    session = s.query(D.ClassSession).get(body.session_id) if body.session_id else None
    if body.session_id and (not session or session.section_id != body.section_id or session.status in {"Cancelled", "Completed"} or session.status != "In Progress"): raise HTTPException(409, "Attendance requires a valid in-progress class session for this section")
    if session:
        staff = s.query(D.StaffMember).filter_by(user_id=ctx["sub"]).first()
        if not staff or session.faculty_id != staff.id: raise HTTPException(403, "Only the assigned faculty may mark this session attendance")
    staff = _faculty_or_403(s, ctx)
    session = _session_or_404(s, body.class_session_id)
    if session.section_id != body.section_id:
        raise HTTPException(422, "Class session does not belong to this section")
    if session.faculty_id != staff.id or not faculty_owns_section(s, staff.id, body.section_id, session.session_date):
        raise HTTPException(403, "You are not assigned to this class session")
    if not session.checked_in_at:
        raise HTTPException(409, "Check in to this class session before marking attendance")
    if session.status == "attendance_finalized":
        raise HTTPException(409, "Attendance is finalized; use the correction workflow when it is available")
    if session.status in {"cancelled", "completed"}:
        raise HTTPException(409, "Attendance cannot be recorded for this session")
    d = date.fromisoformat(body.on_date) if body.on_date else session.session_date
    if d != session.session_date:
        raise HTTPException(422, "Attendance date must match the selected class session")
    if not _checkin_window_open(session, datetime.utcnow()):
        raise HTTPException(422, "Attendance marking is outside the allowed session window")
    who = actor_name(s, ctx)
    roster_ids = {row.student_id for row in s.query(D.Enrollment).filter(D.Enrollment.section_id == body.section_id, D.Enrollment.status == "enrolled").all()}
    raw_statuses = dict(body.statuses)
    raw_statuses.update({student_id: "present" for student_id in body.present_ids})
    raw_statuses.update({student_id: "absent" for student_id in body.absent_ids})
    allowed_statuses = {"present", "absent", "late", "excused"}
    if not raw_statuses or not set(raw_statuses).issubset(roster_ids):
        raise HTTPException(422, "Attendance may only be recorded for active students in this section")
    if any(status.lower() not in allowed_statuses for status in raw_statuses.values()):
        raise HTTPException(422, "Attendance status must be Present, Absent, Late or Excused")

    def upsert(student_id: str, status: str):
        row = (
            s.query(D.AttendanceRecord)
            .filter(D.AttendanceRecord.class_session_id == session.id,
                    D.AttendanceRecord.student_id == student_id)
            .first()
        )
        if row and row.finalized_at:
            raise HTTPException(409, "Attendance is finalized; use the correction workflow when it is available")
        if row is None:
            row = D.AttendanceRecord(
                id=uid(),
                tenant_id=TENANT,
                section_id=body.section_id,
                session_id=body.session_id or None,
                student_id=student_id,
                on_date=d,
                class_session_id=session.id,
            )
            s.add(row)
        normalized = status.lower()
        row.present = normalized in {"present", "late", "excused"}
        row.status = normalized
        row.note = ""
        row.marked_by = who
        row.version_no = (row.version_no or 0) + 1 if row.id else 1
        row.updated_at = datetime.utcnow()

    for sid, status in raw_statuses.items():
        upsert(sid, status)
    s.commit()
    n = len(raw_statuses)
    write_audit(s, ctx["sub"], who, ctx["office_n"], "attendance.mark",
                f"section:{body.section_id}", "", "recorded",
                f"Marked {n} students on {d.isoformat()}")
    return {"marked": n, "decision": dec.as_dict()}
# --------------------------------------------------------------------------- #
#  EXAMINATIONS: marks entry + result publication (SoD-separated)
# --------------------------------------------------------------------------- #
def _academic_year_for_datetime(dt_value):
    anchor = dt_value.date() if isinstance(dt_value, datetime) else dt_value
    anchor = anchor or date.today()
    start_year = anchor.year if anchor.month >= 6 else anchor.year - 1
    return f"{start_year}-{str(start_year + 1)[-2:]}"


def _section_semester(s, section):
    course = s.query(D.Course).get(section.course_id) if section and section.course_id else None
    return course.semester if course else None


def _can_view_exam_section(s, ctx, section):
    if is_operational_superadmin(ctx):
        return bool(section and section.tenant_id == ctx.get('tenant_id'))
    if ctx["office_n"] in {4, 5, 6, 16}:
        return True
    staff = _staff_profile(s, ctx)
    if ctx["office_n"] in {10, 17}:
        return bool(staff and staff.dept_id == section.dept_id)
    if ctx["office_n"] in {11, 12, 13, 14}:
        return bool(staff and section.faculty_person_id == staff.id)
    return False


def _can_manage_section_for_exam_timetable(s, ctx, section):
    if ctx["office_n"] in {6, 16}:
        return True
    staff = _staff_profile(s, ctx)
    return bool(ctx["office_n"] in {10, 17} and staff and staff.dept_id == section.dept_id)


def _exam_scoped_sections(s, ctx):
    rows = s.query(D.Section).all()
    return [row for row in rows if _can_view_exam_section(s, ctx, row)]


def _assessment_pct(score: float | None, max_marks: float | None):
    if max_marks in (None, 0):
        return None
    return round((float(score or 0) / float(max_marks)) * 100, 1)


def _weighted_mark_average(mark_pairs):
    usable = [
        (assessment, mark, _assessment_pct(mark.score, assessment.max_marks))
        for assessment, mark in mark_pairs
    ]
    usable = [(assessment, mark, pct) for assessment, mark, pct in usable if pct is not None]
    if not usable:
        return None
    total_weight = sum(float(assessment.weight or 0) for assessment, _, _ in usable)
    if total_weight > 0:
        score = sum(pct * float(assessment.weight or 0) for assessment, _, pct in usable) / total_weight
    else:
        score = sum(pct for _, _, pct in usable) / len(usable)
    return round(score, 2)


def _grade_for_percentage(pct: float | None):
    if pct is None:
        return {"grade": "", "grade_point": None, "outcome": "result_pending"}
    if pct >= 90:
        return {"grade": "O", "grade_point": 10.0, "outcome": "passed"}
    if pct >= 80:
        return {"grade": "A+", "grade_point": 9.0, "outcome": "passed"}
    if pct >= 70:
        return {"grade": "A", "grade_point": 8.0, "outcome": "passed"}
    if pct >= 60:
        return {"grade": "B+", "grade_point": 7.0, "outcome": "passed"}
    if pct >= 55:
        return {"grade": "B", "grade_point": 6.0, "outcome": "passed"}
    if pct >= 50:
        return {"grade": "C", "grade_point": 5.0, "outcome": "passed"}
    return {"grade": "F", "grade_point": 0.0, "outcome": "failed"}


def _recompute_student_cgpa(s, student_id: str):
    rows = (
        s.query(D.StudentSubjectResult)
        .filter(D.StudentSubjectResult.student_id == student_id)
        .order_by(
            D.StudentSubjectResult.subject_code,
            D.StudentSubjectResult.attempt,
            D.StudentSubjectResult.published_at,
            D.StudentSubjectResult.updated_at,
        )
        .all()
    )
    latest = {}
    for row in rows:
        latest[row.subject_code] = row
    credit_rows = [row for row in latest.values() if (row.credits or 0) > 0 and row.grade_point is not None]
    student = s.query(D.Student).get(student_id)
    if not student or not credit_rows:
        return
    total_credits = sum(float(row.credits or 0) for row in credit_rows)
    if total_credits <= 0:
        return
    total_points = sum(float(row.grade_point or 0) * float(row.credits or 0) for row in credit_rows)
    student.cgpa = round(total_points / total_credits, 2)


def _sync_assessment_from_schedule(assessment, body, actor, section):
    if not assessment:
        return
    assessment.section_id = section.id
    assessment.scheduled_at = datetime.fromisoformat(body.start_at) if body.start_at else None
    assessment.end_at = datetime.fromisoformat(body.end_at) if body.end_at else None
    assessment.academic_year = (body.academic_year or assessment.academic_year or _academic_year_for_datetime(assessment.scheduled_at)).strip()
    assessment.updated_by = actor
    assessment.updated_at = datetime.utcnow()
    if body.status == "cancelled":
        assessment.status = "cancelled"
    elif body.status == "rescheduled":
        assessment.status = "rescheduled"


def _write_schedule_history(s, schedule, actor, change_type, previous_state, note=""):
    history = D.ExamScheduleHistory(
        id=uid(),
        tenant_id=TENANT,
        schedule_id=schedule.id,
        assessment_id=schedule.assessment_id,
        change_type=change_type,
        previous_start_at=previous_state.get("start_at"),
        previous_end_at=previous_state.get("end_at"),
        previous_venue=previous_state.get("venue", ""),
        previous_status=previous_state.get("status", ""),
        new_start_at=schedule.start_at,
        new_end_at=schedule.end_at,
        new_venue=schedule.venue or "",
        new_status=schedule.status or "",
        note=note or schedule.note or "",
        created_by=actor,
        created_at=datetime.utcnow(),
    )
    s.add(history)


def _publish_section_subject_results(s, section, result_sheet, actor):
    enrollments = (
        s.query(D.Enrollment)
        .filter(D.Enrollment.section_id == section.id, D.Enrollment.status == "enrolled")
        .all()
    )
    if not enrollments:
        return 0

    assessments = (
        s.query(D.Assessment)
        .filter(
            D.Assessment.section_id == section.id,
            D.Assessment.published == True,
            D.Assessment.status != "draft",
            D.Assessment.status != "cancelled",
        )
        .order_by(D.Assessment.scheduled_at, D.Assessment.id)
        .all()
    )
    assessment_ids = [row.id for row in assessments]
    if not assessment_ids:
        return 0

    marks = (
        s.query(D.Mark)
        .filter(
            D.Mark.assessment_id.in_(assessment_ids),
            D.Mark.status == "published",
            D.Mark.is_valid == True,
        )
        .all()
    )
    marks_by_student = {}
    marks_by_assessment = {row.id: row for row in assessments}
    for mark in marks:
        assessment = marks_by_assessment.get(mark.assessment_id)
        if not assessment:
            continue
        marks_by_student.setdefault(mark.student_id, []).append((assessment, mark))

    course = s.query(D.Course).get(section.course_id) if section.course_id else None
    published = 0
    now = datetime.utcnow()
    academic_year = (result_sheet.academic_year or _academic_year_for_datetime(now)).strip()
    semester = result_sheet.semester or (course.semester if course else None)

    for enrollment in enrollments:
        mark_pairs = marks_by_student.get(enrollment.student_id, [])
        if not mark_pairs:
            continue
        percentage = _weighted_mark_average(mark_pairs)
        grade_meta = _grade_for_percentage(percentage)
        total_score = round(sum(float(mark.score or 0) for _, mark in mark_pairs), 1)
        max_score = round(sum(float(assessment.max_marks or 0) for assessment, _ in mark_pairs), 1)
        previous_attempts = [
            row.attempt or 0
            for row in s.query(D.StudentSubjectResult)
            .filter(
                D.StudentSubjectResult.student_id == enrollment.student_id,
                D.StudentSubjectResult.subject_code == (course.code if course else section.id),
                D.StudentSubjectResult.result_sheet_id != result_sheet.id,
            )
            .all()
        ]
        result_id = f"ssr_{result_sheet.id}_{enrollment.student_id}"
        row = s.query(D.StudentSubjectResult).get(result_id)
        if row is None:
            row = D.StudentSubjectResult(
                id=result_id,
                tenant_id=TENANT,
                student_id=enrollment.student_id,
                attempt=(max(previous_attempts) if previous_attempts else 0) + 1,
            )
            s.add(row)
        row.academic_year = academic_year
        row.semester = semester
        row.subject_code = course.code if course else section.id
        row.subject_title = course.title if course else f"Section {section.section_code}"
        row.outcome = grade_meta["outcome"]
        row.published_at = now
        row.source = "examination"
        row.course_id = course.id if course else None
        row.section_id = section.id
        row.result_sheet_id = result_sheet.id
        row.credits = course.credits if course else 0
        row.grade = grade_meta["grade"]
        row.grade_point = grade_meta["grade_point"]
        row.percentage = percentage
        row.total_score = total_score
        row.max_score = max_score
        row.updated_at = now
        _recompute_student_cgpa(s, enrollment.student_id)
        published += 1
    return published


@router.get("/exams/sections")
def exam_sections(ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "examinations", "view")[0])
    course_map = {c.id: (c.code, c.title) for c in s.query(D.Course).all()}
    rows = _exam_scoped_sections(s, ctx)
    out = []
    for r in rows:
        cc, ct = course_map.get(r.course_id, ("", ""))
        asmts = s.query(D.Assessment).filter(D.Assessment.section_id == r.id).count()
        rs = (s.query(D.ResultSheet)
              .filter(D.ResultSheet.section_id == r.id)
              .order_by(desc(D.ResultSheet.published_at), desc(D.ResultSheet.updated_at))
              .first())
        out.append({"id": r.id, "course_code": cc, "course_title": ct,
                    "section": r.section_code, "assessments": asmts,
                    "result_status": rs.status if rs else "none"})
    return {"sections": out,
            "can_enter_marks": can(s, ctx, "examinations", "enter_marks"),
            "can_publish": can(s, ctx, "examinations", "publish_result"),
            "can_publish_marks": can(s, ctx, "examinations", "publish_marks"),
            "can_manage_timetable": can(s, ctx, "examinations", "manage_timetable")}


@router.get("/exams/assessments/{section_id}")
def exam_assessments(section_id: str, ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "examinations", "view")[0])
    section = require_academic_object(s, ctx, _section_or_404(s, section_id), "read", "Section")
    if not _can_view_exam_section(s, ctx, section):
        raise HTTPException(403, "You cannot view examinations for this section")
    schedule_by_assessment = {}
    for row in (s.query(D.ExamScheduleEntry)
                .filter(D.ExamScheduleEntry.section_id == section_id, D.ExamScheduleEntry.is_active == True)
                .order_by(desc(D.ExamScheduleEntry.version_no), desc(D.ExamScheduleEntry.updated_at))
                .all()):
        if row.assessment_id and row.assessment_id not in schedule_by_assessment:
            schedule_by_assessment[row.assessment_id] = row
    rows = s.query(D.Assessment).filter(D.Assessment.section_id == section_id).order_by(D.Assessment.scheduled_at, D.Assessment.id).all()
    return {"assessments": [{"id": a.id, "name": a.name, "max_marks": a.max_marks,
                             "locked": a.locked, "assessment_type": a.assessment_type,
                             "scheduled_at": a.scheduled_at.isoformat() if a.scheduled_at else "",
                             "end_at": a.end_at.isoformat() if a.end_at else "",
                             "published": a.published, "status": a.status,
                             "published_at": a.published_at.isoformat() if a.published_at else "",
                             "entered": s.query(D.Mark).filter(D.Mark.assessment_id == a.id).count(),
                             "published_marks": s.query(D.Mark).filter(D.Mark.assessment_id == a.id, D.Mark.status == "published").count(),
                             "timetable_status": schedule_by_assessment.get(a.id).status if schedule_by_assessment.get(a.id) else a.status}
                            for a in rows]}


class AssessmentUpsertIn(BaseModel):
    section_id: str
    name: str
    max_marks: float = 100
    assessment_type: str = "quiz"
    scheduled_at: str = ""
    end_at: str = ""
    published: bool = True
    instructions: str = ""
    academic_year: str = ""


@router.post("/exams/assessments")
def create_assessment(body: AssessmentUpsertIn, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "examinations", "create_assessment")
    require(dec)
    section = require_academic_object(s, ctx, _section_or_404(s, body.section_id), "create", "Section")
    if not _can_manage_section_for_assessments(s, ctx, section):
        raise HTTPException(403, "You cannot create assessments for this section")
    who = actor_name(s, ctx)
    row = D.Assessment(
        id=uid(), tenant_id=TENANT, section_id=section.id, name=body.name.strip(),
        max_marks=body.max_marks, weight=1.0, locked=False,
        assessment_type=(body.assessment_type or "quiz").strip().lower(),
        scheduled_at=datetime.fromisoformat(body.scheduled_at) if body.scheduled_at else None,
        end_at=datetime.fromisoformat(body.end_at) if body.end_at else None,
        published=body.published, instructions=body.instructions.strip(),
        status="published" if body.published else "draft",
        academic_year=(body.academic_year or _academic_year_for_datetime(datetime.fromisoformat(body.scheduled_at)) if body.scheduled_at else _academic_year_for_datetime(datetime.utcnow())).strip(),
        created_by=who,
        updated_by=who,
        created_at=datetime.utcnow(),
        updated_at=datetime.utcnow(),
        published_at=datetime.utcnow() if body.published else None,
        published_by=who if body.published else "",
    )
    s.add(row)
    s.commit()
    write_audit(s, ctx["sub"], who, ctx["office_n"], "assessment.create",
                f"assessment:{row.id}", "", row.status,
                f"Created assessment '{row.name}' for section {section.section_code}")
    return {"id": row.id, "decision": dec.as_dict()}


@router.put("/exams/assessments/{assessment_id}")
def update_assessment(assessment_id: str, body: AssessmentUpsertIn, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "examinations", "edit_assessment")
    require(dec)
    row = s.query(D.Assessment).get(assessment_id)
    if not row:
        raise HTTPException(404, "Assessment not found")
    section = _section_or_404(s, row.section_id)
    if not _can_manage_section_for_assessments(s, ctx, section):
        raise HTTPException(403, "You cannot update assessments for this section")
    prev_state = row.status
    row.name = body.name.strip()
    row.max_marks = body.max_marks
    row.assessment_type = (body.assessment_type or row.assessment_type or "quiz").strip().lower()
    row.scheduled_at = datetime.fromisoformat(body.scheduled_at) if body.scheduled_at else None
    row.end_at = datetime.fromisoformat(body.end_at) if body.end_at else None
    row.published = body.published
    row.instructions = body.instructions.strip()
    row.status = "published" if body.published else "draft"
    row.academic_year = (body.academic_year or row.academic_year or _academic_year_for_datetime(row.scheduled_at or datetime.utcnow())).strip()
    row.updated_by = actor_name(s, ctx)
    row.updated_at = datetime.utcnow()
    if body.published and not row.published_at:
        row.published_at = datetime.utcnow()
        row.published_by = actor_name(s, ctx)
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "assessment.create",
                f"assessment:{row.id}", prev_state, row.status,
                f"Updated assessment '{row.name}'")
    return {"id": row.id, "decision": dec.as_dict()}


class EnterMarksIn(BaseModel):
    assessment_id: str
    marks: dict  # {student_id: score}
MARKS_EDITABLE_STATES = {"draft", "returned"}

@router.post("/exams/marks")
def enter_marks(body: EnterMarksIn, ctx=Depends(auth), s=Depends(db)):
    dec, verb = gate(s, ctx, "examinations", "enter_marks")
    require(dec)
    a = s.query(D.Assessment).get(body.assessment_id)
    if not a:
        raise HTTPException(400, "Unknown assessment")
    section = _section_or_404(s, a.section_id)
    if not _can_manage_section_for_assessments(s, ctx, section):
        raise HTTPException(403, "You cannot enter marks for this section")
    if a.locked:
        raise HTTPException(409, "Assessment is locked; marks cannot be changed")
    if (a.marks_state or "draft") not in MARKS_EDITABLE_STATES:
        raise HTTPException(409, "Marks are submitted for review and cannot be edited")
    who = actor_name(s, ctx)
    valid_student_ids = {
        row.student_id
        for row in s.query(D.Enrollment)
        .filter(D.Enrollment.section_id == section.id, D.Enrollment.status == "enrolled")
        .all()
    }
    for stu_id, score in body.marks.items():
        if stu_id not in valid_student_ids:
            raise HTTPException(400, "Marks can be entered only for students enrolled in this section")
        try:
            score = float(score)
        except (TypeError, ValueError):
            raise HTTPException(422, "Marks must be numeric")
        if score < 0 or score > a.max_marks:
            raise HTTPException(422, f"Marks must be between 0 and {a.max_marks}")
        existing = s.query(D.Mark).filter(D.Mark.assessment_id == a.id,
                                          D.Mark.student_id == stu_id).first()
        if existing:
            existing.score = score
            existing.status = "draft"
            existing.updated_at = datetime.utcnow()
        else:
            s.add(D.Mark(id=uid(), tenant_id=TENANT, assessment_id=a.id,
                          student_id=stu_id, score=score, entered_by=who,
                         status="draft", updated_at=datetime.utcnow()))
    s.commit()
    write_audit(s, ctx["sub"], who, ctx["office_n"], "marks.enter",
                f"assessment:{a.id}", "", "entered", f"Entered {len(body.marks)} marks for {a.name}")
    total_entered = s.query(D.Mark).filter(D.Mark.assessment_id == a.id).count()
    return {"assessment_id": a.id, "entered": len(body.marks), "total_entered": total_entered,
            "decision": dec.as_dict()}
class PublishMarksIn(BaseModel):
    assessment_id: str


@router.post("/exams/marks/publish")
def publish_marks(body: PublishMarksIn, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "examinations", "publish_marks")
    require(dec)
    assessment = s.query(D.Assessment).get(body.assessment_id)
    if not assessment:
        raise HTTPException(404, "Assessment not found")
    section = _section_or_404(s, assessment.section_id)
    if not _can_manage_section_for_assessments(s, ctx, section):
        raise HTTPException(403, "You cannot publish marks for this section")
    who = actor_name(s, ctx)
    now = datetime.utcnow()
    rows = s.query(D.Mark).filter(D.Mark.assessment_id == assessment.id, D.Mark.is_valid == True).all()
    for row in rows:
        row.status = "published"
        row.published_at = now
        row.published_by = who
        row.updated_at = now
    assessment.published = True
    assessment.status = "published" if assessment.status != "cancelled" else assessment.status
    assessment.published_at = assessment.published_at or now
    assessment.published_by = assessment.published_by or who
    assessment.updated_at = now
    assessment.updated_by = who
    s.commit()
    write_audit(
        s, ctx["sub"], who, ctx["office_n"], "marks.publish",
        f"assessment:{assessment.id}", "draft", "published",
        f"Published {len(rows)} marks for {assessment.name}",
    )
    return {"published": len(rows), "decision": dec.as_dict()}


class PublishResultIn(BaseModel):
    section_id: str


def _auto_rollover_after_results(s, academic_year: str, semester: int | None, actor_id: str, actor_name_value: str):
    """Automatically progress a student only after every enrolled subject result is published.

    This is deliberately per-student and idempotent: publishing one course cannot
    move a student until all of that semester's enrolled courses have outcomes.
    """
    if not semester:
        return 0
    policy = s.query(D.AcademicProgressionPolicy).filter(D.AcademicProgressionPolicy.tenant_id == TENANT).first()
    if not policy:
        policy = D.AcademicProgressionPolicy(id=uid(), tenant_id=TENANT)
        s.add(policy); s.flush()
    target_semester = semester + 1
    target_year = s.query(D.AcademicYear).filter(D.AcademicYear.name == academic_year, D.AcademicYear.is_active == True).first()
    if not target_year or not s.query(D.Semester).filter(D.Semester.academic_year_id == target_year.id, D.Semester.sequence == target_semester, D.Semester.is_active == True).first():
        return 0
    row = (s.query(D.AcademicRollover).filter_by(source_academic_year=academic_year, source_semester=semester,
        target_academic_year=academic_year, target_semester=target_semester, status="completed").first())
    if not row:
        row = D.AcademicRollover(id=uid(), tenant_id=TENANT, source_academic_year=academic_year,
            source_semester=semester, target_academic_year=academic_year, target_semester=target_semester,
            status="completed", created_by=actor_id, approved_by=actor_id, executed_by=actor_id,
            approved_at=datetime.utcnow(), executed_at=datetime.utcnow(), remarks="Automatic rollover after final result publication")
        s.add(row); s.flush()
    progressed = 0
    for student in s.query(D.Student).filter(D.Student.status == "active", D.Student.semester == semester).all():
        enrolled = (s.query(D.Enrollment).join(D.Section, D.Enrollment.section_id == D.Section.id)
                    .join(D.Course, D.Section.course_id == D.Course.id)
                    .filter(D.Enrollment.student_id == student.id, D.Enrollment.status == "enrolled", D.Course.semester == semester).all())
        if not enrolled:
            continue
        section_ids = {enrollment.section_id for enrollment in enrolled}
        results = s.query(D.StudentSubjectResult).filter(D.StudentSubjectResult.student_id == student.id,
            D.StudentSubjectResult.academic_year == academic_year, D.StudentSubjectResult.semester == semester,
            D.StudentSubjectResult.section_id.in_(section_ids)).all()
        if len({result.section_id for result in results}) != len(section_ids):
            continue
        history = s.query(D.StudentAcademicHistory).filter_by(rollover_id=row.id, student_id=student.id).first()
        if history:
            continue
        backlog_count = sum(1 for result in results if result.outcome == "failed")
        attendance_rows = s.query(D.AttendanceRecord).filter(D.AttendanceRecord.student_id == student.id, D.AttendanceRecord.section_id.in_(section_ids)).all()
        attendance_pct = (100 * sum(1 for record in attendance_rows if record.present) / len(attendance_rows)) if attendance_rows else None
        outstanding = float(s.query(func.coalesce(func.sum(D.FeeInvoice.amount - D.FeeInvoice.paid), 0)).filter(D.FeeInvoice.student_id == student.id).scalar() or 0)
        active_discipline = s.query(D.Complaint).filter(D.Complaint.student_id == student.id, D.Complaint.kind == "Discipline", D.Complaint.status != "resolved", D.Complaint.severity == "high").first()
        eligible = (backlog_count <= policy.max_backlogs and
                    (attendance_pct is None or attendance_pct >= policy.minimum_attendance_pct) and
                    not active_discipline and
                    not (policy.fee_policy == "block" and outstanding > 0))
        decision = "promoted" if eligible else ("hold" if active_discipline or (attendance_pct is not None and attendance_pct < policy.minimum_attendance_pct) or (policy.fee_policy == "block" and outstanding > 0) else "repeating")
        s.add(D.StudentAcademicHistory(id=uid(), tenant_id=TENANT, student_id=student.id, rollover_id=row.id,
            source_academic_year=academic_year, source_semester=semester, target_academic_year=academic_year,
            target_semester=target_semester, decision=decision))
        s.add(D.AcademicRolloverDecision(id=uid(), rollover_id=row.id, student_id=student.id,
            decision=decision, academic_status="ELIGIBLE" if eligible else "NOT_ELIGIBLE", finance_status="DUE_EXISTS" if outstanding > 0 else "CLEAR", outstanding_amount=outstanding, carry_forward_amount=outstanding if eligible and outstanding > 0 else 0))
        if eligible:
            student.semester = target_semester
            notify(s, student.user_id, "Academic progression complete", f"You have been progressed to Semester {target_semester} after published results.", "info")
            progressed += 1
    return progressed


class ProgressionPolicyIn(BaseModel):
    # Every policy update must be explicit; defaults here could overwrite a
    # configured policy when a malformed client sends an empty object.
    max_backlogs: int = Field(..., ge=0, le=20)
    minimum_attendance_pct: float = Field(..., ge=0, le=100)
    fee_policy: str


def _progression_policy_payload(s):
    row = s.query(D.AcademicProgressionPolicy).filter(D.AcademicProgressionPolicy.tenant_id == TENANT).first()
    if not row:
        row = D.AcademicProgressionPolicy(id=uid(), tenant_id=TENANT); s.add(row); s.commit()
    return {"max_backlogs": row.max_backlogs, "minimum_attendance_pct": row.minimum_attendance_pct,
            "fee_policy": row.fee_policy, "discipline_policy": row.discipline_policy}


@router.get("/academic-rollover/policy")
def get_progression_policy(ctx=Depends(auth), s=Depends(db)):
    if ctx["office_n"] not in {4, 6, 10, 17}: raise HTTPException(403, "Academic leadership may view progression policy")
    return _progression_policy_payload(s)


@router.put("/academic-rollover/policy")
def update_progression_policy(body: ProgressionPolicyIn, ctx=Depends(auth), s=Depends(db)):
    if ctx["office_n"] not in {4, 6, 10, 17}: raise HTTPException(403, "Academic leadership may update progression policy")
    if body.fee_policy not in {"carry_forward", "block"}: raise HTTPException(422, "Fee policy must be carry_forward or block")
    _progression_policy_payload(s)
    row = s.query(D.AcademicProgressionPolicy).filter(D.AcademicProgressionPolicy.tenant_id == TENANT).first()
    row.max_backlogs, row.minimum_attendance_pct, row.fee_policy = body.max_backlogs, body.minimum_attendance_pct, body.fee_policy
    row.updated_by, row.updated_at = ctx["sub"], datetime.utcnow(); s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "academic.progression_policy", "progression_policy", "", "updated", "Automatic progression policy updated")
    return _progression_policy_payload(s)


@router.post("/exams/publish")
def publish_result(body: PublishResultIn, ctx=Depends(auth), s=Depends(db)):
    # Result publication is a distinct authority from marks entry (SoD invariant).
    dec, verb = gate(s, ctx, "examinations", "publish_result")
    require(dec)
    who = actor_name(s, ctx)
    section = require_academic_object(s, ctx, _section_or_404(s, body.section_id), "edit", "Section")
    rs = (s.query(D.ResultSheet)
          .filter(D.ResultSheet.section_id == body.section_id)
          .order_by(desc(D.ResultSheet.published_at), desc(D.ResultSheet.updated_at))
          .first())
    if not rs:
        rs = D.ResultSheet(id=uid(), tenant_id=TENANT, section_id=body.section_id,
                           term="2025-Odd")
        s.add(rs)
    course = s.query(D.Course).get(section.course_id) if section.course_id else None
    rs.academic_year = rs.academic_year or _academic_year_for_datetime(datetime.utcnow())
    rs.semester = rs.semester or (course.semester if course else None)
    rs.status = "published"
    rs.published_by = who
    rs.published_at = datetime.utcnow()
    rs.updated_at = datetime.utcnow()
    section_assessment_ids = [row[0] for row in s.query(D.Assessment.id).filter(D.Assessment.section_id == section.id).all()]
    if section_assessment_ids:
        marks = s.query(D.Mark).filter(D.Mark.assessment_id.in_(section_assessment_ids), D.Mark.is_valid == True).all()
        for mark in marks:
            if mark.status != "published":
                mark.status = "published"
                mark.published_at = rs.published_at
                mark.published_by = who
                mark.updated_at = rs.published_at
    published_rows = _publish_section_subject_results(s, section, rs, who)
    # Result publication is evidence for progression, not progression itself.
    # F046 reserves confirmation to the Academic Coordinator and review of
    # exceptions to the academic workflow; publishing one section must never
    # silently mutate a student's semester.
    auto_progressed = 0
    s.commit()
    write_audit(s, ctx["sub"], who, ctx["office_n"], "result.publish",
                f"section:{body.section_id}", "moderated", "published",
                "Result published")
    return {"status": "published", "published_results": published_rows, "automatically_progressed": auto_progressed, "decision": dec.as_dict()}


class ExamTimetableUpsertIn(BaseModel):
    section_id: str
    assessment_id: str = ""
    academic_year: str = ""
    semester: int | None = None
    exam_type: str = "exam"
    start_at: str = ""
    end_at: str = ""
    venue: str = ""
    mode: str = "Offline"
    status: str = "scheduled"
    note: str = ""


@router.get("/exams/timetable/{section_id}")
def exam_timetable(section_id: str, ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "examinations", "view")[0])
    section = _section_or_404(s, section_id)
    if not _can_view_exam_section(s, ctx, section):
        raise HTTPException(403, "You cannot view timetable for this section")
    course = s.query(D.Course).get(section.course_id) if section.course_id else None
    rows = (
        s.query(D.ExamScheduleEntry)
        .filter(D.ExamScheduleEntry.section_id == section_id)
        .order_by(desc(D.ExamScheduleEntry.is_active), desc(D.ExamScheduleEntry.version_no), D.ExamScheduleEntry.start_at)
        .all()
    )
    return {
        "entries": [
            {
                "id": row.id,
                "section_id": row.section_id,
                "assessment_id": row.assessment_id,
                "course_code": course.code if course else "",
                "course_title": course.title if course else "",
                "academic_year": row.academic_year,
                "semester": row.semester,
                "exam_type": row.exam_type,
                "start_at": row.start_at.isoformat() if row.start_at else "",
                "end_at": row.end_at.isoformat() if row.end_at else "",
                "venue": row.venue,
                "mode": row.mode,
                "status": row.status,
                "version_no": row.version_no,
                "is_active": row.is_active,
                "note": row.note or "",
            }
            for row in rows
        ],
        "can_manage_timetable": can(s, ctx, "examinations", "manage_timetable"),
    }


@router.post("/exams/timetable")
def create_exam_timetable(body: ExamTimetableUpsertIn, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "examinations", "manage_timetable")
    require(dec)
    section = _section_or_404(s, body.section_id)
    if not _can_manage_section_for_exam_timetable(s, ctx, section):
        raise HTTPException(403, "You cannot manage exam timetable for this section")
    assessment = None
    if body.assessment_id:
        assessment = s.query(D.Assessment).get(body.assessment_id)
        if not assessment or assessment.section_id != section.id:
            raise HTTPException(400, "Assessment does not belong to this section")
    who = actor_name(s, ctx)
    row = D.ExamScheduleEntry(
        id=uid(),
        tenant_id=TENANT,
        assessment_id=assessment.id if assessment else None,
        section_id=section.id,
        academic_year=(body.academic_year or _academic_year_for_datetime(datetime.fromisoformat(body.start_at)) if body.start_at else _academic_year_for_datetime(datetime.utcnow())).strip(),
        semester=body.semester if body.semester is not None else _section_semester(s, section),
        exam_type=(body.exam_type or (assessment.assessment_type if assessment else "exam") or "exam").strip().lower(),
        start_at=datetime.fromisoformat(body.start_at) if body.start_at else None,
        end_at=datetime.fromisoformat(body.end_at) if body.end_at else None,
        venue=body.venue.strip(),
        mode=(body.mode or "Offline").strip(),
        status=(body.status or "scheduled").strip().lower(),
        version_no=1,
        is_active=True,
        managed_by_office_n=ctx["office_n"],
        note=body.note.strip(),
        created_by=who,
        updated_by=who,
        created_at=datetime.utcnow(),
        updated_at=datetime.utcnow(),
    )
    s.add(row)
    _sync_assessment_from_schedule(assessment, body, who, section)
    s.flush()
    _write_schedule_history(s, row, who, "created", {"start_at": None, "end_at": None, "venue": "", "status": ""}, body.note.strip())
    s.commit()
    write_audit(
        s, ctx["sub"], who, ctx["office_n"], "exam.timetable.create",
        f"exam_schedule:{row.id}", "", row.status,
        f"Created {row.exam_type} timetable entry for section {section.section_code}",
    )
    return {"id": row.id, "decision": dec.as_dict()}


@router.put("/exams/timetable/{schedule_id}")
def update_exam_timetable(schedule_id: str, body: ExamTimetableUpsertIn, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "examinations", "manage_timetable")
    require(dec)
    row = s.query(D.ExamScheduleEntry).get(schedule_id)
    if not row:
        raise HTTPException(404, "Exam timetable entry not found")
    section = _section_or_404(s, row.section_id)
    if not _can_manage_section_for_exam_timetable(s, ctx, section):
        raise HTTPException(403, "You cannot manage exam timetable for this section")
    assessment = s.query(D.Assessment).get(body.assessment_id or row.assessment_id) if (body.assessment_id or row.assessment_id) else None
    if body.assessment_id and (not assessment or assessment.section_id != section.id):
        raise HTTPException(400, "Assessment does not belong to this section")
    who = actor_name(s, ctx)
    previous = {
        "start_at": row.start_at,
        "end_at": row.end_at,
        "venue": row.venue,
        "status": row.status,
    }
    row.assessment_id = assessment.id if assessment else row.assessment_id
    row.academic_year = (body.academic_year or row.academic_year or _academic_year_for_datetime(row.start_at or datetime.utcnow())).strip()
    row.semester = body.semester if body.semester is not None else (row.semester or _section_semester(s, section))
    row.exam_type = (body.exam_type or row.exam_type or "exam").strip().lower()
    row.start_at = datetime.fromisoformat(body.start_at) if body.start_at else row.start_at
    row.end_at = datetime.fromisoformat(body.end_at) if body.end_at else row.end_at
    row.venue = body.venue.strip() or row.venue
    row.mode = (body.mode or row.mode or "Offline").strip()
    row.status = (body.status or row.status or "scheduled").strip().lower()
    row.version_no = int(row.version_no or 1) + 1
    row.is_active = True
    row.managed_by_office_n = ctx["office_n"]
    row.note = body.note.strip() or row.note
    row.updated_by = who
    row.updated_at = datetime.utcnow()
    _sync_assessment_from_schedule(assessment, body, who, section)
    change_type = "rescheduled" if row.status == "rescheduled" else ("cancelled" if row.status == "cancelled" else "updated")
    _write_schedule_history(s, row, who, change_type, previous, body.note.strip())
    s.commit()
    write_audit(
        s, ctx["sub"], who, ctx["office_n"], "exam.timetable.update",
        f"exam_schedule:{row.id}", previous.get("status", ""), row.status,
        f"Updated exam timetable entry for section {section.section_code}",
    )
    return {"id": row.id, "decision": dec.as_dict()}


# --------------------------------------------------------------------------- #
#  FINANCE
# --------------------------------------------------------------------------- #
class RolloverStartIn(BaseModel):
    source_academic_year: str
    source_semester: int
    target_academic_year: str
    target_semester: int


class RolloverDecisionIn(BaseModel):
    student_id: str
    decision: str
    note: str = ""


class RolloverActionIn(BaseModel):
    version_no: int = Field(..., ge=1)
    reason: str = Field("", max_length=2000)


def _rollover_payload(s, row):
    students = {student.id: student for student in s.query(D.Student).all()}
    decisions = s.query(D.AcademicRolloverDecision).filter(D.AcademicRolloverDecision.rollover_id == row.id).all()
    summary = {"total": len(decisions), "eligible": 0, "detained": 0, "on_hold": 0, "exceptions": 0, "outstanding": 0}
    items = []
    for item in decisions:
        summary["outstanding"] += float(item.outstanding_amount or 0)
        if item.decision == "promoted": summary["eligible"] += 1
        elif item.decision in {"detained", "repeating"}: summary["detained"] += 1
        elif item.decision == "hold": summary["on_hold"] += 1
        elif item.decision == "exception": summary["exceptions"] += 1
        student = students.get(item.student_id)
        items.append({"student_id": item.student_id, "roll_no": student.roll_no if student else "",
            "name": student.name if student else "", "decision": item.decision, "note": item.note,
            "academic_status": item.academic_status, "finance_status": item.finance_status,
            "outstanding_amount": item.outstanding_amount, "carry_forward_amount": item.carry_forward_amount})
    return {"id": row.id, "source_academic_year": row.source_academic_year, "source_semester": row.source_semester,
            "target_academic_year": row.target_academic_year, "target_semester": row.target_semester,
            "dept_id": row.dept_id or "", "version_no": row.version_no or 1, "status": row.status,
            "workflow_reason": row.workflow_reason or "", "created_at": row.created_at.isoformat() if row.created_at else "",
            "executed_at": row.executed_at.isoformat() if row.executed_at else "", "summary": summary,
            "has_exceptions": any(item.decision == "exception" for item in decisions), "decisions": items}


ROLLOVER_COORDINATOR = 17
ROLLOVER_HOD = 10
ROLLOVER_DEAN = 6
ROLLOVER_PRINCIPAL = 4
ROLLOVER_FINANCE = 22


def _rollover_scope(row, ctx, s):
    """Keep a departmental rollover inside the Coordinator/HOD's academic scope."""
    if ctx["office_n"] not in {ROLLOVER_COORDINATOR, ROLLOVER_HOD}:
        return
    department_id = actor_department_id(s, ctx)
    if not department_id or row.dept_id != department_id:
        raise HTTPException(403, "This rollover is outside your academic scope")


def _rollover_notice(s, office_n, title, body, severity="action"):
    for user in s.query(User).filter(User.office_n == office_n, User.status == "active").all():
        notify(s, user.id, title, body, severity)


def _rollover_transition(s, ctx, row, target, action, reason=""):
    previous = row.status
    row.status, row.workflow_reason = target, reason.strip()
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], action,
                f"academic_rollover:{row.id}:v{row.version_no}", previous, target, row.workflow_reason)


@router.get("/academic-rollover")
def academic_rollovers(ctx=Depends(auth), s=Depends(db)):
    if ctx["office_n"] not in {4, 6, 10, 17, 22}:
        raise HTTPException(403, "Academic rollover is restricted to academic leadership and Finance")
    rows = s.query(D.AcademicRollover).filter(D.AcademicRollover.tenant_id == ctx["tenant_id"])
    if ctx["office_n"] in {ROLLOVER_COORDINATOR, ROLLOVER_HOD}:
        department_id = actor_department_id(s, ctx)
        rows = rows.filter(D.AcademicRollover.dept_id == department_id) if department_id else rows.filter(false())
    rows = rows.order_by(desc(D.AcademicRollover.created_at)).all()
    years = [row.name for row in s.query(D.AcademicYear).filter(D.AcademicYear.is_active == True).order_by(D.AcademicYear.name).all()]
    return {"rollovers": [_rollover_payload(s, row) for row in rows], "academic_years": years,
            "can_create": ctx["office_n"] == ROLLOVER_COORDINATOR,
            "role": {ROLLOVER_COORDINATOR: "Coordinator", ROLLOVER_HOD: "HOD", ROLLOVER_DEAN: "Dean Academics", ROLLOVER_PRINCIPAL: "Principal", ROLLOVER_FINANCE: "Finance Manager"}.get(ctx["office_n"], ""),
            "finance_ready": [row.id for row in rows if row.status == "Finance Review"]}


@router.get("/academic-rollover/readiness")
def academic_rollover_readiness(
    source_academic_year: str = Query(""), source_semester: int = Query(0),
    target_academic_year: str = Query(""), target_semester: int = Query(0),
    ctx=Depends(auth), s=Depends(db),
):
    """Return actionable preparation guidance without attempting a mutation.

    This prevents ordinary Coordinator choices such as a duplicate term or
    unpublished results from appearing as failed POST requests in the browser.
    The POST endpoint retains the same checks as a concurrency safeguard.
    """
    if ctx["office_n"] != ROLLOVER_COORDINATOR:
        raise HTTPException(403, "Only the Academic Coordinator can assess rollover readiness")
    department_id = actor_department_id(s, ctx)
    if not department_id:
        raise HTTPException(403, "An Academic Coordinator department scope is required")
    source_year, target_year = source_academic_year.strip(), target_academic_year.strip()
    if not source_year or not target_year or source_semester < 1 or target_semester < 1:
        return {"ready": False, "code": "TERM_REQUIRED", "message": "Choose both source and target terms to check readiness.", "student_count": 0, "completed_rollovers": []}
    existing = s.query(D.AcademicRollover).filter_by(
        tenant_id=ctx["tenant_id"], dept_id=department_id,
        source_academic_year=source_year, source_semester=source_semester,
        target_academic_year=target_year, target_semester=target_semester,
    ).first()
    completed = s.query(D.AcademicRollover).filter_by(tenant_id=ctx["tenant_id"], dept_id=department_id).order_by(desc(D.AcademicRollover.created_at)).all()
    completed_rollovers = [{"id": row.id, "source_academic_year": row.source_academic_year,
        "source_semester": row.source_semester, "target_academic_year": row.target_academic_year,
        "target_semester": row.target_semester, "status": row.status}
        for row in completed if row.status == "completed"]
    if existing:
        return {"ready": False, "code": "TRANSITION_EXISTS", "message": "This department transition has already been created. Open its existing progression record instead of creating it again.", "student_count": 0, "existing_rollover": {"id": existing.id, "status": existing.status}, "completed_rollovers": completed_rollovers}
    students = s.query(D.Student).filter(D.Student.tenant_id == ctx["tenant_id"], D.Student.dept_id == department_id,
        D.Student.status == "active", D.Student.semester == source_semester).all()
    if not students:
        return {"ready": False, "code": "NO_STUDENTS", "message": "No active students are currently assigned to the selected source semester.", "student_count": 0, "completed_rollovers": completed_rollovers}
    pending = [student.roll_no or student.id for student in students if not s.query(D.StudentSubjectResult.id).filter(
        D.StudentSubjectResult.tenant_id == ctx["tenant_id"], D.StudentSubjectResult.student_id == student.id,
        D.StudentSubjectResult.academic_year == source_year, D.StudentSubjectResult.semester == source_semester,
        D.StudentSubjectResult.published_at.isnot(None),
    ).first()]
    if pending:
        return {"ready": False, "code": "RESULTS_PENDING", "message": f"Final marks/results must be published for {len(pending)} student(s) before progression can start.", "student_count": len(students), "pending_results": pending[:10], "completed_rollovers": completed_rollovers}
    return {"ready": True, "code": "READY", "message": f"{len(students)} student(s) have published results and are ready for progression review.", "student_count": len(students), "completed_rollovers": completed_rollovers}


@router.post("/academic-rollover")
def start_academic_rollover(body: RolloverStartIn, ctx=Depends(auth), s=Depends(db)):
    if ctx["office_n"] != ROLLOVER_COORDINATOR: raise HTTPException(403, "Only the Academic Coordinator may start a rollover")
    department_id = actor_department_id(s, ctx)
    if not department_id: raise HTTPException(403, "An Academic Coordinator department scope is required")
    if body.target_semester < 1 or body.source_semester < 1 or not body.source_academic_year.strip() or not body.target_academic_year.strip():
        raise HTTPException(422, "A valid source and target academic term is required")
    duplicate = s.query(D.AcademicRollover).filter_by(tenant_id=ctx["tenant_id"], dept_id=department_id,
        source_academic_year=body.source_academic_year.strip(), source_semester=body.source_semester,
        target_academic_year=body.target_academic_year.strip(), target_semester=body.target_semester).first()
    if duplicate: raise HTTPException(409, "A rollover already exists for this department and academic transition")
    students = s.query(D.Student).filter(D.Student.tenant_id == ctx["tenant_id"], D.Student.dept_id == department_id,
        D.Student.status == "active", D.Student.semester == body.source_semester).all()
    if not students: raise HTTPException(409, "No active students found in the selected source semester")
    # A rollover is an end-of-term progression control, never a substitute for
    # result publication.  Fail before a draft exists if any in-scope student
    # has no published result for the selected term.
    pending_results = [student.roll_no or student.id for student in students if not s.query(D.StudentSubjectResult.id).filter(
        D.StudentSubjectResult.tenant_id == ctx["tenant_id"],
        D.StudentSubjectResult.student_id == student.id,
        D.StudentSubjectResult.academic_year == body.source_academic_year.strip(),
        D.StudentSubjectResult.semester == body.source_semester,
        D.StudentSubjectResult.published_at.isnot(None),
    ).first()]
    if pending_results:
        sample = ", ".join(pending_results[:5])
        suffix = "" if len(pending_results) <= 5 else f" and {len(pending_results) - 5} more"
        raise HTTPException(409, f"Final results are not published for {len(pending_results)} student(s): {sample}{suffix}")
    row = D.AcademicRollover(id=uid(), tenant_id=TENANT, source_academic_year=body.source_academic_year.strip(),
        source_semester=body.source_semester, target_academic_year=body.target_academic_year.strip(),
        target_semester=body.target_semester, dept_id=department_id, created_by=ctx["sub"])
    s.add(row); s.flush()
    for student in students:
        outstanding = float(s.query(func.coalesce(func.sum(D.FeeInvoice.amount - D.FeeInvoice.paid), 0)).filter(D.FeeInvoice.student_id == student.id).scalar() or 0)
        academic_status = "RESULTS_PUBLISHED"
        finance_status = "DUE_EXISTS" if outstanding > 0 else "CLEAR"
        s.add(D.AcademicRolloverDecision(id=uid(), rollover_id=row.id, student_id=student.id,
            academic_status=academic_status, finance_status=finance_status, outstanding_amount=outstanding,
            decision="pending"))
    s.commit(); write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "academic.rollover.start", f"rollover:{row.id}", "", "draft", f"{len(students)} students selected")
    return _rollover_payload(s, row)


@router.post("/academic-rollover/{rollover_id}/decision")
def decide_academic_rollover(rollover_id: str, body: RolloverDecisionIn, ctx=Depends(auth), s=Depends(db)):
    if ctx["office_n"] != ROLLOVER_COORDINATOR: raise HTTPException(403, "Only the Academic Coordinator may prepare progression decisions")
    row = s.get(D.AcademicRollover, rollover_id); item = s.query(D.AcademicRolloverDecision).filter_by(rollover_id=rollover_id, student_id=body.student_id).first()
    if not row or not item or row.status != "draft": raise HTTPException(409, "This rollover is not open for review")
    _rollover_scope(row, ctx, s)
    if body.decision not in {"promoted", "detained", "repeating", "hold", "exception"}: raise HTTPException(422, "Choose a valid progression decision")
    if body.decision != "promoted" and not body.note.strip():
        raise HTTPException(422, "A documented reason is required for Hold, Repeating, Detained, or Exception decisions")
    item.decision, item.note = body.decision, body.note.strip(); s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "academic.rollover.decision",
                f"academic_rollover:{row.id}:v{row.version_no}:student:{item.student_id}", "", body.decision, item.note)
    return _rollover_payload(s, row)


@router.post("/academic-rollover/{rollover_id}/submit")
def submit_academic_rollover(rollover_id: str, body: RolloverActionIn, ctx=Depends(auth), s=Depends(db)):
    if ctx["office_n"] != ROLLOVER_COORDINATOR: raise HTTPException(403, "Only the Academic Coordinator may submit rollover")
    row = s.get(D.AcademicRollover, rollover_id)
    if not row or row.status != "draft": raise HTTPException(409, "Rollover is not in draft")
    _rollover_scope(row, ctx, s)
    if body.version_no != row.version_no: raise HTTPException(409, "STALE_ROLLOVER_VERSION")
    pending = s.query(D.AcademicRolloverDecision).filter_by(rollover_id=row.id, decision="pending").count()
    if pending: raise HTTPException(409, f"Review all students before submission ({pending} pending)")
    undocumented = (s.query(D.AcademicRolloverDecision)
                    .filter(D.AcademicRolloverDecision.rollover_id == row.id,
                            D.AcademicRolloverDecision.decision != "promoted",
                            or_(D.AcademicRolloverDecision.note.is_(None), D.AcademicRolloverDecision.note == ""))
                    .count())
    if undocumented:
        raise HTTPException(409, f"Document a reason for each non-promotion decision before submission ({undocumented} remaining)")
    if row.workflow_reason.startswith("Returned"):
        row.version_no += 1
    _rollover_transition(s, ctx, row, "HOD Review", "academic.rollover.submit", body.reason)
    _rollover_notice(s, ROLLOVER_HOD, "Academic rollover awaiting HOD review", f"Rollover {row.id}, version {row.version_no}, requires department review.")
    return _rollover_payload(s, row)


@router.post("/academic-rollover/{rollover_id}/action")
def action_academic_rollover(rollover_id: str, body: RolloverActionIn, action: str = Query(...), ctx=Depends(auth), s=Depends(db)):
    row = s.get(D.AcademicRollover, rollover_id)
    if not row: raise HTTPException(404, "Academic rollover not found")
    if body.version_no != row.version_no: raise HTTPException(409, "STALE_ROLLOVER_VERSION")
    _rollover_scope(row, ctx, s)
    action = action.strip().lower()
    if action == "hod_approve" and ctx["office_n"] == ROLLOVER_HOD and row.status == "HOD Review":
        undocumented = (s.query(D.AcademicRolloverDecision)
                        .filter(D.AcademicRolloverDecision.rollover_id == row.id,
                                D.AcademicRolloverDecision.decision != "promoted",
                                or_(D.AcademicRolloverDecision.note.is_(None), D.AcademicRolloverDecision.note == ""))
                        .count())
        if undocumented:
            raise HTTPException(409, f"This rollover has {undocumented} non-promotion decision(s) without a documented reason; return it to the Coordinator")
        row.hod_reviewed_by = ctx["sub"]
        _rollover_transition(s, ctx, row, "Dean Review", "academic.rollover.hod_approve", body.reason)
        _rollover_notice(s, ROLLOVER_DEAN, "Academic rollover awaiting Dean review", f"Rollover {row.id}, version {row.version_no}, passed HOD review.")
    elif action == "dean_approve" and ctx["office_n"] == ROLLOVER_DEAN and row.status == "Dean Review":
        row.dean_reviewed_by = ctx["sub"]
        target = "Principal Review" if s.query(D.AcademicRolloverDecision).filter_by(rollover_id=row.id, decision="exception").count() else "Finance Review"
        _rollover_transition(s, ctx, row, target, "academic.rollover.dean_approve", body.reason)
        _rollover_notice(s, ROLLOVER_PRINCIPAL if target == "Principal Review" else ROLLOVER_FINANCE,
                         "Academic rollover exception requires Principal review" if target == "Principal Review" else "Academic rollover awaiting Finance check",
                         f"Rollover {row.id}, version {row.version_no}, requires your review.")
    elif action == "principal_approve" and ctx["office_n"] == ROLLOVER_PRINCIPAL and row.status == "Principal Review":
        _rollover_transition(s, ctx, row, "Finance Review", "academic.rollover.principal_approve", body.reason)
        _rollover_notice(s, ROLLOVER_FINANCE, "Academic rollover awaiting Finance check", f"Rollover {row.id}, version {row.version_no}, includes approved exception(s).")
    elif action == "finance_confirm" and ctx["office_n"] == ROLLOVER_FINANCE and row.status == "Finance Review":
        row.finance_reviewed_by = ctx["sub"]
        _rollover_transition(s, ctx, row, "Ready to Execute", "academic.rollover.finance_confirm", body.reason)
        _rollover_notice(s, ROLLOVER_COORDINATOR, "Academic rollover ready to execute", f"Rollover {row.id}, version {row.version_no}, passed all required reviews.")
    elif action == "return" and ctx["office_n"] in {ROLLOVER_HOD, ROLLOVER_DEAN, ROLLOVER_PRINCIPAL, ROLLOVER_FINANCE} and row.status in {"HOD Review", "Dean Review", "Principal Review", "Finance Review"}:
        if not body.reason.strip(): raise HTTPException(422, "A return reason is required")
        _rollover_transition(s, ctx, row, "draft", f"academic.rollover.{ctx['office_n']}_return", f"Returned: {body.reason.strip()}")
        _rollover_notice(s, ROLLOVER_COORDINATOR, "Academic rollover returned for correction", f"Rollover {row.id}, version {row.version_no}: {body.reason.strip()}", "warning")
    else:
        raise HTTPException(403, "This role cannot perform that rollover action in the current state")
    return _rollover_payload(s, row)


@router.post("/academic-rollover/{rollover_id}/execute")
def execute_academic_rollover(rollover_id: str, body: RolloverActionIn, ctx=Depends(auth), s=Depends(db)):
    if ctx["office_n"] != ROLLOVER_COORDINATOR: raise HTTPException(403, "Only the Academic Coordinator may execute an approved rollover")
    row = s.get(D.AcademicRollover, rollover_id)
    if not row or row.status != "Ready to Execute": raise HTTPException(409, "Rollover must complete HOD, Dean, exception and Finance reviews before execution")
    _rollover_scope(row, ctx, s)
    if body.version_no != row.version_no: raise HTTPException(409, "STALE_ROLLOVER_VERSION")
    target_year = s.query(D.AcademicYear).filter(D.AcademicYear.name == row.target_academic_year, D.AcademicYear.is_active == True).first()
    if not target_year: raise HTTPException(409, "NEXT_ACADEMIC_YEAR_NOT_ACTIVE")
    target_semester = s.query(D.Semester).filter(D.Semester.academic_year_id == target_year.id, D.Semester.sequence == row.target_semester, D.Semester.is_active == True).first()
    if not target_semester: raise HTTPException(409, "NEXT_SEMESTER_NOT_CONFIGURED")
    decisions = s.query(D.AcademicRolloverDecision).filter_by(rollover_id=row.id).all()
    promoted = [item for item in decisions if item.decision == "promoted"]
    for item in decisions:
        student = s.get(D.Student, item.student_id)
        if not student or student.status != "active": continue
        history = s.query(D.StudentAcademicHistory).filter_by(rollover_id=row.id, student_id=student.id).first()
        if not history:
            s.add(D.StudentAcademicHistory(id=uid(), tenant_id=TENANT, student_id=student.id, rollover_id=row.id,
                source_academic_year=row.source_academic_year, source_semester=row.source_semester,
                target_academic_year=row.target_academic_year if item.decision == "promoted" else row.source_academic_year,
                target_semester=row.target_semester if item.decision == "promoted" else row.source_semester,
                decision=item.decision))
        if item.decision == "promoted":
            student.semester = row.target_semester
            item.carry_forward_amount = item.outstanding_amount
        item.processed_at = datetime.utcnow()
    row.status, row.executed_by, row.executed_at = "completed", ctx["sub"], datetime.utcnow()
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "academic.rollover.execute", f"academic_rollover:{row.id}:v{row.version_no}", "Ready to Execute", "completed", f"Processed {len(promoted)} promoted students")
    for item in s.query(D.AcademicRolloverDecision).filter_by(rollover_id=row.id).all():
        student = s.get(D.Student, item.student_id)
        if student and student.user_id:
            notify(s, student.user_id, "Academic progression processed", f"Your progression decision for Semester {row.source_semester} is {item.decision}.", "info")
    return _rollover_payload(s, row)

def _format_fee_category(value: str | None):
    if not value:
        return "Uncategorised"
    return value.replace("_", " ").strip().title()


def _invoice_fee_category_details(s, invoice):
    lines = []
    if invoice and invoice.fee_structure_id:
        lines = s.query(D.FeeStructureLine).filter(D.FeeStructureLine.fee_structure_id == invoice.fee_structure_id).all()

    categories = {}
    for line in lines:
        head = s.get(D.FeeHead, line.fee_head_id)
        if not head:
            continue
        category = _format_fee_category(head.category)
        if category not in categories:
            categories[category] = {"fee_category_id": None, "fee_category": category,
                                    "assigned": 0.0, "paid": 0.0, "balance": 0.0}
        categories[category]["assigned"] += float(line.amount or 0)

    if not categories:
        summary = [{"fee_category_id": None, "fee_category": "Uncategorised",
                    "assigned": float(invoice.amount or 0), "paid": float(invoice.paid or 0),
                    "balance": float((invoice.amount or 0) - (invoice.paid or 0))}]
        return {"fee_category_id": None, "fee_category": "Uncategorised", "categories": summary}

    summaries = []
    for category in categories:
        assigned = round(categories[category]["assigned"], 2)
        paid = round(min(float(invoice.paid or 0), assigned), 2)
        balance = round(max(assigned - paid, 0), 2)
        summaries.append({"fee_category_id": None, "fee_category": category,
                          "assigned": assigned, "paid": paid, "balance": balance})

    summaries.sort(key=lambda x: x["fee_category"])
    primary = summaries[0]["fee_category"] if len(summaries) == 1 else "Mixed"
    return {"fee_category_id": None, "fee_category": primary, "categories": summaries}


def _invoice_fee_category_details_batch(s, invoices):
    """Build fee-category summaries for a page without per-invoice queries."""
    by_structure = {}
    structure_ids = {invoice.fee_structure_id for invoice in invoices if invoice.fee_structure_id}
    if structure_ids:
        rows = (s.query(D.FeeStructureLine, D.FeeHead)
                .join(D.FeeHead, D.FeeHead.id == D.FeeStructureLine.fee_head_id)
                .filter(D.FeeStructureLine.fee_structure_id.in_(structure_ids)).all())
        for line, head in rows:
            by_structure.setdefault(line.fee_structure_id, []).append((line, head))
    details = {}
    for invoice in invoices:
        categories = {}
        for line, head in by_structure.get(invoice.fee_structure_id, []):
            category = _format_fee_category(head.category)
            categories[category] = categories.get(category, 0.0) + float(line.amount or 0)
        if not categories:
            details[invoice.id] = {"fee_category_id": None, "fee_category": "Uncategorised", "categories": [{
                "fee_category_id": None, "fee_category": "Uncategorised", "assigned": float(invoice.amount or 0),
                "paid": float(invoice.paid or 0), "balance": float((invoice.amount or 0) - (invoice.paid or 0)),
            }]}
            continue
        summaries = []
        remaining_paid = float(invoice.paid or 0)
        for category in sorted(categories):
            assigned = round(categories[category], 2)
            paid = round(min(remaining_paid, assigned), 2)
            remaining_paid = max(remaining_paid - paid, 0)
            summaries.append({"fee_category_id": None, "fee_category": category, "assigned": assigned,
                              "paid": paid, "balance": round(max(assigned - paid, 0), 2)})
        details[invoice.id] = {"fee_category_id": None,
                               "fee_category": summaries[0]["fee_category"] if len(summaries) == 1 else "Mixed",
                               "categories": summaries}
    return details


@router.get("/finance/invoices")
def list_invoices(ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "finance", "view")[0])
    students = _student_scope(s.query(D.Student), ctx).with_entities(D.Student.id, D.Student.roll_no, D.Student.name).all()
    student_ids = [st.id for st in students]
    stu_map = {st.id: (st.roll_no, st.name) for st in students}
    rows = (s.query(D.FeeInvoice).filter(D.FeeInvoice.tenant_id == ctx["tenant_id"],
            D.FeeInvoice.student_id.in_(student_ids)).limit(300).all() if student_ids else [])
    invoice_details_by_id = _invoice_fee_category_details_batch(s, rows)
    condonations = {row.invoice_id: row for row in s.query(D.AttendanceCondonationRequest).filter(
        D.AttendanceCondonationRequest.tenant_id == ctx["tenant_id"],
        D.AttendanceCondonationRequest.invoice_id.in_([r.id for r in rows]),
    ).all()} if rows else {}
    workflow_ids = {row.workflow_id for row in condonations.values() if row.workflow_id}
    workflows = {row.id: row for row in s.query(WorkflowInstance).filter(WorkflowInstance.id.in_(workflow_ids)).all()} if workflow_ids else {}
    out = []
    category_buckets = {}
    for r in rows:
        roll, name = stu_map.get(r.student_id, ("", ""))
        invoice_details = invoice_details_by_id[r.id]
        condonation = condonations.get(r.id) if r.invoice_type == "condonation" else None
        workflow = workflows.get(condonation.workflow_id) if condonation else None
        row = {"id": r.id, "roll_no": roll, "name": name, "term": r.term,
               "amount": r.amount, "paid": r.paid, "balance": r.amount - r.paid,
               "status": r.status, "fee_category_id": invoice_details["fee_category_id"],
               "fee_category": invoice_details["fee_category"], "categories": invoice_details["categories"],
               "invoice_type": r.invoice_type,
               "accounts_settlement_required": bool(condonation),
               "workflow_id": workflow.id if workflow else None,
               "workflow_version_no": workflow.version_no if workflow else None}
        out.append(row)
        for category in invoice_details["categories"]:
            key = category["fee_category"]
            bucket = category_buckets.setdefault(key, {"fee_category_id": None, "fee_category": key,
                                                      "assigned": 0.0, "paid": 0.0, "balance": 0.0})
            bucket["assigned"] += category["assigned"]
            bucket["paid"] += category["paid"]
            bucket["balance"] += category["balance"]

    totals = (s.query(func.coalesce(func.sum(D.FeeInvoice.amount), 0),
                      func.coalesce(func.sum(D.FeeInvoice.paid), 0),
                      func.coalesce(func.sum(D.FeeInvoice.amount - D.FeeInvoice.paid), 0))
              .filter(D.FeeInvoice.tenant_id == ctx["tenant_id"], D.FeeInvoice.student_id.in_(student_ids)).one()) if student_ids else (0, 0, 0)
    summary = {"total_billed": totals[0] or 0, "total_collected": totals[1] or 0, "outstanding": totals[2] or 0}
    payments = s.query(D.Payment).filter(D.Payment.student_id.in_(student_ids)).order_by(desc(D.Payment.at)).limit(300).all() if student_ids else []
    payment_rows = []
    invoice_by_id = {invoice.id: invoice for invoice in rows}
    missing_invoice_ids = {payment.invoice_id for payment in payments if payment.invoice_id and payment.invoice_id not in invoice_by_id}
    if missing_invoice_ids:
        invoice_by_id.update({invoice.id: invoice for invoice in s.query(D.FeeInvoice).filter(D.FeeInvoice.id.in_(missing_invoice_ids)).all()})
        invoice_details_by_id.update(_invoice_fee_category_details_batch(s, list(invoice_by_id.values())))
    for payment in payments:
        roll, name = stu_map.get(payment.student_id, ("", ""))
        invoice_details = invoice_details_by_id.get(payment.invoice_id, {"fee_category_id": None, "fee_category": "Uncategorised", "categories": []})
        payment_rows.append({"id": payment.id, "invoice_id": payment.invoice_id, "roll_no": roll,
                             "name": name, "amount": payment.amount, "method": payment.method,
                             "reference": payment.reference, "status": payment.status or "success",
                             "fee_category_id": invoice_details["fee_category_id"],
                             "fee_category": invoice_details["fee_category"],
                             "at": payment.at.isoformat() if payment.at else ""})
    return {"invoices": out, "payments": payment_rows, "summary": summary,
            "categories": sorted(category_buckets.values(), key=lambda x: x["fee_category"]),
            "can_record": False if ctx.get("office_n") == 3 else can(s, ctx, "finance", "record_payment"),
            "can_waive": False if ctx.get("office_n") == 3 else can(s, ctx, "finance", "waive")}


@router.get("/finance/budget")
def list_budget(ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "finance", "view")[0])
    rows = s.query(D.BudgetLine).filter(D.BudgetLine.tenant_id == ctx.get("tenant_id", TENANT))
    if ctx.get("office_n") == 3:
        campus = _campus_head_scope(s, ctx)
        rows = rows.filter(D.BudgetLine.campus_scope_id == campus.id)
    elif ctx.get("office_n") == 4:
        rows = rows.filter(D.BudgetLine.campus == _principal_campus(ctx))
    rows = rows.all()
    return {"budget": [{"category": b.category, "allocated": b.allocated,
                        "spent": b.spent, "remaining": b.allocated - b.spent,
                        "fiscal_year": b.fiscal_year} for b in rows],
            "can_approve": False if ctx.get("office_n") == 3 else can(s, ctx, "finance", "approve_budget")}


class RecordPaymentIn(BaseModel):
    invoice_id: str
    amount: float
    method: str = "cash"
    reference: str = ""
    expected_workflow_version: int | None = None


class CondonationInvoiceIn(BaseModel):
    request_id: str
    amount: float
    expected_workflow_version: int | None = None


@router.post("/finance/payment")
def record_payment(body: RecordPaymentIn, ctx=Depends(auth), s=Depends(db)):
    dec, verb = gate(s, ctx, "finance", "record_payment", amount=body.amount)
    require(dec)
    inv = s.query(D.FeeInvoice).get(body.invoice_id)
    if not inv:
        raise HTTPException(404, "Invoice not found")
    condonation_request = None
    condonation_workflow = None
    if inv.invoice_type == "condonation":
        # Accounts owns settlement after Finance has issued the condonation
        # invoice.  Finance may not bypass this final workflow stage.
        if ctx.get("office_n") != 23:
            raise HTTPException(403, "Only Accounts may settle a condonation invoice")
        condonation_request = (s.query(D.AttendanceCondonationRequest)
                               .filter(D.AttendanceCondonationRequest.invoice_id == inv.id,
                                       D.AttendanceCondonationRequest.tenant_id == ctx["tenant_id"])
                               .with_for_update().first())
        condonation_workflow = (s.query(WorkflowInstance)
                                .filter(WorkflowInstance.id == (condonation_request.workflow_id if condonation_request else ""),
                                        WorkflowInstance.tenant_id == ctx["tenant_id"],
                                        WorkflowInstance.process_key == "attendance_condonation")
                                .with_for_update().first())
        if not condonation_request or not condonation_workflow:
            raise HTTPException(409, "Condonation invoice is missing its workflow source")
        if condonation_workflow.state != "under_review" or condonation_workflow.current_stage != 3:
            raise HTTPException(409, "Condonation workflow is not awaiting Accounts settlement")
        if body.expected_workflow_version is not None and body.expected_workflow_version != (condonation_workflow.version_no or 1):
            raise HTTPException(409, "Condonation workflow changed; reload before settling")
    if body.amount <= 0:
        raise HTTPException(400, "Amount must be greater than zero")
    if body.amount > (inv.amount - inv.paid):
        body.amount = max(0, inv.amount - inv.paid)
    method = (body.method or "cash").strip().lower()
    if method not in {"cash", "cheque", "dd", "bank_transfer", "online", "counter"}:
        method = "cash"
    reference = (body.reference or "").strip() or f"{method.upper()}-{uid()[:8].upper()}"
    pending = method in {"cheque", "dd", "bank_transfer"}
    payment = D.Payment(id=uid(), tenant_id=TENANT, invoice_id=inv.id, student_id=inv.student_id,
                    amount=body.amount, method=method, reference=reference,
                    status="pending_clearance" if pending else "success")
    s.add(payment)
    s.flush()
    if not pending:
        from portal_api import _settle_payment
        _settle_payment(s, payment, ctx["sub"], ctx)
        if condonation_workflow and inv.status == "paid":
            previous = condonation_workflow.state
            condonation_workflow.current_stage = 4
            condonation_workflow.state = "approved"
            condonation_workflow.version_no = (condonation_workflow.version_no or 1) + 1
            condonation_workflow.updated_at = datetime.utcnow()
            s.add(Approval(id=uid(), tenant_id=ctx["tenant_id"], workflow_id=condonation_workflow.id,
                           actor_id=ctx["sub"], actor_name=actor_name(s, ctx), stage=3,
                           stage_label="Accounts", decision="ALLOW", authority="Full",
                           reason=f"Condonation payment settled: invoice {inv.id}; payment {payment.id}"))
            write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"],
                        "attendance.condonation.accounts_settle", f"wf:{condonation_workflow.id}",
                        previous, condonation_workflow.state,
                        f"Invoice {inv.id}; payment {payment.id}")
            notify(s, condonation_request.requested_by, "Condonation payment settled",
                   f"Condonation {condonation_request.id}; invoice {inv.id}; payment {payment.id}; workflow {condonation_workflow.id} is complete.",
                   severity="info")
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "fee.payment",
                f"invoice:{inv.id}", "", inv.status,
                f"Recorded ₹{body.amount:,.0f} via {method} ({reference})")
    return {"status": "pending_clearance" if pending else inv.status, "paid": inv.paid, "payment_id": payment.id, "decision": dec.as_dict(), "method": method, "reference": reference,
            "workflow_id": condonation_workflow.id if condonation_workflow else None,
            "workflow_version_no": condonation_workflow.version_no if condonation_workflow else None}


@router.post("/finance/condonation-invoice")
def create_condonation_invoice(body: CondonationInvoiceIn, ctx=Depends(auth), s=Depends(db)):
    if ctx.get("office_n") != 22:
        raise HTTPException(403, "Only Finance Manager may issue a condonation invoice")
    request = s.query(D.AttendanceCondonationRequest).filter(
        D.AttendanceCondonationRequest.id == body.request_id,
        D.AttendanceCondonationRequest.tenant_id == ctx["tenant_id"],
        D.AttendanceCondonationRequest.status == "APPROVED",
    ).first()
    if not request:
        raise HTTPException(404, "Approved condonation request not found")
    workflow = (s.query(WorkflowInstance)
                .filter(WorkflowInstance.id == request.workflow_id,
                        WorkflowInstance.tenant_id == ctx["tenant_id"],
                        WorkflowInstance.process_key == "attendance_condonation")
                .with_for_update().first())
    if not workflow:
        raise HTTPException(409, "Condonation request is missing its workflow")
    if workflow.state != "under_review" or workflow.current_stage != 2:
        raise HTTPException(409, "Condonation workflow is not awaiting Finance invoice issuance")
    if body.expected_workflow_version is not None and body.expected_workflow_version != (workflow.version_no or 1):
        raise HTTPException(409, "Condonation workflow changed; reload before issuing the invoice")
    if body.amount <= 0:
        raise HTTPException(422, "Invoice amount must be greater than zero")
    if request.invoice_id:
        invoice = s.get(D.FeeInvoice, request.invoice_id)
        if not invoice:
            raise HTTPException(409, "Condonation request references a missing invoice")
    else:
        invoice = D.FeeInvoice(id=uid(), tenant_id=ctx["tenant_id"], student_id=request.student_id,
                               term="Condonation", invoice_type="condonation", amount=body.amount,
                               gross_amount=body.amount, net_amount=body.amount, status="due")
        s.add(invoice); s.flush(); request.invoice_id = invoice.id
    previous = workflow.state
    workflow.current_stage = 3
    workflow.state = "under_review"
    workflow.version_no = (workflow.version_no or 1) + 1
    workflow.updated_at = datetime.utcnow()
    request.updated_at = datetime.utcnow(); s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"],
                "attendance.condonation.invoice", f"invoice:{invoice.id}", "", "due", request.id)
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"],
                "attendance.condonation.finance_issue", f"wf:{workflow.id}", previous, workflow.state,
                f"Condonation {request.id}; invoice {invoice.id}")
    for accounts_user in s.query(User).filter(User.tenant_id == ctx["tenant_id"], User.office_n == 23, User.status == "active").all():
        notify(s, accounts_user.id, "Condonation awaiting Accounts settlement",
               f"Condonation {request.id}; invoice {invoice.id}; workflow {workflow.id} awaits payment settlement.", severity="action")
    notify(s, request.requested_by, "Condonation invoice issued",
           f"Condonation {request.id}; invoice {invoice.id}; workflow {workflow.id} is awaiting Accounts settlement.", severity="action")
    return {"invoice_id": invoice.id, "status": invoice.status, "workflow_id": workflow.id,
            "workflow_version_no": workflow.version_no}


@router.get("/finance/invoices/{invoice_id}/receipt.pdf")
def finance_payment_receipt(invoice_id: str, payment_id: str = "", ctx=Depends(auth), s=Depends(db)):
    """Finance may issue the same official receipt after a recorded cash payment."""
    require(gate(s, ctx, "finance", "view")[0])
    invoice = s.get(D.FeeInvoice, invoice_id)
    if not invoice or not invoice.paid:
        raise HTTPException(404, "A confirmed payment receipt is not available for this invoice")
    student = s.get(D.Student, invoice.student_id)
    if not student:
        raise HTTPException(404, "Student not found")
    from portal_api import _receipt_pdf
    payment = s.get(D.Payment, payment_id) if payment_id else None
    if payment and (payment.invoice_id != invoice.id or payment.status != "success"):
        raise HTTPException(404, "A confirmed receipt is not available for this payment")
    return Response(_receipt_pdf(student, invoice, s, payment.id if payment else None), media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="ICMS-receipt-{student.roll_no}-{invoice.id}.pdf"'})

class ClearPaymentIn(BaseModel):
    action: str
    remarks: str = ""

@router.get("/finance/payments/pending")
def pending_payment_verification(ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "finance", "record_payment")[0])
    rows = s.query(D.Payment).filter(D.Payment.status.in_(("pending_verification", "pending_clearance"))).order_by(desc(D.Payment.at)).all()
    out = []
    for p in rows:
        proof = s.query(D.PaymentProof).filter(D.PaymentProof.payment_id == p.id).first()
        student = s.get(D.Student, p.student_id)
        challan = s.get(D.FeeChallan, p.challan_id) if p.challan_id else None
        out.append({"id": p.id, "student": student.name if student else "", "roll_no": student.roll_no if student else "",
            "invoice_id": p.invoice_id, "challan_number": challan.challan_number if challan else "", "amount": p.amount,
            "method": p.method, "reference": p.reference, "status": p.status, "submitted_at": p.at.isoformat() if p.at else "",
            "proof": {"file_name": proof.file_name, "file_type": proof.file_type, "file_data": proof.file_data} if proof else None})
    return {"payments": out}

@router.post("/finance/payments/{payment_id}/clear")
def clear_payment(payment_id: str, body: ClearPaymentIn, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "finance", "record_payment")
    require(dec)
    payment = s.get(D.Payment, payment_id)
    if not payment or payment.status not in {"pending_verification", "pending_clearance"}:
        raise HTTPException(409, "Payment is not awaiting verification or clearance")
    actions = {"cleared", "bounced", "verified", "rejected"}
    if body.action not in actions: raise HTTPException(422, "Invalid payment action")
    if payment.status == "pending_verification" and body.action not in {"verified", "rejected"}:
        raise HTTPException(422, "Bank-transfer payments must be verified or rejected")
    if payment.status == "pending_clearance" and body.action not in {"cleared", "bounced"}:
        raise HTTPException(422, "Cheque/DD payments must be cleared or bounced")
    if body.action in {"bounced", "rejected"} and not body.remarks.strip(): raise HTTPException(422, "Remarks are required")
    if body.action in {"cleared", "verified"}:
        payment.status = "success"
        from portal_api import _settle_payment
        _settle_payment(s, payment, ctx["sub"], ctx)
    else:
        payment.status = "bounced" if body.action == "bounced" else "rejected"
    payment.remarks = body.remarks.strip()
    payment.cleared_at, payment.cleared_by = datetime.utcnow(), ctx["sub"]
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "fee.payment.clearance", f"payment:{payment.id}", "pending_clearance", payment.status, payment.reference)
    return {"payment_id": payment.id, "status": payment.status, "decision": dec.as_dict()}


class WaiveIn(BaseModel):
    invoice_id: str
    amount: float
    reason: str = ""


class FeeWaiverResubmitIn(BaseModel):
    reason: str = Field(min_length=1)


class InvoiceReviewIn(BaseModel):
    decision: str = "approved"
    remarks: str = ""


class FinanceAdjustmentIn(BaseModel):
    invoice_id: str
    adjustment_type: str = "credit"
    amount: float = Field(gt=0)
    reason: str = ""


class FinanceReconciliationIn(BaseModel):
    period_start: date | None = None
    period_end: date | None = None
    notes: str = ""


class FinanceRefundIn(BaseModel):
    invoice_id: str
    amount: float = Field(gt=0)
    reason: str = ""


class FinanceRefundDecisionIn(BaseModel):
    decision: str = "approved"
    remarks: str = ""


class VendorPaymentIn(BaseModel):
    vendor_name: str
    invoice_ref: str = ""
    amount: float = Field(gt=0)
    notes: str = ""


class VendorPaymentApprovalIn(BaseModel):
    approval_reference: str = ""


class FinanceDayCloseIn(BaseModel):
    notes: str = ""


@router.post("/finance/invoices/{invoice_id}/review")
def review_invoice(invoice_id: str, body: InvoiceReviewIn, ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "finance", "view")[0])
    invoice = s.get(D.FeeInvoice, invoice_id)
    if not invoice:
        raise HTTPException(404, "Invoice not found")
    decision = (body.decision or "approved").strip().lower()
    if decision not in {"approved", "pending_review", "rejected"}:
        raise HTTPException(422, "Invalid invoice review decision")
    review = D.FinanceInvoiceReview(id=uid(), tenant_id=TENANT, invoice_id=invoice.id,
        student_id=invoice.student_id, decision=decision, remarks=body.remarks or "",
        reviewed_by=ctx["sub"], reviewed_at=datetime.utcnow())
    s.add(review)
    invoice.status = "paid" if invoice.paid >= invoice.amount and invoice.amount else (
        "partial" if invoice.paid > 0 else invoice.status)
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "fee.invoice.review",
                f"invoice:{invoice.id}", invoice.status, decision, body.remarks or "Reviewed")
    return {"status": decision, "review": {"id": review.id, "decision": decision, "remarks": review.remarks}}


@router.get("/finance/adjustments")
def list_adjustments(ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "finance", "view")[0])
    rows = s.query(D.FinanceAdjustment).order_by(desc(D.FinanceAdjustment.created_at)).all()
    return {"adjustments": [{
        "id": row.id,
        "invoice_id": row.invoice_id,
        "student_id": row.student_id,
        "adjustment_type": row.adjustment_type,
        "amount": row.amount,
        "reason": row.reason,
        "status": row.status,
        "created_by": row.created_by,
        "reviewed_by": row.reviewed_by,
        "remarks": row.remarks,
        "created_at": row.created_at.isoformat() if row.created_at else "",
    } for row in rows]}


@router.post("/finance/adjustments")
def create_adjustment(body: FinanceAdjustmentIn, ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "finance", "view")[0])
    invoice = s.get(D.FeeInvoice, body.invoice_id)
    if not invoice:
        raise HTTPException(404, "Invoice not found")
    if body.adjustment_type not in {"credit", "debit", "refund"}:
        raise HTTPException(422, "Invalid adjustment type")
    row = D.FinanceAdjustment(id=uid(), tenant_id=TENANT, invoice_id=invoice.id,
        student_id=invoice.student_id, adjustment_type=body.adjustment_type,
        amount=float(body.amount), reason=body.reason or "", status="pending_review",
        created_by=ctx["sub"])
    s.add(row)
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "fee.adjustment.create",
                f"invoice:{invoice.id}", "pending_review", row.adjustment_type,
                f"Adjustment requested: ₹{body.amount:,.0f}")
    return {"status": "pending_review", "adjustment": {"id": row.id, "invoice_id": row.invoice_id,
        "student_id": row.student_id, "adjustment_type": row.adjustment_type, "amount": row.amount,
        "status": row.status, "reason": row.reason}}


@router.get("/finance/reconciliations")
def list_reconciliations(ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "finance", "view")[0])
    rows = s.query(D.FinanceReconciliation).order_by(desc(D.FinanceReconciliation.created_at)).all()
    return {"reconciliations": [{
        "id": row.id,
        "period_start": row.period_start.isoformat() if row.period_start else "",
        "period_end": row.period_end.isoformat() if row.period_end else "",
        "opening_balance": row.opening_balance,
        "total_collected": row.total_collected,
        "total_adjustments": row.total_adjustments,
        "closing_balance": row.closing_balance,
        "status": row.status,
        "notes": row.notes,
        "created_by": row.created_by,
        "closed_at": row.closed_at.isoformat() if row.closed_at else "",
    } for row in rows]}


@router.post("/finance/reconciliations")
def create_reconciliation(body: FinanceReconciliationIn, ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "finance", "view")[0])
    start = body.period_start or date.today().replace(day=1)
    end = body.period_end or date.today()
    summary = {"total_billed": s.query(func.coalesce(func.sum(D.FeeInvoice.amount), 0)).scalar() or 0,
               "total_collected": s.query(func.coalesce(func.sum(D.FeeInvoice.paid), 0)).scalar() or 0,
               "outstanding": s.query(func.coalesce(func.sum(D.FeeInvoice.amount - D.FeeInvoice.paid), 0)).scalar() or 0}
    row = D.FinanceReconciliation(id=uid(), tenant_id=TENANT, period_start=datetime.combine(start, datetime.min.time()),
        period_end=datetime.combine(end, datetime.max.time()), opening_balance=0,
        total_collected=float(summary["total_collected"]), total_adjustments=0,
        closing_balance=float(summary["total_collected"]), status="closed",
        notes=body.notes or "", created_by=ctx["sub"])
    s.add(row)
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "fee.reconciliation.create",
                f"reconciliation:{row.id}", "draft", "closed", row.notes or "Generated reconciliation")
    return {"status": "closed", "reconciliation": {"id": row.id, "status": row.status, "notes": row.notes}}


@router.get("/finance/refunds")
def list_refunds(ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "finance", "view")[0])
    rows = _scoped_refund_query(s, ctx).order_by(desc(D.FinanceRefund.created_at)).all()
    return {"refunds": [{
        "id": row.id,
        "invoice_id": row.invoice_id,
        "student_id": row.student_id,
        "amount": row.amount,
        "reason": row.reason,
        "status": row.status,
        "remarks": row.remarks,
        "created_by": row.created_by,
        "approved_by": row.approved_by,
        "executed_by": row.executed_by,
        "created_at": row.created_at.isoformat() if row.created_at else "",
        "approved_at": row.approved_at.isoformat() if row.approved_at else "",
        "executed_at": row.executed_at.isoformat() if row.executed_at else "",
    } for row in rows]}


def _scoped_refund_query(s, ctx):
    """Return refunds visible in the caller's tenant and organisational scope.

    Refunds inherit their campus from the billed student.  Keeping that join in
    one helper prevents list, approval and execution endpoints from drifting
    into different scope rules.
    """
    query = (s.query(D.FinanceRefund)
             .join(D.FeeInvoice, D.FeeInvoice.id == D.FinanceRefund.invoice_id)
             .join(D.Student, D.Student.id == D.FinanceRefund.student_id)
             .filter(D.FinanceRefund.tenant_id == ctx["tenant_id"],
                     D.FeeInvoice.tenant_id == ctx["tenant_id"],
                     D.Student.tenant_id == ctx["tenant_id"]))
    scope = (ctx.get("scope_ref") or "").strip()
    if ctx.get("scope_level") == "campus" and scope and not scope.startswith("scope_"):
        query = query.filter(D.Student.campus == scope)
    return query


def _scoped_refund_or_404(s, ctx, refund_id: str):
    row = _scoped_refund_query(s, ctx).filter(D.FinanceRefund.id == refund_id).first()
    if not row:
        # Deliberately do not reveal whether an out-of-scope refund exists.
        raise HTTPException(404, "Refund request not found")
    return row


def _scoped_invoice_or_404(s, ctx, invoice_id: str):
    query = (s.query(D.FeeInvoice)
             .join(D.Student, D.Student.id == D.FeeInvoice.student_id)
             .filter(D.FeeInvoice.id == invoice_id,
                     D.FeeInvoice.tenant_id == ctx["tenant_id"],
                     D.Student.tenant_id == ctx["tenant_id"]))
    scope = (ctx.get("scope_ref") or "").strip()
    if ctx.get("scope_level") == "campus" and scope and not scope.startswith("scope_"):
        query = query.filter(D.Student.campus == scope)
    invoice = query.first()
    if not invoice:
        raise HTTPException(404, "Invoice not found")
    return invoice


def _scoped_waiver_query(s, ctx):
    query = (s.query(D.FeeWaiverRequest)
             .join(D.FeeInvoice, D.FeeInvoice.id == D.FeeWaiverRequest.invoice_id)
             .join(D.Student, D.Student.id == D.FeeWaiverRequest.student_id)
             .filter(D.FeeWaiverRequest.tenant_id == ctx["tenant_id"],
                     D.FeeInvoice.tenant_id == ctx["tenant_id"],
                     D.Student.tenant_id == ctx["tenant_id"]))
    scope = (ctx.get("scope_ref") or "").strip()
    if ctx.get("scope_level") == "campus" and scope and not scope.startswith("scope_"):
        query = query.filter(D.Student.campus == scope)
    return query


def _waiver_payload(row):
    return {"id": row.id, "invoice_id": row.invoice_id, "student_id": row.student_id,
            "amount": row.amount, "reason": row.reason, "status": row.status,
            "workflow_id": row.workflow_id, "requested_by": row.requested_by,
            "decided_by": row.decided_by, "executed_by": row.executed_by,
            "decision_remarks": row.decision_remarks,
            "created_at": row.created_at.isoformat() if row.created_at else "",
            "decided_at": row.decided_at.isoformat() if row.decided_at else "",
            "executed_at": row.executed_at.isoformat() if row.executed_at else ""}


@router.get("/finance/waiver-requests")
def list_waiver_requests(ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "finance", "view")[0])
    rows = _scoped_waiver_query(s, ctx).order_by(desc(D.FeeWaiverRequest.created_at)).all()
    return {"waiver_requests": [_waiver_payload(row) for row in rows]}


@router.post("/finance/waiver-requests")
def create_waiver_request(body: WaiveIn, ctx=Depends(auth), s=Depends(db)):
    """Finance Manager recommendation; the Principal remains the approver."""
    if ctx.get("office_n") != 22:
        raise HTTPException(403, "Only the Finance Manager may recommend a fee waiver")
    require(gate(s, ctx, "finance", "waive", amount=body.amount)[0])
    invoice = _scoped_invoice_or_404(s, ctx, body.invoice_id)
    amount = float(body.amount or 0)
    balance = max(0, float(invoice.amount or 0) - float(invoice.paid or 0))
    if amount <= 0 or amount > balance:
        raise HTTPException(422, "Waiver amount must be greater than zero and no more than the unpaid invoice balance")
    reason = (body.reason or "").strip()
    if not reason:
        raise HTTPException(422, "A documented reason is required for a fee waiver")
    student = s.get(D.Student, invoice.student_id)
    if not student:
        raise HTTPException(409, "The invoice student record is missing")
    user = s.get(User, ctx["sub"])
    person = s.get(Person, user.person_id) if user else None
    request = D.FeeWaiverRequest(id=uid(), tenant_id=ctx["tenant_id"], invoice_id=invoice.id,
        student_id=invoice.student_id, amount=amount, reason=reason, requested_by=ctx["sub"],
        status="pending_principal_approval")
    workflow = WorkflowInstance(id=uid(), tenant_id=ctx["tenant_id"], process_key="fee_waiver",
        label="Fee waiver / scholarship", office_n=22,
        title=f"Fee waiver recommendation for invoice {invoice.invoice_number or invoice.id}: ₹{amount:,.2f}",
        state="under_review", amount=amount, initiator_id=ctx["sub"],
        initiator_name=person.name if person else (user.username if user else "Finance Manager"),
        # Finance Manager's recommendation is recorded below; CFO/Principal is stage 3.
        # The billed student's campus is the Principal's approval boundary.
        current_stage=3, scope_level="campus", scope_ref=student.campus or ctx.get("scope_ref", ""),
        version_no=1, source_type="fee_waiver_request", source_id=request.id)
    request.workflow_id = workflow.id
    s.add_all([request, workflow])
    s.add(Approval(id=uid(), tenant_id=ctx["tenant_id"], workflow_id=workflow.id,
        actor_id=ctx["sub"], actor_name=workflow.initiator_name, stage=2, stage_label="Finance Mgr",
        decision="RECOMMEND", authority="Finance Manager", reason=reason))
    s.commit()
    write_audit(s, ctx["sub"], workflow.initiator_name, ctx["office_n"], "fee.waiver.recommend",
        f"waiver:{request.id}", "draft", request.status,
        f"Recommended waiver ₹{amount:,.2f}; workflow {workflow.id}")
    return {"status": request.status, "waiver_request": _waiver_payload(request), "workflow_id": workflow.id}


@router.post("/finance/waiver-requests/{waiver_id}/execute")
def execute_waiver_request(waiver_id: str, ctx=Depends(auth), s=Depends(db)):
    """Accounts applies only a Principal-approved waiver, once, against the live invoice."""
    if ctx.get("office_n") != 23:
        raise HTTPException(403, "Only Accounts Office may execute an approved fee waiver")
    require(gate(s, ctx, "finance", "view")[0])
    request = _scoped_waiver_query(s, ctx).filter(D.FeeWaiverRequest.id == waiver_id).with_for_update().first()
    if not request:
        raise HTTPException(404, "Fee waiver request not found")
    if request.status != "approved_pending_accounts":
        raise HTTPException(409, "Only Principal-approved waiver requests can be executed")
    invoice = _scoped_invoice_or_404(s, ctx, request.invoice_id)
    amount = float(request.amount or 0)
    balance = max(0, float(invoice.amount or 0) - float(invoice.paid or 0))
    if amount <= 0 or amount > balance:
        raise HTTPException(409, "The approved waiver exceeds the current unpaid invoice balance")
    invoice.waiver_amount = float(invoice.waiver_amount or 0) + amount
    invoice.net_amount = max(0, float(invoice.net_amount or invoice.amount or 0) - amount)
    invoice.amount = max(0, float(invoice.amount or 0) - amount)
    invoice.status = "waived" if invoice.amount <= float(invoice.paid or 0) else ("partial" if invoice.paid else "due")
    request.status, request.executed_by, request.executed_at = "executed", ctx["sub"], datetime.utcnow()
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "fee.waiver.execute",
        f"waiver:{request.id}", "approved_pending_accounts", "executed",
        f"Applied approved waiver ₹{amount:,.2f} to invoice {invoice.id}")
    return {"status": "executed", "waiver_request": _waiver_payload(request)}


@router.post("/finance/waiver-requests/{waiver_id}/resubmit")
def resubmit_waiver_request(waiver_id: str, body: FeeWaiverResubmitIn, ctx=Depends(auth), s=Depends(db)):
    """Return-to-Finance path: preserve the request while creating a fresh approval instance."""
    if ctx.get("office_n") != 22:
        raise HTTPException(403, "Only the Finance Manager may resubmit a returned fee waiver")
    require(gate(s, ctx, "finance", "waive", amount=0)[0])
    request = _scoped_waiver_query(s, ctx).filter(D.FeeWaiverRequest.id == waiver_id).with_for_update().first()
    if not request:
        raise HTTPException(404, "Fee waiver request not found")
    if request.status != "returned_to_finance":
        raise HTTPException(409, "Only a returned fee waiver can be resubmitted")
    invoice = _scoped_invoice_or_404(s, ctx, request.invoice_id)
    if float(request.amount or 0) > max(0, float(invoice.amount or 0) - float(invoice.paid or 0)):
        raise HTTPException(409, "The original waiver amount now exceeds the unpaid invoice balance; create a new recommendation")
    student = s.get(D.Student, invoice.student_id)
    user = s.get(User, ctx["sub"])
    person = s.get(Person, user.person_id) if user else None
    updated_reason = body.reason.strip()
    workflow = WorkflowInstance(id=uid(), tenant_id=ctx["tenant_id"], process_key="fee_waiver",
        label="Fee waiver / scholarship", office_n=22,
        title=f"Resubmitted fee waiver for invoice {invoice.invoice_number or invoice.id}: ₹{float(request.amount):,.2f}",
        state="under_review", amount=float(request.amount), initiator_id=ctx["sub"],
        initiator_name=person.name if person else (user.username if user else "Finance Manager"),
        current_stage=3, scope_level="campus", scope_ref=(student.campus if student else "") or ctx.get("scope_ref", ""),
        version_no=1, source_type="fee_waiver_request", source_id=request.id)
    request.workflow_id, request.requested_by, request.reason = workflow.id, ctx["sub"], updated_reason
    request.status, request.decided_by, request.decided_at, request.executed_by, request.executed_at = "pending_principal_approval", "", None, "", None
    request.decision_remarks = ""
    s.add(workflow)
    s.add(Approval(id=uid(), tenant_id=ctx["tenant_id"], workflow_id=workflow.id,
        actor_id=ctx["sub"], actor_name=workflow.initiator_name, stage=2, stage_label="Finance Mgr",
        decision="RECOMMEND", authority="Finance Manager", reason=updated_reason))
    s.commit()
    write_audit(s, ctx["sub"], workflow.initiator_name, ctx["office_n"], "fee.waiver.resubmit",
        f"waiver:{request.id}", "returned_to_finance", request.status, f"Resubmitted workflow {workflow.id}")
    return {"status": request.status, "waiver_request": _waiver_payload(request), "workflow_id": workflow.id}


@router.post("/finance/refunds")
def create_refund(body: FinanceRefundIn, ctx=Depends(auth), s=Depends(db)):
    if ctx.get("office_n") != 23:
        raise HTTPException(403, "Only Accounts Office may create a refund request")
    require(gate(s, ctx, "finance", "view")[0])
    invoice = _scoped_invoice_or_404(s, ctx, body.invoice_id)
    if float(body.amount or 0) <= 0:
        raise HTTPException(422, "Refund amount must be greater than zero")
    if float(body.amount or 0) > float(invoice.paid or 0):
        raise HTTPException(422, "Refund amount cannot exceed the invoice's paid amount")
    row = D.FinanceRefund(id=uid(), tenant_id=ctx["tenant_id"], invoice_id=invoice.id,
        student_id=invoice.student_id, amount=float(body.amount), reason=body.reason or "",
        status="pending_approval", created_by=ctx["sub"])
    s.add(row)
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "fee.refund.create",
                f"invoice:{invoice.id}", "pending_approval", "created", f"Refund requested: ₹{body.amount:,.0f}")
    return {"status": "pending_approval", "refund": {"id": row.id, "invoice_id": row.invoice_id, "student_id": row.student_id, "amount": row.amount, "status": row.status, "reason": row.reason}}


@router.post("/finance/refunds/{refund_id}/decision")
def decide_refund(refund_id: str, body: FinanceRefundDecisionIn, ctx=Depends(auth), s=Depends(db)):
    if ctx.get("office_n") != 22:
        raise HTTPException(403, "Only Finance Manager may approve or reject a refund request")
    dec, _ = gate(s, ctx, "finance", "waive", amount=0)
    require(dec)
    refund = _scoped_refund_or_404(s, ctx, refund_id)
    if refund.status not in {"pending_approval"}:
        raise HTTPException(409, "Refund request is not pending approval")
    decision = (body.decision or "approved").strip().lower()
    if decision not in {"approved", "rejected"}:
        raise HTTPException(422, "Invalid refund decision")
    refund.status = decision == "approved" and "approved" or "rejected"
    refund.approved_by = ctx["sub"]
    refund.approved_at = datetime.utcnow()
    refund.remarks = body.remarks or ""
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "fee.refund.approve",
                f"refund:{refund.id}", "pending_approval", refund.status, refund.remarks or "Refund decision recorded")
    return {"status": refund.status, "refund": {"id": refund.id, "status": refund.status, "remarks": refund.remarks}}


@router.post("/finance/refunds/{refund_id}/execute")
def execute_refund(refund_id: str, ctx=Depends(auth), s=Depends(db)):
    if ctx.get("office_n") != 23:
        raise HTTPException(403, "Only Accounts Office may execute an approved refund")
    require(gate(s, ctx, "finance", "view")[0])
    refund = _scoped_refund_or_404(s, ctx, refund_id)
    if refund.status != "approved":
        raise HTTPException(409, "Only approved refund requests can be executed")
    invoice = _scoped_invoice_or_404(s, ctx, refund.invoice_id)
    amount = float(refund.amount or 0)
    if amount <= 0:
        raise HTTPException(422, "Refund amount must be greater than zero")
    if amount > float(invoice.paid or 0):
        raise HTTPException(409, "Refund amount exceeds the invoice's paid balance")
    invoice.paid = max(float(invoice.paid or 0) - amount, 0)
    invoice.status = "paid" if invoice.paid >= invoice.amount else ("partial" if invoice.paid > 0 else "due")
    refund.status = "executed"
    refund.executed_by = ctx["sub"]
    refund.executed_at = datetime.utcnow()
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "fee.refund.execute",
                f"refund:{refund.id}", "approved", "executed", f"Executed refund: ₹{amount:,.0f}")
    return {"status": "executed", "refund": {"id": refund.id, "invoice_id": refund.invoice_id, "status": refund.status, "amount": refund.amount}}


@router.get("/finance/vendor-payments")
def list_vendor_payments(ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "finance", "view")[0])
    rows = s.query(D.VendorPayment).order_by(desc(D.VendorPayment.created_at)).all()
    return {"vendor_payments": [{
        "id": row.id,
        "vendor_name": row.vendor_name,
        "invoice_ref": row.invoice_ref,
        "amount": row.amount,
        "status": row.status,
        "approval_reference": row.approval_reference,
        "notes": row.notes,
        "created_by": row.created_by,
        "approved_by": row.approved_by,
        "paid_by": row.paid_by,
        "created_at": row.created_at.isoformat() if row.created_at else "",
        "approved_at": row.approved_at.isoformat() if row.approved_at else "",
        "paid_at": row.paid_at.isoformat() if row.paid_at else "",
    } for row in rows]}


@router.post("/finance/vendor-payments")
def create_vendor_payment(body: VendorPaymentIn, ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "finance", "view")[0])
    row = D.VendorPayment(id=uid(), tenant_id=TENANT, vendor_name=body.vendor_name.strip() or "",
        invoice_ref=body.invoice_ref.strip() or "", amount=float(body.amount), notes=body.notes or "",
        status="pending_approval", created_by=ctx["sub"])
    s.add(row)
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "fee.vendor_payment.create",
                f"vendor:{row.id}", "pending_approval", "created", f"Vendor payment requested: ₹{body.amount:,.0f}")
    return {"status": "pending_approval", "vendor_payment": {"id": row.id, "vendor_name": row.vendor_name, "invoice_ref": row.invoice_ref, "amount": row.amount, "status": row.status, "notes": row.notes}}


@router.post("/finance/vendor-payments/{vendor_payment_id}/approve")
def approve_vendor_payment(vendor_payment_id: str, body: VendorPaymentApprovalIn, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "finance", "waive", amount=0)
    require(dec)
    row = s.get(D.VendorPayment, vendor_payment_id)
    if not row:
        raise HTTPException(404, "Vendor payment not found")
    if row.status not in {"pending_approval"}:
        raise HTTPException(409, "Vendor payment is not pending approval")
    row.status = "approved"
    row.approval_reference = body.approval_reference.strip() or row.approval_reference or f"VP-{uid()[:8].upper()}"
    row.approved_by = ctx["sub"]
    row.approved_at = datetime.utcnow()
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "fee.vendor_payment.approve",
                f"vendor:{row.id}", "pending_approval", "approved", row.approval_reference)
    return {"status": "approved", "vendor_payment": {"id": row.id, "status": row.status, "approval_reference": row.approval_reference}}


@router.post("/finance/vendor-payments/{vendor_payment_id}/pay")
def pay_vendor_payment(vendor_payment_id: str, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "finance", "waive", amount=0)
    require(dec)
    row = s.get(D.VendorPayment, vendor_payment_id)
    if not row:
        raise HTTPException(404, "Vendor payment not found")
    if row.status != "approved":
        raise HTTPException(409, "Only approved vendor payments can be paid")
    row.status = "paid"
    row.paid_by = ctx["sub"]
    row.paid_at = datetime.utcnow()
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "fee.vendor_payment.pay",
                f"vendor:{row.id}", "approved", "paid", f"Vendor payment settled: ₹{row.amount:,.0f}")
    return {"status": "paid", "vendor_payment": {"id": row.id, "status": row.status, "amount": row.amount}}


@router.get("/finance/day-closes")
def list_day_closes(ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "finance", "view")[0])
    rows = s.query(D.FinanceDayClose).order_by(desc(D.FinanceDayClose.close_date)).all()
    return {"day_closes": [{
        "id": row.id,
        "close_date": row.close_date.isoformat() if row.close_date else "",
        "total_collected": row.total_collected,
        "total_pending_verification": row.total_pending_verification,
        "total_pending_clearance": row.total_pending_clearance,
        "total_adjustments": row.total_adjustments,
        "total_refunds": row.total_refunds,
        "total_vendor_payments": row.total_vendor_payments,
        "opening_balance": row.opening_balance,
        "closing_balance": row.closing_balance,
        "status": row.status,
        "notes": row.notes,
        "created_by": row.created_by,
        "closed_at": row.closed_at.isoformat() if row.closed_at else "",
    } for row in rows]}


@router.post("/finance/day-close")
def create_day_close(body: FinanceDayCloseIn, ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "finance", "view")[0])
    close_date = date.today()
    existing = s.query(D.FinanceDayClose).filter(D.FinanceDayClose.close_date == close_date).first()
    if existing:
        existing.notes = body.notes or existing.notes
        existing.status = "closed"
        existing.closed_at = datetime.utcnow()
        s.commit()
        return {"status": "closed", "day_close": {"id": existing.id, "close_date": existing.close_date.isoformat(), "status": existing.status}}

    total_collected = float(s.query(func.coalesce(func.sum(D.Payment.amount), 0)).filter(D.Payment.status == "success").scalar() or 0)
    total_pending_verification = float(s.query(func.coalesce(func.sum(D.Payment.amount), 0)).filter(D.Payment.status == "pending_verification").scalar() or 0)
    total_pending_clearance = float(s.query(func.coalesce(func.sum(D.Payment.amount), 0)).filter(D.Payment.status == "pending_clearance").scalar() or 0)
    total_adjustments = float(s.query(func.coalesce(func.sum(D.FinanceAdjustment.amount), 0)).filter(D.FinanceAdjustment.status == "approved").scalar() or 0)
    total_refunds = float(s.query(func.coalesce(func.sum(D.FinanceRefund.amount), 0)).filter(D.FinanceRefund.status == "executed").scalar() or 0)
    total_vendor_payments = float(s.query(func.coalesce(func.sum(D.VendorPayment.amount), 0)).filter(D.VendorPayment.status == "paid").scalar() or 0)
    opening_balance = total_collected - total_adjustments - total_refunds - total_vendor_payments
    closing_balance = opening_balance
    row = D.FinanceDayClose(id=uid(), tenant_id=TENANT, close_date=close_date,
        total_collected=total_collected, total_pending_verification=total_pending_verification,
        total_pending_clearance=total_pending_clearance, total_adjustments=total_adjustments,
        total_refunds=total_refunds, total_vendor_payments=total_vendor_payments,
        opening_balance=opening_balance, closing_balance=closing_balance,
        status="closed", notes=body.notes or "", created_by=ctx["sub"])
    s.add(row)
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "fee.day_close",
                f"day_close:{row.id}", "draft", "closed", row.notes or "Closed the day")
    return {"status": "closed", "day_close": {"id": row.id, "close_date": row.close_date.isoformat(), "status": row.status, "closing_balance": row.closing_balance}}


@router.post("/finance/waive")
def waive_fee(body: WaiveIn, ctx=Depends(auth), s=Depends(db)):
    raise HTTPException(410, "Direct waivers are retired. Finance Manager must submit a waiver request; Principal approves it in My Approvals and Accounts executes it.")


# --------------------------------------------------------------------------- #
#  FINANCE · Phase 1 fee setup (draft structures only)
# --------------------------------------------------------------------------- #
def _fee_setup_gate(s, ctx, action):
    if is_operational_superadmin(ctx):
        return
    if action == "view" and ctx["office_n"] in (3, 4, 22, 40):
        require(gate(s, ctx, "finance", "view")[0])
        return
    if ctx["office_n"] != 22:
        raise HTTPException(403, "Only the Finance Manager can manage fee setup")
    require(gate(s, ctx, "finance", action)[0])


def _fee_head_payload(row):
    return {"id": row.id, "code": row.code, "name": row.name, "description": row.description or "",
            "category": row.category, "is_mandatory": row.is_mandatory, "is_active": row.is_active,
            "display_order": row.display_order, "created_at": row.created_at, "updated_at": row.updated_at}


def _fee_structure_payload(s, row):
    years = {x.id: x.name for x in s.query(D.AcademicYear).all()}
    semesters = {x.id: x.name for x in s.query(D.Semester).all()}
    campuses = {x.id: x.name for x in s.query(D.Campus).all()}
    programs = {x.id: x.name for x in s.query(D.Program).all()}
    batches = {x.id: x.name for x in s.query(D.Batch).all()}
    student_types = {x.id: x.name for x in s.query(D.StudentType).all()}
    heads = {x.id: x for x in s.query(D.FeeHead).all()}
    lines = s.query(D.FeeStructureLine).filter(D.FeeStructureLine.fee_structure_id == row.id).order_by(D.FeeStructureLine.fee_head_id, D.FeeStructureLine.installment_no).all()
    line_payloads = [{"id": line.id, "fee_head_id": line.fee_head_id,
                      "fee_head_code": heads.get(line.fee_head_id).code if heads.get(line.fee_head_id) else "",
                      "fee_head_name": heads.get(line.fee_head_id).name if heads.get(line.fee_head_id) else "",
                      "amount": line.amount, "installment_no": line.installment_no,
                      "installment_name": line.installment_name or "", "due_date": line.due_date,
                      "is_mandatory": line.is_mandatory, "description": line.description or ""} for line in lines]
    return {"id": row.id, "name": row.name, "code": row.code, "academic_year_id": row.academic_year_id,
            "academic_year": years.get(row.academic_year_id, ""), "semester_id": row.semester_id,
            "semester": semesters.get(row.semester_id, ""), "campus_id": row.campus_id,
            "campus": campuses.get(row.campus_id, ""), "program_id": row.program_id,
            "program": programs.get(row.program_id, ""), "batch_id": row.batch_id,
            "batch": batches.get(row.batch_id, ""), "student_type_id": row.student_type_id,
            "student_type": student_types.get(row.student_type_id, ""), "version": row.version,
            "status": row.status, "effective_from": row.effective_from, "effective_to": row.effective_to,
            "description": row.description or "", "notes": row.notes or "", "created_at": row.created_at,
            "updated_at": row.updated_at,
            "gross_total": sum((Decimal(str(line.amount or 0)) for line in lines), Decimal("0")),
            "lines": line_payloads}


def _sync_fee_structure_workflow_status(s, rows):
    """Keep fee setup status aligned with its completed approval workflow.

    This also repairs structures approved before workflow/status synchronization
    was added. Published structures are never moved backwards.
    """
    workflow_ids = {row.workflow_id for row in rows if row.workflow_id}
    if not workflow_ids:
        return
    workflows = {row.id: row for row in s.query(WorkflowInstance).filter(WorkflowInstance.id.in_(workflow_ids)).all()}
    changed = False
    for row in rows:
        workflow = workflows.get(row.workflow_id)
        if not workflow or row.status == "PUBLISHED":
            continue
        target = ("APPROVED" if workflow.state == "approved" else
                  "REJECTED" if workflow.state == "rejected" else
                  "RETURNED" if workflow.state == "returned" else None)
        if target and row.status != target:
            row.status = target
            row.updated_at = datetime.utcnow()
            changed = True
    if changed:
        s.commit()


class FeeHeadIn(BaseModel):
    code: str = Field(min_length=1, max_length=60)
    name: str = Field(min_length=1, max_length=160)
    description: str = ""
    category: str = "OTHER"
    is_mandatory: bool = True
    display_order: int = 0


class FeeHeadStatusIn(BaseModel):
    is_active: bool


class FeeStructureLineIn(BaseModel):
    fee_head_id: str
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    installment_no: int = Field(default=1, ge=1)
    installment_name: str = ""
    due_date: date | None = None
    is_mandatory: bool = True
    description: str = ""

    @field_validator("due_date", mode="before")
    @classmethod
    def blank_due_date_is_null(cls, value):
        return None if value == "" else value


class FeeStructureIn(BaseModel):
    name: str = Field(default="", max_length=160)
    code: str = Field(default="", max_length=80)
    academic_year_id: str
    semester_id: str
    campus_id: str
    program_id: str
    batch_id: str
    student_type_id: str
    version: int = Field(default=1, ge=1)
    effective_from: date | None = None
    effective_to: date | None = None
    description: str = ""
    notes: str = ""
    lines: list[FeeStructureLineIn] = Field(min_length=1)

    @field_validator("effective_from", "effective_to", mode="before")
    @classmethod
    def blank_effective_date_is_null(cls, value):
        return None if value == "" else value


def _validate_fee_structure(s, body, structure_id: str | None = None):
    references = ((D.AcademicYear, body.academic_year_id, "Academic year"), (D.Semester, body.semester_id, "Semester"),
                  (D.Campus, body.campus_id, "Campus"), (D.Program, body.program_id, "Program"),
                  (D.Batch, body.batch_id, "Batch"), (D.StudentType, body.student_type_id, "Student type"))
    for model, ref_id, label in references:
        item = s.get(model, ref_id)
        if not item or getattr(item, "is_active", True) is False:
            raise HTTPException(422, f"{label} does not exist or is inactive")
    semester = s.get(D.Semester, body.semester_id)
    if semester.academic_year_id != body.academic_year_id:
        raise HTTPException(422, "Semester does not belong to the selected academic year")
    if body.effective_from and body.effective_to and body.effective_to < body.effective_from:
        raise HTTPException(422, "Effective-to date cannot be before effective-from date")
    seen = set()
    for line in body.lines:
        key = (line.fee_head_id, line.installment_no)
        if key in seen:
            raise HTTPException(422, "Duplicate fee head installment in this structure")
        seen.add(key)
        head = s.get(D.FeeHead, line.fee_head_id)
        if not head:
            raise HTTPException(422, "Fee head does not exist")
        if not head.is_active:
            raise HTTPException(422, f"Inactive fee head '{head.code}' cannot be used")
    duplicate = s.query(D.FeeStructure).filter(
        D.FeeStructure.academic_year_id == body.academic_year_id, D.FeeStructure.semester_id == body.semester_id,
        D.FeeStructure.campus_id == body.campus_id, D.FeeStructure.program_id == body.program_id,
        D.FeeStructure.batch_id == body.batch_id, D.FeeStructure.student_type_id == body.student_type_id,
        D.FeeStructure.version == body.version).first()
    if duplicate and duplicate.id != structure_id:
        raise HTTPException(409, "A fee structure already exists for this context and version")


@router.get("/fees/reference-data")
def fee_reference_data(ctx=Depends(auth), s=Depends(db)):
    _fee_setup_gate(s, ctx, "view")
    return {"academic_years": [{"id": x.id, "name": x.name} for x in s.query(D.AcademicYear).filter(D.AcademicYear.is_active == True).all()],
            "semesters": [{"id": x.id, "academic_year_id": x.academic_year_id, "name": x.name, "sequence": x.sequence} for x in s.query(D.Semester).filter(D.Semester.is_active == True).all()],
            "campuses": [{"id": x.id, "name": x.name} for x in s.query(D.Campus).filter(D.Campus.is_active == True).all()],
            "programs": [{"id": x.id, "name": x.name, "code": x.code} for x in s.query(D.Program).all()],
            "batches": [{"id": x.id, "name": x.name} for x in s.query(D.Batch).filter(D.Batch.is_active == True).all()],
            "student_types": [{"id": x.id, "name": x.name} for x in s.query(D.StudentType).filter(D.StudentType.is_active == True).all()]}


@router.post("/fees/reference-data/sync")
def sync_fee_reference_data(ctx=Depends(auth), s=Depends(db)):
    """Add missing fee references from this institute's existing academic records."""
    _fee_setup_gate(s, ctx, "edit")
    tenant = ctx["tenant_id"]
    years = {str(value).strip() for model in (D.AdmissionCycle, D.CourseOffering, D.AcademicCalendarEntry)
             for (value,) in s.query(model.academic_year).filter(model.tenant_id == tenant).distinct().all()
             if value and str(value).strip()}
    students = s.query(D.Student).filter_by(tenant_id=tenant).all()
    batches = {str(student.batch).strip() for student in students if student.batch and str(student.batch).strip()}
    student_types = {str(student.student_type).strip() for student in students if student.student_type and str(student.student_type).strip()}
    semester_numbers = {int(student.semester) for student in students if student.semester and 1 <= student.semester <= 20}
    semester_numbers.update(int(value) for (value,) in s.query(D.Course.semester).filter(D.Course.tenant_id == tenant).distinct().all() if value and 1 <= value <= 20)
    for _, value in s.query(D.CourseOffering.academic_year, D.CourseOffering.semester).filter(D.CourseOffering.tenant_id == tenant).distinct().all():
        if value and 1 <= value <= 20:
            semester_numbers.add(int(value))
    added = 0
    try:
        for name in sorted(years):
            year = s.query(D.AcademicYear).filter_by(tenant_id=tenant, name=name).first()
            if not year:
                year = D.AcademicYear(id=uid(), tenant_id=tenant, name=name, is_active=True)
                s.add(year); s.flush(); added += 1
            existing = {number for (number,) in s.query(D.Semester.sequence).filter_by(tenant_id=tenant, academic_year_id=year.id).all()}
            for number in sorted(semester_numbers - existing):
                s.add(D.Semester(id=uid(), tenant_id=tenant, academic_year_id=year.id,
                                 name=f"Semester {number}", sequence=number, is_active=True)); added += 1
        for model, names in ((D.Batch, batches), (D.StudentType, student_types)):
            existing = {name for (name,) in s.query(model.name).filter_by(tenant_id=tenant).all()}
            for name in sorted(names - existing):
                s.add(model(id=uid(), tenant_id=tenant, name=name, is_active=True)); added += 1
        # New institute databases start empty. Starter heads supply selectable
        # categories without creating amounts, invoices, or mandatory charges.
        if not s.query(D.FeeHead.id).filter_by(tenant_id=tenant).first():
            starter_heads = (("TUITION", "Tuition"), ("EXAM", "Exam"), ("LIBRARY", "Library"),
                             ("HOSTEL", "Hostel"), ("TRANSPORT", "Transport"), ("LAB", "Lab"),
                             ("DEVELOPMENT", "Development"), ("ADMISSION", "Admission"), ("OTHER", "Other"))
            for order, (code, name) in enumerate(starter_heads, 1):
                s.add(D.FeeHead(id=uid(), tenant_id=tenant, code=code, name=name, category=code,
                                is_mandatory=False, is_active=True, display_order=order,
                                created_by=ctx["sub"], updated_by=ctx["sub"]))
                added += 1
        if added:
            write_audit(s, ctx["sub"], ctx["sub"], ctx["office_n"], "fee.references.sync", "fee_references", "", "updated", f"Added {added} references from institute records")
        else:
            s.rollback()
    except IntegrityError:
        s.rollback()
        raise HTTPException(409, "Fee reference data changed concurrently; refresh and try again")
    return {"added": added}


@router.get("/fees/heads")
def list_fee_heads(include_inactive: bool = False, ctx=Depends(auth), s=Depends(db)):
    _fee_setup_gate(s, ctx, "view")
    query = s.query(D.FeeHead)
    if not include_inactive: query = query.filter(D.FeeHead.is_active == True)
    return {"heads": [_fee_head_payload(x) for x in query.order_by(D.FeeHead.display_order, D.FeeHead.name).all()]}


@router.post("/fees/heads")
def create_fee_head(body: FeeHeadIn, ctx=Depends(auth), s=Depends(db)):
    _fee_setup_gate(s, ctx, "create")
    code = body.code.strip().upper(); name = body.name.strip()
    if s.query(D.FeeHead).filter(D.FeeHead.code == code).first(): raise HTTPException(409, "Fee head code already exists")
    now = datetime.utcnow(); row = D.FeeHead(id=uid(), tenant_id=TENANT, code=code, name=name, description=body.description,
        category=body.category, is_mandatory=body.is_mandatory, display_order=body.display_order, created_at=now, updated_at=now, created_by=ctx["sub"], updated_by=ctx["sub"])
    s.add(row); s.commit(); write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "fee_head.create", f"fee_head:{row.id}", "", "active", f"Created fee head {code}")
    return {"head": _fee_head_payload(row)}


@router.put("/fees/heads/{head_id}")
def update_fee_head(head_id: str, body: FeeHeadIn, ctx=Depends(auth), s=Depends(db)):
    _fee_setup_gate(s, ctx, "edit"); row = s.get(D.FeeHead, head_id)
    if not row: raise HTTPException(404, "Fee head not found")
    code = body.code.strip().upper(); existing = s.query(D.FeeHead).filter(D.FeeHead.code == code, D.FeeHead.id != head_id).first()
    if existing: raise HTTPException(409, "Fee head code already exists")
    row.code, row.name, row.description, row.category = code, body.name.strip(), body.description, body.category
    row.is_mandatory, row.display_order, row.updated_by, row.updated_at = body.is_mandatory, body.display_order, ctx["sub"], datetime.utcnow()
    s.commit(); write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "fee_head.update", f"fee_head:{row.id}", "", "updated", f"Updated fee head {code}")
    return {"head": _fee_head_payload(row)}


@router.patch("/fees/heads/{head_id}/status")
def set_fee_head_status(head_id: str, body: FeeHeadStatusIn, ctx=Depends(auth), s=Depends(db)):
    _fee_setup_gate(s, ctx, "edit"); row = s.get(D.FeeHead, head_id)
    if not row: raise HTTPException(404, "Fee head not found")
    row.is_active, row.updated_by, row.updated_at = body.is_active, ctx["sub"], datetime.utcnow(); s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "fee_head.status", f"fee_head:{row.id}", "", "active" if body.is_active else "inactive", f"Changed fee head status")
    return {"head": _fee_head_payload(row)}


@router.get("/fee-structures")
def list_fee_structures(academic_year_id: str = "", semester_id: str = "", campus_id: str = "", program_id: str = "", batch_id: str = "", student_type_id: str = "", status: str = "", ctx=Depends(auth), s=Depends(db)):
    _fee_setup_gate(s, ctx, "view"); query = s.query(D.FeeStructure)
    for field, value in ((D.FeeStructure.academic_year_id, academic_year_id), (D.FeeStructure.semester_id, semester_id), (D.FeeStructure.campus_id, campus_id), (D.FeeStructure.program_id, program_id), (D.FeeStructure.batch_id, batch_id), (D.FeeStructure.student_type_id, student_type_id), (D.FeeStructure.status, status)):
        if value: query = query.filter(field == value)
    rows = query.order_by(desc(D.FeeStructure.updated_at)).all()
    _sync_fee_structure_workflow_status(s, rows)
    return {"structures": [_fee_structure_payload(s, x) for x in rows]}


@router.get("/fee-structures/{structure_id}")
def get_fee_structure(structure_id: str, ctx=Depends(auth), s=Depends(db)):
    _fee_setup_gate(s, ctx, "view"); row = s.get(D.FeeStructure, structure_id)
    if not row: raise HTTPException(404, "Fee structure not found")
    _sync_fee_structure_workflow_status(s, [row])
    return {"structure": _fee_structure_payload(s, row)}


@router.get("/fee-structures/{structure_id}/affected-students")
def fee_structure_affected_students(structure_id: str, ctx=Depends(auth), s=Depends(db)):
    """Students and invoices created by a published fee structure."""
    _fee_setup_gate(s, ctx, "view")
    row = s.get(D.FeeStructure, structure_id)
    if not row:
        raise HTTPException(404, "Fee structure not found")
    students = {student.id: student for student in s.query(D.Student).all()}
    invoices = (s.query(D.FeeInvoice)
                .filter(D.FeeInvoice.fee_structure_id == row.id)
                .order_by(D.FeeInvoice.student_id, D.FeeInvoice.due_date, D.FeeInvoice.id)
                .all())
    grouped = {}
    for invoice in invoices:
        student = students.get(invoice.student_id)
        if not student:
            continue
        item = grouped.setdefault(student.id, {
            "student_id": student.id, "roll_no": student.roll_no, "name": student.name,
            "email": student.email, "section": student.section, "semester": student.semester,
            "student_type": student.student_type, "invoiced": 0, "paid": 0,
            "balance": 0, "invoice_count": 0, "status": "due",
        })
        item["invoiced"] += float(invoice.amount or 0)
        item["paid"] += float(invoice.paid or 0)
        item["balance"] += float((invoice.amount or 0) - (invoice.paid or 0))
        item["invoice_count"] += 1
    for item in grouped.values():
        item["status"] = "paid" if item["balance"] <= 0 else ("partial" if item["paid"] else "due")
    return {"structure": _fee_structure_payload(s, row), "students": list(grouped.values()),
            "student_count": len(grouped), "invoice_count": len(invoices)}


def _fee_structure_matching_students(s, row):
    campus, batch, student_type = s.get(D.Campus, row.campus_id), s.get(D.Batch, row.batch_id), s.get(D.StudentType, row.student_type_id)
    semester = s.get(D.Semester, row.semester_id)
    if not campus or not batch or not student_type or not semester:
        raise HTTPException(409, "Fee structure references are incomplete; revise the draft before continuing")
    return s.query(D.Student).filter(
        D.Student.tenant_id == row.tenant_id,
        D.Student.program_id == row.program_id,
        D.Student.batch == batch.name,
        D.Student.campus == campus.name,
        D.Student.student_type == student_type.name,
        D.Student.semester == semester.sequence,
        D.Student.status.in_(("active", "provisional")),
    ).all()


def _apply_fee_structure_to_students(s, row, lines, students):
    """Idempotently ensure invoices and roll-number accounts for matching students."""
    created = 0
    accounts_created = 0
    for student in students:
        accounts_created += int(_ensure_student_portal_account(s, student))
        for line in lines:
            term = f"{row.academic_year_id}:{row.semester_id}:line:{line.id}"
            existing = s.query(D.FeeInvoice.id).filter(
                D.FeeInvoice.student_id == student.id,
                D.FeeInvoice.fee_structure_id == row.id,
                D.FeeInvoice.term == term,
            ).first()
            if existing:
                continue
            s.add(D.FeeInvoice(
                id=uid(), tenant_id=row.tenant_id, student_id=student.id,
                term=term, amount=float(line.amount), paid=0, status="due",
                due_date=line.due_date, fee_structure_id=row.id,
            ))
            created += 1
    return created, accounts_created


@router.get("/fee-structures/{structure_id}/impact-preview")
def fee_structure_impact_preview(structure_id: str, ctx=Depends(auth), s=Depends(db)):
    """Non-mutating preflight for Finance before submitting or publishing a structure."""
    _fee_setup_gate(s, ctx, "view")
    row = s.get(D.FeeStructure, structure_id)
    if not row or row.tenant_id != ctx["tenant_id"]:
        raise HTTPException(404, "Fee structure not found")
    lines = s.query(D.FeeStructureLine).filter(D.FeeStructureLine.fee_structure_id == row.id).all()
    students = _fee_structure_matching_students(s, row)
    existing = s.query(D.FeeInvoice).filter(D.FeeInvoice.fee_structure_id == row.id).count()
    return {"structure": _fee_structure_payload(s, row), "eligible_students": len(students),
            "fee_lines": len(lines), "gross_total": float(sum(Decimal(str(line.amount or 0)) for line in lines)),
            "projected_invoices": len(students) * len(lines), "existing_invoices": existing,
            "new_invoices_if_published": max(0, len(students) * len(lines) - existing)}


def _save_fee_structure(s, row, body, ctx):
    _validate_fee_structure(s, body, row.id if row else None)
    now = datetime.utcnow()
    program = s.get(D.Program, body.program_id)
    year = s.get(D.AcademicYear, body.academic_year_id)
    semester = s.get(D.Semester, body.semester_id)
    batch = s.get(D.Batch, body.batch_id)
    student_type = s.get(D.StudentType, body.student_type_id)
    generated_name = f"{program.code if program else body.program_id} · {year.name if year else body.academic_year_id} · {semester.name if semester else body.semester_id} · {student_type.name if student_type else body.student_type_id}"
    generated_code = slug(f"{program.code if program else body.program_id}-{batch.name if batch else body.batch_id}-{semester.sequence if semester else body.semester_id}-{student_type.name if student_type else body.student_type_id}-v{body.version}").upper()
    name = (body.name or "").strip() or generated_name
    code = (body.code or "").strip().upper() or generated_code
    if not row and s.query(D.FeeStructure).filter(D.FeeStructure.code == code).first():
        code = f"{code}-{uid()[:4].upper()}"
    if not row:
        row = D.FeeStructure(id=uid(), tenant_id=TENANT, status="DRAFT", created_by=ctx["sub"], created_at=now)
        s.add(row)
    for field in ("name", "code", "academic_year_id", "semester_id", "campus_id", "program_id", "batch_id", "student_type_id", "version", "effective_from", "effective_to", "description", "notes"):
        setattr(row, field, getattr(body, field))
    row.name, row.code = name, code
    row.updated_by, row.updated_at = ctx["sub"], now
    s.flush()
    s.query(D.FeeStructureLine).filter(D.FeeStructureLine.fee_structure_id == row.id).delete(synchronize_session=False)
    for line in body.lines:
        s.add(D.FeeStructureLine(id=uid(), fee_structure_id=row.id, fee_head_id=line.fee_head_id, amount=line.amount,
              installment_no=line.installment_no, installment_name=line.installment_name, due_date=line.due_date,
              is_mandatory=line.is_mandatory, description=line.description, created_at=now, updated_at=now))
    return row


@router.post("/fee-structures")
def create_fee_structure(body: FeeStructureIn, ctx=Depends(auth), s=Depends(db)):
    _fee_setup_gate(s, ctx, "create")
    try:
        row = _save_fee_structure(s, None, body, ctx); s.commit()
    except HTTPException: s.rollback(); raise
    except Exception: s.rollback(); raise HTTPException(409, "Could not save fee structure; check uniqueness and references")
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "fee_structure.create", f"fee_structure:{row.id}", "", "DRAFT", f"Created draft {row.code}")
    return {"structure": _fee_structure_payload(s, row)}


@router.put("/fee-structures/{structure_id}")
def update_fee_structure(structure_id: str, body: FeeStructureIn, ctx=Depends(auth), s=Depends(db)):
    _fee_setup_gate(s, ctx, "edit"); row = s.get(D.FeeStructure, structure_id)
    if not row: raise HTTPException(404, "Fee structure not found")
    if row.status not in {"DRAFT", "RETURNED"}: raise HTTPException(409, "Only DRAFT or RETURNED fee structures can be edited")
    try:
        previous_status = row.status
        if row.status == "RETURNED":
            row.status, row.workflow_id = "DRAFT", ""
        row = _save_fee_structure(s, row, body, ctx); s.commit()
    except HTTPException: s.rollback(); raise
    except Exception: s.rollback(); raise HTTPException(409, "Could not update fee structure; check uniqueness and references")
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "fee_structure.update", f"fee_structure:{row.id}", previous_status, "DRAFT", f"Updated draft {row.code}")
    return {"structure": _fee_structure_payload(s, row)}


@router.post("/fee-structures/{structure_id}/submit")
def submit_fee_structure(structure_id: str, ctx=Depends(auth), s=Depends(db)):
    _fee_setup_gate(s, ctx, "edit")
    row = s.get(D.FeeStructure, structure_id)
    if not row:
        raise HTTPException(404, "Fee structure not found")
    if row.status != "DRAFT":
        raise HTTPException(409, "Only DRAFT fee structures can be submitted")
    if not s.query(D.FeeStructureLine).filter(D.FeeStructureLine.fee_structure_id == row.id).first():
        raise HTTPException(422, "A fee structure must contain at least one fee line")
    campus = s.get(D.Campus, row.campus_id)
    if not campus:
        raise HTTPException(409, "Fee structure campus is missing; revise the draft before submitting")
    wf = WorkflowInstance(id=uid(), tenant_id=TENANT, process_key="fee_structure",
                          label="Fee structure approval", office_n=22,
                          title=f"Approve fee structure: {row.name}", state="submitted",
                          initiator_id=ctx["sub"], initiator_name=actor_name(s, ctx),
                          source_type="fee_structure", source_id=row.id,
                          # A fee structure applies to its selected campus.  The Finance
                          # Manager may have university scope, but the Principal must be
                          # able to approve the campus-level request.
                          current_stage=1, scope_level="campus", scope_ref=campus.name)
    s.add(wf); s.flush(); row.workflow_id = wf.id; row.status = "SUBMITTED"; row.updated_by = ctx["sub"]; row.updated_at = datetime.utcnow(); s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "fee_structure.submit", f"fee_structure:{row.id}", "DRAFT", "SUBMITTED", "Submitted for approval")
    return {"structure": _fee_structure_payload(s, row), "workflow_id": wf.id}


@router.post("/fee-structures/{structure_id}/publish")
def publish_fee_structure(structure_id: str, ctx=Depends(auth), s=Depends(db)):
    """Publish a reviewed structure and apply its installments to matching students.

    Existing invoices linked to this structure are reused, so retries cannot create duplicates.
    """
    _fee_setup_gate(s, ctx, "edit")
    row = s.query(D.FeeStructure).filter_by(id=structure_id, tenant_id=ctx["tenant_id"]).with_for_update().first()
    if not row:
        raise HTTPException(404, "Fee structure not found")
    if row.status == "DRAFT" and not is_operational_superadmin(ctx):
        raise HTTPException(409, "Fee structure must be approved before publishing")
    if row.status == "PUBLISHED":
        lines = s.query(D.FeeStructureLine).filter(D.FeeStructureLine.fee_structure_id == row.id).all()
        students = _fee_structure_matching_students(s, row)
        created, accounts_created = _apply_fee_structure_to_students(s, row, lines, students)
        if created or accounts_created:
            write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "fee_structure.sync",
                        f"fee_structure:{row.id}", "PUBLISHED", "PUBLISHED",
                        f"Applied {created} invoices to {len(students)} matching students")
        return {"structure": _fee_structure_payload(s, row), "matched_students": len(students),
                "invoices_created": created, "student_accounts_created": accounts_created}
    if row.status != "APPROVED" and not (row.status == "DRAFT" and is_operational_superadmin(ctx)):
        raise HTTPException(409, "Only APPROVED fee structures can be published")
    lines = s.query(D.FeeStructureLine).filter(D.FeeStructureLine.fee_structure_id == row.id).all()
    if not lines:
        raise HTTPException(422, "A fee structure must contain at least one fee line")
    students = _fee_structure_matching_students(s, row)
    created, accounts_created = _apply_fee_structure_to_students(s, row, lines, students)
    previous_status = row.status
    row.status = "PUBLISHED"
    row.updated_by, row.updated_at = ctx["sub"], datetime.utcnow()
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "fee_structure.publish",
                f"fee_structure:{row.id}", previous_status, "PUBLISHED",
                f"Applied fee structure to {len(students)} matching students")
    return {"structure": _fee_structure_payload(s, row), "matched_students": len(students),
            "invoices_created": created, "student_accounts_created": accounts_created}


# --------------------------------------------------------------------------- #
#  LIBRARY
# --------------------------------------------------------------------------- #
@router.get("/library/books")
def list_books(q: str = "", ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "library", "view")[0])
    query = s.query(D.Book).filter_by(tenant_id=ctx["tenant_id"])
    if q:
        like = f"%{q}%"
        query = query.filter((D.Book.title.ilike(like)) | (D.Book.author.ilike(like)))
    rows = query.all()
    return {"books": [{"id": b.id, "isbn": b.isbn, "title": b.title, "author": b.author,
                       "category": b.category, "total": b.copies_total,
                       "available": b.copies_available} for b in rows],
            "can_issue": can(s, ctx, "library", "issue"),
            "can_add": can(s, ctx, "library", "add_book")}


class BookCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    author: str = Field(min_length=1, max_length=200)
    category: str = Field(default="", max_length=100)
    isbn: str = Field(default="", max_length=30)
    copies_total: int = Field(ge=1, le=10000)


@router.post("/library/books", status_code=201)
def create_book(body: BookCreate, ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "library", "add_book")[0])
    title, author = body.title.strip(), body.author.strip()
    if not title or not author:
        raise HTTPException(422, "Title and author are required")
    book = D.Book(id=uid(), tenant_id=ctx["tenant_id"], title=title, author=author,
                  category=body.category.strip(), isbn=body.isbn.strip(),
                  copies_total=body.copies_total, copies_available=body.copies_total)
    s.add(book)
    write_audit(s, ctx["sub"], ctx["sub"], ctx["office_n"], "library.add_book",
                f"book:{book.id}", "", "available", title)
    return {"id": book.id}


@router.get("/library/loans")
def list_loans(ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "library", "view")[0])
    book_map = {b.id: b.title for b in s.query(D.Book).all()}
    rows = s.query(D.BookLoan).filter(D.BookLoan.returned == False).all()
    out = []
    for l in rows:
        overdue = l.due_on and l.due_on < date.today()
        out.append({"id": l.id, "book": book_map.get(l.book_id, ""),
                    "borrower": l.borrower_name or l.borrower,
                    "issued_on": l.issued_on.isoformat() if l.issued_on else "",
                    "due_on": l.due_on.isoformat() if l.due_on else "",
                    "overdue": bool(overdue)})
    return {"loans": out, "can_return": can(s, ctx, "library", "return")}


class IssueBookIn(BaseModel):
    book_id: str
    borrower: str
    borrower_name: str = ""


@router.post("/library/issue")
def issue_book(body: IssueBookIn, ctx=Depends(auth), s=Depends(db)):
    dec, verb = gate(s, ctx, "library", "issue")
    require(dec)
    b = s.query(D.Book).get(body.book_id)
    if not b:
        raise HTTPException(404, "Book not found")
    if b.copies_available < 1:
        raise HTTPException(409, "No copies available")
    b.copies_available -= 1
    student = (s.query(D.Student)
               .filter(or_(D.Student.id == body.borrower, D.Student.roll_no == body.borrower))
               .first())
    s.add(D.BookLoan(id=uid(), tenant_id=TENANT, book_id=b.id, borrower=body.borrower,
                     student_id=student.id if student else None,
                     borrower_name=body.borrower_name, issued_on=date.today(),
                     due_on=date.today() + timedelta(days=14), returned=False))
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "library.issue",
                f"book:{b.id}", "", "issued", f"Issued '{b.title}' to {body.borrower}")
    return {"status": "issued", "decision": dec.as_dict()}


@router.post("/library/return/{loan_id}")
def return_book(loan_id: str, ctx=Depends(auth), s=Depends(db)):
    dec, verb = gate(s, ctx, "library", "return")
    require(dec)
    l = s.query(D.BookLoan).get(loan_id)
    if not l or l.returned:
        raise HTTPException(404, "Loan not found or already returned")
    l.returned = True
    b = s.query(D.Book).get(l.book_id)
    if b:
        b.copies_available += 1
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "library.return",
                f"loan:{loan_id}", "issued", "returned", "Book returned")
    return {"status": "returned", "decision": dec.as_dict()}


# --------------------------------------------------------------------------- #
#  HR: leave + jobs
# --------------------------------------------------------------------------- #
@router.get("/hr/leave")
def list_leave(ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "hr", "view")[0])
    rows = s.query(D.LeaveRequest).filter(D.LeaveRequest.tenant_id == ctx.get("tenant_id", TENANT))
    if ctx.get("office_n") == 4:
        staff_ids = [row.id for row in s.query(D.StaffMember.id).filter(D.StaffMember.tenant_id == ctx["tenant_id"], D.StaffMember.campus == _principal_campus(ctx)).all()]
        rows = rows.filter(D.LeaveRequest.staff_id.in_(staff_ids)) if staff_ids else rows.filter(False)
    rows = rows.order_by(desc(D.LeaveRequest.id)).all()
    return {"leave": [{"id": l.id, "staff": l.staff_name, "kind": l.kind,
                       "from": l.from_date.isoformat(), "to": l.to_date.isoformat(),
                       "days": l.days, "reason": l.reason, "status": l.status}
                      for l in rows],
            "can_approve": can(s, ctx, "hr", "approve_leave")}


@router.get("/hr/jobs")
def list_jobs(ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "hr", "view")[0])
    rows = s.query(D.JobPosting).filter(D.JobPosting.tenant_id == ctx.get("tenant_id", TENANT)).all()
    return {"jobs": [{"id": j.id, "title": j.title, "dept": j.dept, "kind": j.kind,
                      "openings": j.openings, "status": j.status} for j in rows],
              "can_post": can(s, ctx, "hr", "post_job")}


@router.get("/faculty-staff")
def faculty_staff(q: str = "", dept: str = "", kind: str = "", designation: str = "", status: str = "", page: int = Query(1, ge=1), page_size: int = Query(20, ge=10, le=100), ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "hr", "view")[0])
    query = s.query(D.StaffMember).filter(D.StaffMember.tenant_id == ctx.get("tenant_id", TENANT))
    if ctx.get("office_n") in {3, 4}:
        query = query.filter(D.StaffMember.campus == _principal_campus(ctx))
    if q:
        like = f"%{q}%"; query = query.filter((D.StaffMember.name.ilike(like)) | (D.StaffMember.emp_id.ilike(like)) | (D.StaffMember.email.ilike(like)))
    if dept:
        department = s.query(D.Department).filter(D.Department.code == dept).first()
        if department: query = query.filter(D.StaffMember.dept_id == department.id)
    today = date.today()
    on_leave_ids = [row[0] for row in s.query(D.LeaveRequest.staff_id).filter(D.LeaveRequest.status == "approved", D.LeaveRequest.from_date <= today, D.LeaveRequest.to_date >= today).all()]
    if kind == "teaching": query = query.filter(D.StaffMember.designation.ilike("%professor%"))
    if kind == "non_teaching": query = query.filter(~D.StaffMember.designation.ilike("%professor%"))
    if kind == "on_leave": query = query.filter(D.StaffMember.id.in_(on_leave_ids))
    if designation: query = query.filter(D.StaffMember.designation == designation)
    if status: query = query.filter(D.StaffMember.status == status)
    total = query.count(); rows = query.order_by(D.StaffMember.emp_id).offset((page - 1) * page_size).limit(page_size).all()
    departments = {row.id: row for row in s.query(D.Department).all()}
    all_rows = s.query(D.StaffMember).filter(D.StaffMember.tenant_id == ctx.get("tenant_id", TENANT))
    if ctx.get("office_n") in {3, 4}:
        all_rows = all_rows.filter(D.StaffMember.campus == _principal_campus(ctx))
    all_rows = all_rows.all()
    teaching = sum(1 for row in all_rows if "professor" in (row.designation or "").lower())
    administrative = sum(1 for row in all_rows if any(token in (row.designation or "").lower() for token in ("admin", "manager", "officer", "director", "registrar")))
    support = max(0, len(all_rows) - teaching - administrative)
    return {"staff": [{"id": row.id, "employee_id": row.emp_id, "name": row.name, "email": row.email, "department": departments[row.dept_id].name if row.dept_id in departments else "Administration", "department_code": departments[row.dept_id].code if row.dept_id in departments else "", "designation": row.designation, "type": "Teaching" if "professor" in (row.designation or "").lower() else "Non-Teaching", "status": row.status, "campus": row.campus, "on_leave": row.id in on_leave_ids} for row in rows], "total": total, "page": page, "page_size": page_size, "total_pages": max(1, (total + page_size - 1) // page_size), "summary": {"total": len(all_rows), "faculty": teaching, "administrative": administrative, "support": support, "teaching": teaching, "non_teaching": len(all_rows)-teaching, "on_leave": len(on_leave_ids), "vacancies": None}, "departments": [{"code": d.code, "name": d.name} for d in departments.values() if s.query(D.StaffMember).filter(D.StaffMember.tenant_id == ctx.get("tenant_id", TENANT), D.StaffMember.campus == _principal_campus(ctx) if ctx.get("office_n") in {3,4} else True, D.StaffMember.dept_id == d.id).count()], "designations": sorted(set(row.designation for row in all_rows if row.designation)), "statuses": sorted(set(row.status for row in all_rows if row.status))}


@router.get("/faculty-staff/{staff_id}")
def faculty_profile(staff_id: str, ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "hr", "view")[0])
    row = s.query(D.StaffMember).get(staff_id)
    if not row: raise HTTPException(404, "Faculty or staff member not found")
    department = s.query(D.Department).get(row.dept_id)
    sections = s.query(D.Section).filter(D.Section.faculty_person_id == row.id).all()
    students = sum(s.query(D.Enrollment).filter(D.Enrollment.section_id == section.id, D.Enrollment.status == "enrolled").count() for section in sections)
    leave = s.query(D.LeaveRequest).filter(D.LeaveRequest.staff_id == row.id).order_by(D.LeaveRequest.from_date.desc()).all()
    return {"staff": {"id": row.id, "employee_id": row.emp_id, "name": row.name, "email": row.email, "department": department.name if department else "Administration", "designation": row.designation, "type": "Teaching" if "professor" in (row.designation or "").lower() else "Non-Teaching", "status": row.status, "campus": row.campus, "date_joined": row.date_joined.isoformat() if row.date_joined else None, "classes": len(sections), "students": students}, "sections": [{"code": section.section_code, "term": section.term, "schedule": section.schedule, "room": section.room} for section in sections], "leave": [{"kind": item.kind, "from": item.from_date.isoformat(), "to": item.to_date.isoformat(), "days": item.days, "status": item.status, "reason": item.reason} for item in leave]}


class LeaveDecisionIn(BaseModel):
    leave_id: str
    action: str  # approve / reject


@router.post("/hr/leave/decide")
def decide_leave(body: LeaveDecisionIn, ctx=Depends(auth), s=Depends(db)):
    act = "approve_leave" if body.action == "approve" else "reject_leave"
    dec, verb = gate(s, ctx, "hr", act)
    require(dec)
    l = s.query(D.LeaveRequest).get(body.leave_id)
    if not l:
        raise HTTPException(404, "Leave request not found")
    l.status = "approved" if body.action == "approve" else "rejected"
    l.decided_by = actor_name(s, ctx)
    s.commit()
    write_audit(s, ctx["sub"], l.decided_by, ctx["office_n"], f"leave.{body.action}",
                f"leave:{l.id}", "pending", l.status, f"{body.action} {l.staff_name}'s leave")
    return {"status": l.status, "decision": dec.as_dict()}


# --------------------------------------------------------------------------- #
#  PROCUREMENT / ASSETS
# --------------------------------------------------------------------------- #
@router.get("/assets")
def list_assets(q: str = "", category: str = "", status: str = "", ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "assets", "view")[0])
    scope_query = s.query(D.Asset).filter(D.Asset.tenant_id == ctx.get("tenant_id", TENANT))
    campus = None
    if ctx.get("office_n") == 3:
        campus = _campus_head_scope(s, ctx)
        scope_query = scope_query.filter(D.Asset.campus_scope_id == campus.id)
    query = scope_query
    if q:
        like = f"%{q}%"
        query = query.filter((D.Asset.tag.ilike(like)) | (D.Asset.name.ilike(like)) | (D.Asset.location.ilike(like)))
    if category:
        query = query.filter(D.Asset.category == category)
    if status:
        query = query.filter(D.Asset.status == status)
    rows = query.order_by(D.Asset.tag).all()
    all_rows = scope_query.order_by(D.Asset.tag).all()
    if campus and not all_rows:
        return {"summary": {}, "assets": [], "category_summary": [], "data_status": "unavailable",
                "reason": "Campus-scoped infrastructure data is unavailable."}
    return {"assets": [{"id": a.id, "tag": a.tag, "name": a.name, "category": a.category,
                        "location": a.location, "status": a.status, "value": a.value}
                       for a in rows],
            "categories": sorted({a.category for a in all_rows if a.category}),
            "statuses": sorted({a.status for a in all_rows if a.status}),
            "summary": {"total": len(all_rows), "book_value": sum(a.value or 0 for a in all_rows),
                        "in_service": sum(a.status == "in-service" for a in all_rows),
                        "maintenance": sum(a.status == "maintenance" for a in all_rows)},
            "category_summary": [], "can_add": False if campus else can(s, ctx, "assets", "add"),
            "campus_scope_id": campus.id if campus else None, "data_status": "available"}


@router.get("/procurement")
def procurement(ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "procurement", "view")[0])
    # Principal oversight needs the full tenant asset register; assets do not
    # presently store campus-specific fields, so campus filtering would hide
    # valid records from the principal inventory views.
    assets = s.query(D.Asset).filter(D.Asset.tenant_id == ctx["tenant_id"])
    assets = assets.order_by(D.Asset.id.desc()).all()
    requests = (s.query(WorkflowInstance)
                .filter(WorkflowInstance.tenant_id == ctx["tenant_id"],
                        WorkflowInstance.process_key == "purchase_request")
                .order_by(WorkflowInstance.updated_at.desc()).all())
    return {"assets": [{"id": a.id, "tag": a.tag, "item": a.name, "category": a.category,
                         "location": a.location, "value": a.value, "status": a.status} for a in assets],
            "requisitions": [{"id": item.id, "title": item.title, "amount": item.amount,
                               "state": item.state, "escalated": item.escalated,
                               "initiator": item.initiator_name, "updated_at": item.updated_at.isoformat()}
                              for item in requests],
            "purchase_orders": []}


# --------------------------------------------------------------------------- #
#  HOSTEL / TRANSPORT
# --------------------------------------------------------------------------- #
@router.get("/hostel")
def hostel(ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "hostel", "view")[0])
    rooms = s.query(D.HostelRoom).all()
    allocs = s.query(D.HostelAllocation).filter(D.HostelAllocation.status == "requested").all()
    admission_requests = s.query(D.AdmissionServiceRequest).filter_by(department="HOSTEL", status="requested").all()
    cap = sum(r.capacity for r in rooms)
    occ = sum(r.occupied for r in rooms)
    return {"summary": {"rooms": len(rooms), "capacity": cap, "occupied": occ,
                        "vacant": cap - occ},
            "requests": ([{"id": a.id, "student": a.student_name, "status": a.status,
                           "source": "student", "campus": "", "section": "", "group": ""} for a in allocs] +
                         [{"id": a.id, "student": a.applicant_name, "status": a.status,
                           "source": "admission", "campus": a.campus, "section": a.section_code,
                           "group": a.group_name} for a in admission_requests]),
            "can_allocate": can(s, ctx, "hostel", "allocate")}


@router.post("/hostel/allocate/{alloc_id}")
def allocate_hostel(alloc_id: str, ctx=Depends(auth), s=Depends(db)):
    dec, verb = gate(s, ctx, "hostel", "allocate")
    require(dec)
    a = s.query(D.HostelAllocation).get(alloc_id)
    admission_request = None if a else s.query(D.AdmissionServiceRequest).get(alloc_id)
    if not a and (not admission_request or admission_request.department != "HOSTEL"):
        raise HTTPException(404, "Request not found")
    if admission_request: admission_request.status = "allocated"
    else: a.status = "allocated"
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "hostel.allocate",
                f"alloc:{alloc_id}", "requested", "allocated", f"Allocated room to {(a.student_name if a else admission_request.applicant_name)}")
    return {"status": "allocated", "decision": dec.as_dict()}


class TransportRouteIn(BaseModel):
    name: str
    route_code: str = ""
    vehicle_no: str = ""
    seats: int = Field(40, ge=1, le=200)

class TransportStopIn(BaseModel):
    route_id: str
    name: str
    sequence: int = Field(1, ge=1)
    address: str = ""
    pickup_time: str = ""
    drop_time: str = ""
    latitude: float | None = None
    longitude: float | None = None

class TransportVehicleIn(BaseModel):
    number: str = ""
    vehicle_number: str = ""
    kind: str = "Bus"
    capacity: int = Field(40, ge=1, le=200)
    status: str = "available"
    driver_id: str | None = None

class TransportDriverIn(BaseModel):
    name: str
    employee_id: str = ""
    phone: str = ""
    license_no: str = ""
    license_number: str = ""
    license_expiry: date | None = None
    vehicle_id: str | None = None

class TransportRequestIn(BaseModel):
    route_id: str
    stop_id: str = ""
    pickup_stop_id: str = ""

class TransportAllocationIn(BaseModel):
    student_id: str
    route_id: str
    stop_id: str = ""
    pickup_stop_id: str = ""
    vehicle_id: str
    driver_id: str | None = None

def _transport_bundle(s):
    routes = s.query(D.TransportRoute).filter(D.TransportRoute.status != "inactive").all()
    vehicles = s.query(D.TransportVehicle).all()
    drivers = s.query(D.TransportDriver).all()
    reqs = s.query(D.TransportRequest).order_by(desc(D.TransportRequest.created_at)).all()
    allocs = s.query(D.TransportAllocation).filter(D.TransportAllocation.status == "active").all()
    students = s.query(D.Student).filter(D.Student.status == "active").all()
    student_map = {x.id: x for x in students}
    route_map = {x.id: x for x in routes}
    vehicle_map = {x.id: x for x in vehicles}
    driver_map = {x.id: x for x in drivers}
    def stop_id(body): return body.stop_id or body.pickup_stop_id
    def allocation_driver(a):
        vehicle = vehicle_map.get(a.vehicle_id)
        driver_id = a.driver_id or (vehicle.driver_id if vehicle else None)
        return driver_id, driver_map.get(driver_id)
    def allocation_payload(a):
        student = student_map.get(a.student_id)
        vehicle = vehicle_map.get(a.vehicle_id)
        driver_id, driver = allocation_driver(a)
        stop = s.get(D.TransportStop, a.stop_id)
        route = route_map.get(a.route_id)
        return {"id": a.id, "student_id": a.student_id, "student_name": student.name if student else a.student_id,
                "roll_no": student.roll_no if student else "", "route_id": a.route_id,
                "route": route.name if route else a.route_id, "stop_id": a.stop_id,
                "pickup_stop_id": a.stop_id, "pickup": stop.name if stop else "",
                "vehicle_id": a.vehicle_id, "vehicle": vehicle.number if vehicle else a.vehicle_id,
                "driver_id": driver_id, "driver": driver.name if driver else "", "status": a.status}
    return {
        "routes": [{"id": r.id, "name": r.name, "route_code": r.route_code or r.id[:6].upper(), "status": (r.status or "active").upper(), "vehicle_no": r.vehicle_no, "seats": r.seats,
                    "taken": sum(a.route_id == r.id for a in allocs),
                    "stops": [{"id": x.id, "name": x.name, "sequence": x.sequence, "address": x.address,
                               "pickup_time": x.pickup_time, "drop_time": x.drop_time,
                               "latitude": x.latitude, "longitude": x.longitude}
                              for x in s.query(D.TransportStop).filter(D.TransportStop.route_id == r.id).order_by(D.TransportStop.sequence).all()]}
                   for r in routes],
        "vehicles": [{"id": v.id, "number": v.number, "vehicle_number": v.number, "kind": v.kind, "vehicle_type": v.kind, "capacity": v.capacity,
                      "status": v.status, "occupied": sum(a.vehicle_id == v.id for a in allocs),
                      "driver_id": v.driver_id} for v in vehicles],
        "drivers": [{"id": d.id, "name": d.name, "employee_id": d.employee_id, "phone": d.phone,
                     "license_no": d.license_no, "license_expiry": d.license_expiry.isoformat() if d.license_expiry else "",
                     "status": d.status, "vehicle_id": next((v.id for v in vehicles if v.driver_id == d.id), None)} for d in drivers],
        "requests": [{"id": q.id, "student_id": q.student_id, "student_name": (s.get(D.Student, q.student_id).name if s.get(D.Student, q.student_id) else q.student_id), "student": (s.get(D.Student, q.student_id).name if s.get(D.Student, q.student_id) else q.student_id),
                      "route_id": q.route_id, "stop_id": q.stop_id, "pickup_stop_id": q.stop_id, "status": q.status.upper()} for q in reqs],
        "allocations": [allocation_payload(a) for a in allocs],
        "students": [{"id": x.id, "roll_no": x.roll_no, "name": x.name} for x in students],
    }

@router.get("/transport")
def transport(ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "transport", "view")[0])
    bundle = _transport_bundle(s)
    bundle["requests"].extend([
        {"id": request.id, "student": request.applicant_name, "student_name": request.applicant_name,
         "student_id": request.student_id, "route_id": "", "stop_id": "", "pickup_stop_id": "",
         "pickup_point": request.pickup_point, "status": request.status.upper(), "campus": request.campus,
         "section": request.section_code, "group": request.group_name, "source": "admission",
         "can_assign": bool(request.student_id)}
        for request in s.query(D.AdmissionServiceRequest).filter_by(department="TRANSPORT", status="requested").all()
    ])
    return bundle

@router.post("/transport/routes")
def create_transport_route(body: TransportRouteIn, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "transport", "add_route"); require(dec)
    name = body.name.strip()
    if not name:
        raise HTTPException(422, "Route name is required")
    route_code = body.route_code.strip().upper() or f"RTE-{uid().upper()[:6]}"
    if s.query(D.TransportRoute).filter(D.TransportRoute.tenant_id == TENANT, D.TransportRoute.route_code == route_code).first():
        raise HTTPException(409, "Route code already exists")
    row = D.TransportRoute(id=uid(), tenant_id=TENANT, name=name, route_code=route_code, vehicle_no=body.vehicle_no, seats=body.seats, status="active")
    s.add(row); s.commit(); return {"id": row.id, "decision": dec.as_dict()}

@router.post("/transport/stops")
def create_transport_stop(body: TransportStopIn, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "transport", "add_route"); require(dec)
    if not s.get(D.TransportRoute, body.route_id): raise HTTPException(404, "Route not found")
    row = D.TransportStop(id=uid(), tenant_id=TENANT, **body.model_dump())
    s.add(row); s.commit(); return {"id": row.id, "decision": dec.as_dict()}

@router.post("/transport/vehicles")
def create_transport_vehicle(body: TransportVehicleIn, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "transport", "assign"); require(dec)
    number = body.number or body.vehicle_number
    if not number: raise HTTPException(422, "Vehicle number is required")
    if s.query(D.TransportVehicle).filter(D.TransportVehicle.number == number).first(): raise HTTPException(409, "Vehicle number already exists")
    if body.driver_id and not s.get(D.TransportDriver, body.driver_id):
        raise HTTPException(404, "Driver not found")
    row = D.TransportVehicle(id=uid(), tenant_id=TENANT, number=number, kind=body.kind, capacity=body.capacity, status=(body.status or "available").lower(), driver_id=body.driver_id); s.add(row); s.commit(); return {"id": row.id, "decision": dec.as_dict()}

@router.post("/transport/drivers")
def create_transport_driver(body: TransportDriverIn, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "transport", "assign"); require(dec)
    phone = body.phone.strip()
    if not phone:
        raise HTTPException(422, "Driver phone number is required for login")
    username = phone.replace(" ", "")
    if s.query(User).filter(func.lower(User.username) == username.lower()).first():
        raise HTTPException(409, "A login account already exists for this phone number")
    vehicle = s.get(D.TransportVehicle, body.vehicle_id) if body.vehicle_id else None
    if body.vehicle_id and not vehicle:
        raise HTTPException(404, "Vehicle not found")
    if vehicle and vehicle.driver_id:
        raise HTTPException(409, "The selected vehicle already has a driver")
    driver_id, person_id, user_id = uid(), uid(), uid()
    s.add(Person(id=person_id, tenant_id=TENANT, name=body.name.strip(), email=f"{username}@icms.edu", contact=phone))
    s.add(User(id=user_id, tenant_id=TENANT, person_id=person_id, username=username,
               password_hash=pwhash("demo123"), status="active", mfa_enabled=False,
               office_n=31, role="Driver", scope_level="individual", scope_ref=driver_id))
    row = D.TransportDriver(id=driver_id, tenant_id=TENANT, name=body.name.strip(), employee_id=body.employee_id,
                            phone=phone, license_no=body.license_no or body.license_number,
                            license_expiry=body.license_expiry, user_id=user_id)
    s.add(row); s.commit()
    if vehicle:
        vehicle.driver_id = row.id
        s.commit()
    return {"id": row.id, "login": {"username": username, "password": "demo123"}, "decision": dec.as_dict()}

@router.post("/transport/requests")
def create_transport_request(body: TransportRequestIn, ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "transport", "view")[0])
    student = s.query(D.Student).filter(or_(D.Student.user_id == ctx["sub"], D.Student.id == ctx.get("scope_ref"))).first()
    if not student: raise HTTPException(403, "Student account required")
    if s.query(D.TransportRequest).filter(D.TransportRequest.student_id == student.id, D.TransportRequest.status == "pending").first(): raise HTTPException(409, "Request already pending")
    stop_id = body.stop_id or body.pickup_stop_id
    if not stop_id: raise HTTPException(422, "Pickup stop is required")
    row = D.TransportRequest(id=uid(), tenant_id=TENANT, student_id=student.id, route_id=body.route_id, stop_id=stop_id); s.add(row); s.commit(); return {"id": row.id, "status": row.status}

@router.post("/transport/allocations")
def create_transport_allocation(body: TransportAllocationIn, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "transport", "assign"); require(dec)
    v = s.get(D.TransportVehicle, body.vehicle_id) or s.query(D.TransportVehicle).filter(D.TransportVehicle.number == body.vehicle_id).first()
    # The UI historically used both ACTIVE and AVAILABLE (and older records
    # may use ASSIGNED). Only maintenance/inactive vehicles must be blocked;
    # assignment itself is a valid way to move an operational vehicle forward.
    if not v or (v.status or "").strip().lower() in ("maintenance", "inactive", "retired"): raise HTTPException(400, "Vehicle is not available")
    if s.query(D.TransportAllocation).filter(D.TransportAllocation.student_id == body.student_id, D.TransportAllocation.status == "active").first(): raise HTTPException(409, "Student already allocated")
    occupied = s.query(D.TransportAllocation).filter(D.TransportAllocation.vehicle_id == v.id, D.TransportAllocation.status == "active").count()
    if occupied >= v.capacity: raise HTTPException(400, "Vehicle has no available seats")
    stop_id = body.stop_id or body.pickup_stop_id
    row = D.TransportAllocation(id=uid(), tenant_id=TENANT, student_id=body.student_id, route_id=body.route_id, stop_id=stop_id, vehicle_id=body.vehicle_id, driver_id=body.driver_id); s.add(row); s.commit(); return {"id": row.id, "decision": dec.as_dict()}

@router.post("/transport/requests/{request_id}/approve")
def approve_transport_request(request_id: str, body: TransportAllocationIn, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "transport", "assign"); require(dec)
    q = s.get(D.TransportRequest, request_id)
    admission_request = None if q else s.query(D.AdmissionServiceRequest).filter_by(id=request_id, tenant_id=ctx["tenant_id"], department="TRANSPORT", status="requested").first()
    if q and q.status != "pending": raise HTTPException(409, "Transport request is no longer pending")
    if not q and not admission_request: raise HTTPException(404, "Pending transport request not found")
    student_id = q.student_id if q else admission_request.student_id
    if not student_id: raise HTTPException(409, "This admission transport request is awaiting the Admission Office's provisional student and class allocation")
    v = s.get(D.TransportVehicle, body.vehicle_id) or s.query(D.TransportVehicle).filter(D.TransportVehicle.number == body.vehicle_id).first()
    stop_id, route = body.stop_id or body.pickup_stop_id, s.get(D.TransportRoute, body.route_id)
    if not route or (route.status or "active").lower() == "inactive": raise HTTPException(422, "Select an active transport route")
    if not stop_id or not s.query(D.TransportStop).filter_by(id=stop_id, route_id=route.id).first(): raise HTTPException(422, "Select a pickup stop belonging to the selected route")
    if not v or (v.status or "").lower() in {"maintenance", "inactive", "retired"}: raise HTTPException(422, "Select an available vehicle")
    if s.query(D.TransportAllocation).filter_by(student_id=student_id, status="active").first(): raise HTTPException(409, "Student already has an active transport allocation")
    if s.query(D.TransportAllocation).filter_by(vehicle_id=v.id, status="active").count() >= v.capacity: raise HTTPException(409, "The selected vehicle has no available seats")
    s.add(D.TransportAllocation(id=uid(), tenant_id=TENANT, student_id=student_id, route_id=route.id, stop_id=stop_id, vehicle_id=v.id, driver_id=body.driver_id))
    if q: q.status = "approved"
    else: admission_request.status = "allocated"
    s.commit(); write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "transport.request.approve", f"transport_request:{request_id}", "requested", "allocated", f"Route {route.name}; vehicle {v.number}")
    return {"status": "allocated", "decision": dec.as_dict()}

@router.post("/transport/requests/{request_id}/reject")
def reject_transport_request(request_id: str, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "transport", "assign"); require(dec)
    q=s.get(D.TransportRequest, request_id)
    admission_request = None if q else s.query(D.AdmissionServiceRequest).filter_by(id=request_id, tenant_id=ctx["tenant_id"], department="TRANSPORT", status="requested").first()
    if not q and not admission_request: raise HTTPException(404, "Request not found")
    if q: q.status="rejected"
    else: admission_request.status="cancelled"
    s.commit(); return {"status": "rejected", "decision": dec.as_dict()}

@router.put("/transport/allocations/{allocation_id}")
def update_transport_allocation(allocation_id: str, body: TransportAllocationIn, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "transport", "assign"); require(dec)
    a=s.get(D.TransportAllocation, allocation_id)
    if not a: raise HTTPException(404, "Allocation not found")
    for k in ("student_id","route_id","vehicle_id","driver_id"): setattr(a,k,getattr(body,k))
    a.stop_id=body.stop_id or body.pickup_stop_id; s.commit(); return {"id":a.id,"decision":dec.as_dict()}

@router.delete("/transport/allocations/{allocation_id}")
def delete_transport_allocation(allocation_id: str, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "transport", "assign"); require(dec)
    a=s.get(D.TransportAllocation, allocation_id)
    if not a: raise HTTPException(404, "Allocation not found")
    a.status="inactive"; s.commit(); return {"status":"inactive","decision":dec.as_dict()}

@router.delete("/transport/routes/{route_id}")
def delete_transport_route(route_id: str, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "transport", "add_route"); require(dec)
    r=s.get(D.TransportRoute, route_id)
    if not r: raise HTTPException(404, "Route not found")
    # Keep the route for history, but atomically remove its operational links.
    # vehicle_no is the route assignment; clearing it leaves the vehicle and its
    # driver assignment intact while making the vehicle route-less.
    for allocation in s.query(D.TransportAllocation).filter(
        D.TransportAllocation.route_id == route_id,
        D.TransportAllocation.status == "active",
    ).all():
        allocation.status = "inactive"
    r.status = "inactive"
    r.vehicle_no = ""
    s.commit()
    return {"status":"inactive","decision":dec.as_dict()}

@router.put("/transport/routes/{route_id}")
def update_transport_route(route_id: str, body: TransportRouteIn, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "transport", "add_route"); require(dec)
    r = s.get(D.TransportRoute, route_id)
    if not r: raise HTTPException(404, "Route not found")
    route_code = body.route_code.strip().upper() or r.route_code
    duplicate = s.query(D.TransportRoute).filter(D.TransportRoute.tenant_id == TENANT, D.TransportRoute.route_code == route_code, D.TransportRoute.id != r.id).first()
    if duplicate: raise HTTPException(409, "Route code already exists")
    r.name = body.name.strip() or r.name
    r.route_code = route_code
    r.vehicle_no = body.vehicle_no.strip()
    r.seats = body.seats
    s.commit()
    return {"id": r.id, "decision": dec.as_dict()}

@router.put("/transport/stops/{stop_id}")
def update_transport_stop(stop_id: str, body: TransportStopIn, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "transport", "add_route"); require(dec)
    x=s.get(D.TransportStop, stop_id)
    if not x: raise HTTPException(404, "Stop not found")
    for k,v in body.model_dump().items(): setattr(x,k,v)
    s.commit(); return {"id":x.id,"decision":dec.as_dict()}

@router.delete("/transport/stops/{stop_id}")
def delete_transport_stop(stop_id: str, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "transport", "add_route"); require(dec)
    x=s.get(D.TransportStop, stop_id)
    if not x: raise HTTPException(404, "Stop not found")
    s.delete(x); s.commit(); return {"status":"deleted","decision":dec.as_dict()}

@router.put("/transport/vehicles/{vehicle_id}")
def update_transport_vehicle(vehicle_id: str, body: TransportVehicleIn, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "transport", "assign"); require(dec)
    v=s.get(D.TransportVehicle, vehicle_id)
    if not v: raise HTTPException(404, "Vehicle not found")
    if body.driver_id and not s.get(D.TransportDriver, body.driver_id):
        raise HTTPException(404, "Driver not found")
    v.number=body.number or body.vehicle_number or v.number; v.kind=body.kind; v.capacity=body.capacity; v.status=(body.status or "available").lower(); v.driver_id=body.driver_id
    s.commit(); return {"id":v.id,"decision":dec.as_dict()}

@router.delete("/transport/vehicles/{vehicle_id}")
def delete_transport_vehicle(vehicle_id: str, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "transport", "assign"); require(dec)
    v = s.get(D.TransportVehicle, vehicle_id)
    if not v: raise HTTPException(404, "Vehicle not found")
    v.status = "inactive"; s.commit()
    return {"status": "inactive", "decision": dec.as_dict()}

@router.put("/transport/drivers/{driver_id}")
def update_transport_driver(driver_id: str, body: TransportDriverIn, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "transport", "assign"); require(dec)
    d = s.get(D.TransportDriver, driver_id)
    if not d: raise HTTPException(404, "Driver not found")
    vehicle = s.get(D.TransportVehicle, body.vehicle_id) if body.vehicle_id else None
    if body.vehicle_id and not vehicle:
        raise HTTPException(404, "Vehicle not found")
    if vehicle and vehicle.driver_id and vehicle.driver_id != d.id:
        raise HTTPException(409, "The selected vehicle already has a driver")
    d.name, d.employee_id, d.phone = body.name, body.employee_id, body.phone
    d.license_no, d.license_expiry = body.license_no or body.license_number, body.license_expiry
    for assigned in s.query(D.TransportVehicle).filter(D.TransportVehicle.driver_id == d.id).all():
        assigned.driver_id = None
    if vehicle:
        vehicle.driver_id = d.id
    s.commit(); return {"id": d.id, "decision": dec.as_dict()}

@router.delete("/transport/drivers/{driver_id}")
def delete_transport_driver(driver_id: str, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "transport", "assign"); require(dec)
    d = s.get(D.TransportDriver, driver_id)
    if not d: raise HTTPException(404, "Driver not found")
    for v in s.query(D.TransportVehicle).filter(D.TransportVehicle.driver_id == driver_id).all(): v.driver_id = None
    d.status = "inactive"; s.commit()
    return {"status": "inactive", "decision": dec.as_dict()}

class TransportTripIn(BaseModel):
    vehicle_id: str
    driver_id: str
    trip_type: str

class TransportLocationIn(BaseModel):
    vehicle_id: str
    trip_id: str
    latitude: float
    longitude: float

@router.post("/transport/trips/start")
def start_transport_trip(body: TransportTripIn, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "transport", "assign"); require(dec)
    if body.trip_type not in ("PICKUP","DROP"): raise HTTPException(400,"Invalid trip type")
    if s.query(D.TransportTrip).filter(D.TransportTrip.vehicle_id==body.vehicle_id,D.TransportTrip.status=="running").first(): raise HTTPException(409,"Trip already running")
    t=D.TransportTrip(id=uid(),tenant_id=TENANT,vehicle_id=body.vehicle_id,driver_id=body.driver_id,trip_type=body.trip_type); s.add(t); s.commit(); return {"id":t.id,"status":t.status,"trip_type":t.trip_type}

@router.post("/transport/trips/{trip_id}/end")
def end_transport_trip(trip_id: str, ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "transport", "assign"); require(dec)
    t=s.get(D.TransportTrip,trip_id)
    if not t: raise HTTPException(404,"Trip not found")
    t.status="ended"; t.ended_at=datetime.utcnow(); s.commit(); return {"status":t.status,"decision":dec.as_dict()}

@router.post("/transport/locations")
def send_transport_location(body: TransportLocationIn, ctx=Depends(auth), s=Depends(db)):
    t=s.get(D.TransportTrip,body.trip_id)
    if not t or t.status!="running" or t.vehicle_id!=body.vehicle_id: raise HTTPException(400,"No running trip")
    t.latitude=body.latitude; t.longitude=body.longitude; t.updated_at=datetime.utcnow(); s.commit(); return {"status":"recorded"}

@router.get("/transport/live-location/{vehicle_id}")
def live_transport_location(vehicle_id: str, ctx=Depends(auth), s=Depends(db)):
    t=s.query(D.TransportTrip).filter(D.TransportTrip.vehicle_id==vehicle_id).order_by(desc(D.TransportTrip.started_at)).first()
    if not t: return {"status":"NOT_STARTED","location":None}
    return {"status":t.status.upper(),"location":{"latitude":t.latitude,"longitude":t.longitude,"recorded_at":t.updated_at.isoformat() if t.updated_at else ""} if t.latitude is not None else None}

@router.get("/transport/my-allocation")
def my_transport_allocation(ctx=Depends(auth), s=Depends(db)):
    student=s.query(D.Student).filter(or_(D.Student.user_id==ctx["sub"],D.Student.id==ctx.get("scope_ref"))).first()
    a=s.query(D.TransportAllocation).filter(D.TransportAllocation.student_id==student.id,D.TransportAllocation.status=="active").first() if student else None
    if not a:
        return {"allocation": None}
    vehicle = s.get(D.TransportVehicle, a.vehicle_id)
    driver_id = a.driver_id or (vehicle.driver_id if vehicle else None)
    driver = s.get(D.TransportDriver, driver_id) if driver_id else None
    route = s.get(D.TransportRoute, a.route_id)
    pickup = s.get(D.TransportStop, a.stop_id) if a.stop_id else None
    route_stops = s.query(D.TransportStop).filter(
        D.TransportStop.route_id == a.route_id
    ).order_by(D.TransportStop.sequence).all()
    return {"allocation": {
        "id": a.id,
        "student_id": a.student_id,
        "route_id": a.route_id,
        "route": route.name if route else a.route_id,
        "pickup_stop_id": a.stop_id,
        "pickup": pickup.name if pickup else "",
        "pickup_time": pickup.pickup_time if pickup else "",
        "vehicle_id": a.vehicle_id,
        "vehicle": vehicle.number if vehicle else a.vehicle_id,
        "vehicle_status": vehicle.status if vehicle else "",
        "driver_id": driver_id,
        "driver": driver.name if driver else "",
        "driver_phone": driver.phone if driver else "",
        "route_stops": [{
            "id": stop.id,
            "name": stop.name,
            "sequence": stop.sequence,
            "address": stop.address,
            "pickup_time": stop.pickup_time,
            "drop_time": stop.drop_time,
        } for stop in route_stops],
        "status": a.status,
    }}

@router.get("/transport/driver-dashboard")
def transport_driver_dashboard(ctx=Depends(auth), s=Depends(db)):
    d=s.query(D.TransportDriver).filter(D.TransportDriver.user_id==ctx["sub"]).first()
    if not d: raise HTTPException(403,"Driver account required")
    v=s.query(D.TransportVehicle).filter(D.TransportVehicle.driver_id==d.id).first()
    allocs=s.query(D.TransportAllocation).filter(D.TransportAllocation.vehicle_id==v.id,D.TransportAllocation.status=="active").all() if v else []
    route = (s.query(D.TransportRoute).filter(D.TransportRoute.vehicle_no == v.number,
             D.TransportRoute.status != "inactive").first() if v else None)
    if not route and allocs:
        route = s.get(D.TransportRoute, allocs[0].route_id)
    students = []
    for allocation in allocs:
        student = s.get(D.Student, allocation.student_id)
        students.append({
            "student_id": allocation.student_id,
            "student_name": student.name if student else allocation.student_id,
            "roll_no": student.roll_no if student else "",
        })
    route_payload = None
    if route:
        route_payload = {
            "id": route.id,
            "name": route.name,
            "vehicle_no": route.vehicle_no,
            "stops": [{
                "id": stop.id,
                "name": stop.name,
                "sequence": stop.sequence,
                "pickup_time": stop.pickup_time,
                "drop_time": stop.drop_time,
            } for stop in s.query(D.TransportStop).filter_by(route_id=route.id).order_by(D.TransportStop.sequence).all()],
        }
    trip = s.query(D.TransportTrip).filter(
        D.TransportTrip.driver_id == d.id,
        D.TransportTrip.status == "running",
    ).order_by(desc(D.TransportTrip.started_at)).first()
    return {
        "driver": {"id": d.id, "name": d.name, "phone": d.phone},
        "driver_id": d.id,
        "vehicle": {"id": v.id, "number": v.number, "vehicle_number": v.number,
                    "capacity": v.capacity, "kind": v.kind, "status": v.status} if v else None,
        "route": route_payload,
        "students": students,
        "trip": {"id": trip.id, "trip_type": trip.trip_type, "status": trip.status} if trip else None,
    }


# --------------------------------------------------------------------------- #
#  RESEARCH
# --------------------------------------------------------------------------- #
@router.get("/research")
def research(ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "research", "view")[0])
    rows = s.query(D.ResearchProject).all()
    total = s.query(func.coalesce(func.sum(D.ResearchProject.grant_amount), 0)).scalar() or 0
    return {"projects": [{"id": p.id, "title": p.title, "pi": p.pi_name, "dept": p.dept,
                          "agency": p.agency, "grant": p.grant_amount, "status": p.status}
                         for p in rows],
            "total_grants": total,
            "can_add": can(s, ctx, "research", "add")}


# --------------------------------------------------------------------------- #
#  PLACEMENTS
# --------------------------------------------------------------------------- #
@router.get("/placements")
def placements(ctx=Depends(auth), s=Depends(db)):
    if ctx.get("office_n") == 36:
        student = s.query(D.Student).filter_by(user_id=ctx["sub"], tenant_id=ctx["tenant_id"]).first()
        if not student:
            raise HTTPException(404, "No student linked to this login")
        rows = (s.query(D.PlacementDrive)
                .filter(D.PlacementDrive.tenant_id == ctx["tenant_id"],
                        D.PlacementDrive.status == "scheduled",
                        D.PlacementDrive.date >= date.today(),
                        D.PlacementDrive.eligible_cgpa <= student.cgpa,
                        or_(D.PlacementDrive.campus_scope_id.is_(None),
                            D.PlacementDrive.campus_scope_id == student.campus_scope_id))
                .order_by(D.PlacementDrive.date).all()) if student.cgpa is not None else []
        return {"drives": [{"id": d.id, "company": d.company, "role": d.role, "ctc": d.ctc,
                            "date": d.date.isoformat() if d.date else "", "eligible_cgpa": d.eligible_cgpa,
                            "status": d.status, "offers": d.offers} for d in rows],
                "summary": {"offers": 0, "top_ctc": max((d.ctc or 0 for d in rows), default=0), "drives": len(rows)},
                "can_add": False, "student_view": True, "student_cgpa": student.cgpa, "data_status": "available"}
    require(gate(s, ctx, "placements", "view")[0])
    campus = _campus_head_scope(s, ctx) if ctx.get("office_n") == 3 else None
    query = s.query(D.PlacementDrive).filter(D.PlacementDrive.tenant_id == ctx["tenant_id"])
    if campus:
        query = query.filter(D.PlacementDrive.campus_scope_id == campus.id)
    rows = query.order_by(desc(D.PlacementDrive.ctc)).all()
    if campus and not rows:
        return {"drives": [], "summary": {}, "can_add": False, "data_status": "unavailable",
                "reason": "No campus-owned placement drive records are available."}
    placed = sum(row.offers or 0 for row in rows)
    top = max([r.ctc for r in rows], default=0)
    return {"drives": [{"id": d.id, "company": d.company, "role": d.role, "ctc": d.ctc,
                        "date": d.date.isoformat() if d.date else "", "eligible_cgpa": d.eligible_cgpa,
                        "status": d.status, "offers": d.offers} for d in rows],
            "summary": {"offers": placed, "top_ctc": top, "drives": len(rows)},
            "can_add": False if campus else can(s, ctx, "placements", "add_drive"),
            "campus_scope_id": campus.id if campus else None, "data_status": "available"}


class PlacementDriveCreate(BaseModel):
    company: str = Field(min_length=1, max_length=200)
    role: str = Field(min_length=1, max_length=200)
    ctc: float = Field(ge=0, le=10000, allow_inf_nan=False)
    date: date
    eligible_cgpa: float = Field(ge=0, le=10, allow_inf_nan=False)


@router.post("/placements", status_code=201)
def create_placement_drive(body: PlacementDriveCreate, ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "placements", "add_drive")[0])
    company, role = body.company.strip(), body.role.strip()
    if not company or not role:
        raise HTTPException(422, "Company and role are required")
    if body.date < date.today():
        raise HTTPException(422, "Drive date cannot be in the past")
    drive = D.PlacementDrive(id=uid(), tenant_id=ctx["tenant_id"], company=company, role=role,
                             ctc=body.ctc, date=body.date, eligible_cgpa=body.eligible_cgpa,
                             status="scheduled", offers=0)
    s.add(drive)
    write_audit(s, ctx["sub"], ctx["sub"], ctx["office_n"], "placement.create", f"placement:{drive.id}", "", "scheduled", company)
    return {"id": drive.id}


# --------------------------------------------------------------------------- #
#  GRIEVANCE
# --------------------------------------------------------------------------- #
@router.get("/grievance")
def grievance(ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "grievance", "view")[0])
    rows = s.query(D.Complaint).order_by(desc(D.Complaint.created_at)).all()
    return {"complaints": [{"id": c.id, "kind": c.kind, "raised_by": c.raised_by,
                            "subject": c.subject, "detail": c.detail or "",
                            "description": c.detail or "",
                            "status": c.status, "severity": c.severity,
                            "created_at": c.created_at.isoformat() if c.created_at else None,
                            "investigation_notes": "",
                            "investigated_by": "",
                            "investigated_at": None,
                            "resolution_notes": "",
                            "resolved_by": "",
                            "resolved_at": None} for c in rows],
            "can_resolve": can(s, ctx, "grievance", "resolve"),
            "can_raise": can(s, ctx, "grievance", "raise"),
            "can_investigate": can(s, ctx, "grievance", "investigate")}


class ComplaintIn(BaseModel):
    kind: str = "Grievance"
    subject: str
    detail: str = ""


@router.post("/grievance")
def raise_complaint(body: ComplaintIn, ctx=Depends(auth), s=Depends(db)):
    dec, verb = gate(s, ctx, "grievance", "raise")
    require(dec)
    cid = uid()
    s.add(D.Complaint(id=cid, tenant_id=TENANT, kind=body.kind,
                      raised_by=actor_name(s, ctx), subject=body.subject,
                      detail=body.detail, status="open"))
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "grievance.raise",
                f"complaint:{cid}", "", "open", body.subject)
    return {"id": cid, "decision": dec.as_dict()}


class ResolveIn(BaseModel):
    complaint_id: str
    status: str = "resolved"


@router.post("/discipline/{complaint_id}/submit")
def submit_serious_discipline(complaint_id: str, ctx=Depends(auth), s=Depends(db)):
    if ctx.get("office_n") != 21:
        raise HTTPException(403, "Only Discipline Office may submit a serious disciplinary case")
    complaint = s.query(D.Complaint).filter(D.Complaint.id == complaint_id, D.Complaint.tenant_id == ctx["tenant_id"], D.Complaint.kind.in_(("Discipline", "Ragging"))).first()
    if not complaint:
        raise HTTPException(404, "Disciplinary case not found")
    existing = s.query(WorkflowInstance).filter(WorkflowInstance.source_type == "complaint", WorkflowInstance.source_id == complaint.id, WorkflowInstance.state.in_(("submitted", "under_review", "reviewed", "escalated"))).first()
    if existing:
        raise HTTPException(409, "This disciplinary case already has an active workflow")
    student = s.get(D.Student, complaint.student_id) if complaint.student_id else None
    wf = WorkflowInstance(id=uid(), tenant_id=ctx["tenant_id"], process_key="disciplinary_action", label="Disciplinary action", office_n=21, title=complaint.subject, state="under_review", current_stage=2, scope_level="campus", scope_ref=student.campus if student else "", version_no=1, initiator_id=ctx["sub"], initiator_name=actor_name(s,ctx), source_type="complaint", source_id=complaint.id)
    s.add(wf); s.commit()
    notify(s, "user_4", "Serious disciplinary decision", complaint.subject, severity="critical")
    write_audit(s, ctx["sub"], actor_name(s,ctx), ctx["office_n"], "discipline.submit", f"complaint:{complaint.id}", complaint.status, "under_review", complaint.subject)
    return {"workflow_id": wf.id, "complaint_id": complaint.id, "status": wf.state}


@router.post("/grievance/resolve")
def resolve_complaint(body: ResolveIn, ctx=Depends(auth), s=Depends(db)):
    dec, verb = gate(s, ctx, "grievance", "resolve")
    require(dec)
    c = s.query(D.Complaint).get(body.complaint_id)
    if not c:
        raise HTTPException(404, "Complaint not found")
    c.status = body.status
    s.commit()
    write_audit(s, ctx["sub"], actor_name(s, ctx), ctx["office_n"], "grievance.resolve",
                f"complaint:{c.id}", "open", c.status, f"Set {c.subject} → {c.status}")
    return {"status": c.status, "decision": dec.as_dict()}


# --------------------------------------------------------------------------- #
#  GOVERNANCE (leadership analytics) & ADMIN
# --------------------------------------------------------------------------- #
def _fmt_day(d: date | None) -> str:
    return d.strftime("%d %b %Y") if d else ""


def _governance_rating(score: float) -> str:
    if score >= 90:
        return "Excellent"
    if score >= 80:
        return "Strong"
    if score >= 70:
        return "On Track"
    return "Needs Attention"


def _governance_snapshots(s):
    return (
        s.query(D.GovernanceDashboardSnapshot)
        .order_by(desc(D.GovernanceDashboardSnapshot.is_default),
                  desc(D.GovernanceDashboardSnapshot.as_of_date),
                  D.GovernanceDashboardSnapshot.semester_label)
        .all()
    )


def _governance_period_range(s):
    snapshots = (s.query(D.InstitutionSnapshot)
                 .order_by(D.InstitutionSnapshot.snapshot_month.desc()).all())
    selected = snapshots[0].snapshot_month if snapshots else _month_start(date.today())
    ranges = [{
        "start": item.snapshot_month.isoformat(),
        "end": _month_end(item.snapshot_month).isoformat(),
        "label": _fmt_range(item.snapshot_month, _month_end(item.snapshot_month)),
    } for item in snapshots]
    if not ranges:
        ranges = [{
            "start": selected.isoformat(),
            "end": _month_end(selected).isoformat(),
            "label": _fmt_range(selected, _month_end(selected)),
        }]
    return {
        "start": selected.isoformat(),
        "end": _month_end(selected).isoformat(),
        "label": _fmt_range(selected, _month_end(selected)),
        "available_ranges": ranges,
    }


def _governance_snapshot_bundle(s, semester: str = ""):
    snapshots = _governance_snapshots(s)
    if not snapshots:
        return None, [], [], []

    selected = None
    if semester:
        selected = next((row for row in snapshots if row.semester_key == semester), None)
    if selected is None:
        selected = next((row for row in snapshots if row.is_default), snapshots[0])

    compliance_rows = (
        s.query(D.GovernanceComplianceMetric)
        .filter(D.GovernanceComplianceMetric.snapshot_id == selected.id)
        .order_by(D.GovernanceComplianceMetric.sort_order, D.GovernanceComplianceMetric.label)
        .all()
    )
    performance_rows = (
        s.query(D.GovernancePerformanceMetric)
        .filter(D.GovernancePerformanceMetric.snapshot_id == selected.id)
        .order_by(D.GovernancePerformanceMetric.sort_order, D.GovernancePerformanceMetric.area)
        .all()
    )
    return selected, snapshots, compliance_rows, performance_rows


def _governance_payload_from_snapshot(snapshot, compliance_rows, performance_rows, semesters):
    total_budget = snapshot.total_budget or 0
    utilized_budget = snapshot.utilized_budget or 0
    utilization_pct = round(100 * utilized_budget / total_budget, 1) if total_budget else 0

    categories = []
    seen = set()
    for row in compliance_rows:
        key = (row.category or "all").strip().lower()
        if key in seen:
            continue
        seen.add(key)
        categories.append({"value": key, "label": key.replace("_", " ").title()})

    return {
        "title": "Governance dashboard",
        "subtitle": "Institution-wide performance for leadership and trustees",
        "selected_semester": {"key": snapshot.semester_key, "label": snapshot.semester_label},
        "semesters": semesters,
        "kpis": {
            "students": snapshot.student_count,
            "faculty": snapshot.faculty_count,
            "student_faculty_ratio": snapshot.student_faculty_ratio,
            "fee_collection_pct": snapshot.fee_collection_pct,
            "research_grants": snapshot.research_grants,
            "placement_offers": snapshot.placement_offers,
            "average_cgpa": snapshot.average_cgpa,
        },
        "budget": {
            "total": total_budget,
            "utilized": utilized_budget,
            "utilization_pct": utilization_pct,
        },
        "compliance": {
            "score": snapshot.compliance_score,
            "label": snapshot.compliance_label,
            "filters": [{"value": "all", "label": "All"}] + categories,
            "items": [
                {
                    "id": row.id,
                    "metric_key": row.metric_key,
                    "category": (row.category or "all").strip().lower(),
                    "category_label": (row.category or "all").replace("_", " ").title(),
                    "label": row.label,
                    "score": round(row.score),
                    "status": row.status,
                }
                for row in compliance_rows
            ],
        },
        "performance_summary": [
            {
                "id": row.id,
                "area": row.area,
                "metric": row.metric,
                "current_value": row.current_value,
                "target_value": row.target_value,
                "status": row.status,
                "trend_pct": row.trend_pct,
                "trend_direction": row.trend_direction,
                "icon": row.icon,
            }
            for row in performance_rows
        ],
        "can_edit": False,
        "last_updated": snapshot.as_of_date.isoformat() if snapshot.as_of_date else "",
        "last_updated_label": _fmt_day(snapshot.as_of_date),
    }


def _governance_live_fallback(s, can_edit_dashboard=False):
    students = s.query(D.Student).count()
    faculty = s.query(D.StaffMember).count()
    ratio = round(students / faculty, 1) if faculty else 0
    collected = s.query(func.coalesce(func.sum(D.FeeInvoice.paid), 0)).scalar() or 0
    billed = s.query(func.coalesce(func.sum(D.FeeInvoice.amount), 0)).scalar() or 0
    grants = s.query(func.coalesce(func.sum(D.ResearchProject.grant_amount), 0)).scalar() or 0
    placed = s.query(func.coalesce(func.sum(D.PlacementDrive.offers), 0)).scalar() or 0
    avg_cgpa = round(s.query(func.coalesce(func.avg(D.Student.cgpa), 0)).scalar() or 0, 2)
    total_budget = s.query(func.coalesce(func.sum(D.BudgetLine.allocated), 0)).scalar() or 0
    utilized_budget = s.query(func.coalesce(func.sum(D.BudgetLine.spent), 0)).scalar() or 0
    utilization_pct = round(100 * utilized_budget / total_budget, 1) if total_budget else 0
    active_accreditations = s.query(D.Accreditation).filter(D.Accreditation.status == "active").count()
    open_risk = s.query(D.Complaint).filter(D.Complaint.status != "resolved").count()
    compliance_score = max(80, min(98, round((100 + min(active_accreditations * 6, 96) + 88 + max(82, 96 - open_risk)) / 4)))

    return {
        "title": "Governance dashboard",
        "subtitle": "Institution-wide performance for leadership and trustees",
        "selected_semester": {"key": "live", "label": "Live Institution View"},
        "semesters": [{"key": "live", "label": "Live Institution View"}],
        "kpis": {
            "students": students,
            "faculty": faculty,
            "student_faculty_ratio": ratio,
            "fee_collection_pct": round(100 * collected / billed, 1) if billed else 0,
            "research_grants": grants,
            "placement_offers": placed,
            "average_cgpa": avg_cgpa,
        },
        "budget": {
            "total": total_budget,
            "utilized": utilized_budget,
            "utilization_pct": utilization_pct,
        },
        "compliance": {
            "score": compliance_score,
            "label": "Healthy",
            "filters": [
                {"value": "all", "label": "All"},
                {"value": "regulatory", "label": "Regulatory"},
                {"value": "quality", "label": "Quality"},
                {"value": "policy", "label": "Policy"},
                {"value": "risk", "label": "Risk"},
            ],
            "items": [
                {"id": "live_comp_01", "metric_key": "statutory_compliance", "category": "regulatory", "category_label": "Regulatory", "label": "Statutory Compliance", "score": 100, "status": "healthy"},
                {"id": "live_comp_02", "metric_key": "accreditations", "category": "quality", "category_label": "Quality", "label": "Accreditations", "score": min(100, max(80, active_accreditations * 8)), "status": "healthy"},
                {"id": "live_comp_03", "metric_key": "policies_sops", "category": "policy", "category_label": "Policy", "label": "Policies & SOPs", "score": 88, "status": "healthy"},
                {"id": "live_comp_04", "metric_key": "audit_risk", "category": "risk", "category_label": "Risk", "label": "Audit & Risk", "score": max(82, 96 - open_risk), "status": "healthy"},
            ],
        },
        "performance_summary": [
            {"id": "live_perf_01", "area": "Academics", "metric": "Average CGPA", "current_value": f"{avg_cgpa:.2f}", "target_value": ">= 7.50", "status": "Achieved" if avg_cgpa >= 7.5 else "On Track", "trend_pct": 3, "trend_direction": "up", "icon": "academics"},
            {"id": "live_perf_02", "area": "Finance", "metric": "Budget Utilisation", "current_value": f"{utilization_pct:.1f}%", "target_value": "<= 60%", "status": "On Track" if utilization_pct <= 60 else "Attention", "trend_pct": 2, "trend_direction": "up", "icon": "finance"},
            {"id": "live_perf_03", "area": "Placements", "metric": "Placement Offers", "current_value": str(placed), "target_value": ">= 60", "status": "Achieved" if placed >= 60 else "On Track", "trend_pct": 4, "trend_direction": "up", "icon": "placements"},
            {"id": "live_perf_04", "area": "Research", "metric": "Research Grants", "current_value": f"{grants / 1e7:.2f} Cr", "target_value": ">= 12 Cr", "status": "Achieved" if grants >= 12 * 1e7 else "On Track", "trend_pct": 5, "trend_direction": "up", "icon": "research"},
        ],
        "can_edit": can_edit_dashboard,
        "last_updated": date.today().isoformat(),
        "last_updated_label": _fmt_day(date.today()),
    }


@router.get("/governance")
def governance(semester: str = Query("", description="Semester key"), ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "governance", "view")[0])
    can_edit_dashboard = can(s, ctx, "governance", "edit_dashboard")
    selected, snapshots, compliance_rows, performance_rows = _governance_snapshot_bundle(s, semester)
    if not snapshots or not selected:
        payload = _governance_live_fallback(s, can_edit_dashboard)
        payload["range"] = _governance_period_range(s)
        return payload

    semesters = [{"key": row.semester_key, "label": row.semester_label} for row in snapshots]
    payload = _governance_payload_from_snapshot(selected, compliance_rows, performance_rows, semesters)
    payload["can_edit"] = can_edit_dashboard
    payload["range"] = _governance_period_range(s)
    return payload


class GovernanceKpisIn(BaseModel):
    students: int
    faculty: int
    student_faculty_ratio: float = 0
    fee_collection_pct: float
    research_grants: float
    placement_offers: int
    average_cgpa: float


class GovernanceBudgetIn(BaseModel):
    total: float
    utilized: float


class GovernanceComplianceMetricIn(BaseModel):
    id: str
    category: str = "all"
    label: str
    score: float
    status: str = "healthy"


class GovernanceComplianceIn(BaseModel):
    score: float = 0
    label: str = ""
    items: list[GovernanceComplianceMetricIn]


class GovernancePerformanceMetricIn(BaseModel):
    id: str
    area: str
    metric: str
    current_value: str
    target_value: str
    status: str
    trend_pct: float
    trend_direction: str = "up"
    icon: str = ""


class GovernanceDashboardUpdateIn(BaseModel):
    kpis: GovernanceKpisIn
    budget: GovernanceBudgetIn
    compliance: GovernanceComplianceIn
    performance_summary: list[GovernancePerformanceMetricIn]
    last_updated: date | None = None


@router.put("/governance/{semester_key}")
def update_governance_dashboard(semester_key: str, body: GovernanceDashboardUpdateIn,
                                ctx=Depends(auth), s=Depends(db)):
    dec, _ = gate(s, ctx, "governance", "edit_dashboard")
    require(dec)

    selected, snapshots, compliance_rows, performance_rows = _governance_snapshot_bundle(s, semester_key)
    if not snapshots or not selected:
        raise HTTPException(404, "Governance semester snapshot not found")

    if not body.compliance.items:
        raise HTTPException(400, "At least one compliance metric is required")
    if not body.performance_summary:
        raise HTTPException(400, "At least one performance summary row is required")

    prev_state = selected.updated_at.isoformat() if selected.updated_at else ""
    student_count = max(0, int(body.kpis.students))
    faculty_count = max(0, int(body.kpis.faculty))
    ratio = round(student_count / faculty_count, 1) if faculty_count else 0
    compliance_avg = round(sum(item.score for item in body.compliance.items) / len(body.compliance.items), 1)
    compliance_label = body.compliance.label.strip() or _governance_rating(compliance_avg)

    selected.student_count = student_count
    selected.faculty_count = faculty_count
    selected.student_faculty_ratio = ratio
    selected.fee_collection_pct = max(0, min(100, round(body.kpis.fee_collection_pct, 1)))
    selected.research_grants = max(0, body.kpis.research_grants)
    selected.placement_offers = max(0, int(body.kpis.placement_offers))
    selected.average_cgpa = round(max(0, body.kpis.average_cgpa), 2)
    selected.total_budget = max(0, body.budget.total)
    selected.utilized_budget = max(0, body.budget.utilized)
    selected.compliance_score = compliance_avg
    selected.compliance_label = compliance_label
    selected.as_of_date = body.last_updated or selected.as_of_date or date.today()
    selected.updated_at = datetime.utcnow()

    compliance_by_id = {row.id: row for row in compliance_rows}
    seen_compliance = set()
    for idx, item in enumerate(body.compliance.items, start=1):
        item_id = item.id or uid()
        row = compliance_by_id.get(item_id)
        if row is None:
            row = D.GovernanceComplianceMetric(
                id=item_id, tenant_id=TENANT, snapshot_id=selected.id
            )
            s.add(row)
        row.metric_key = slug(item.label)
        row.category = (item.category or "all").strip().lower() or "all"
        row.label = item.label.strip()
        row.score = max(0, min(100, round(item.score, 1)))
        row.status = item.status.strip().lower() or "healthy"
        row.sort_order = idx
        seen_compliance.add(item_id)
    for row in compliance_rows:
        if row.id not in seen_compliance:
            s.delete(row)

    performance_by_id = {row.id: row for row in performance_rows}
    seen_performance = set()
    for idx, item in enumerate(body.performance_summary, start=1):
        item_id = item.id or uid()
        row = performance_by_id.get(item_id)
        if row is None:
            row = D.GovernancePerformanceMetric(
                id=item_id, tenant_id=TENANT, snapshot_id=selected.id
            )
            s.add(row)
        row.area = item.area.strip()
        row.metric = item.metric.strip()
        row.current_value = item.current_value.strip()
        row.target_value = item.target_value.strip()
        row.status = item.status.strip()
        row.trend_pct = round(abs(item.trend_pct), 1)
        row.trend_direction = "down" if item.trend_direction == "down" else "up"
        row.icon = item.icon.strip() or "academics"
        row.sort_order = idx
        seen_performance.add(item_id)
    for row in performance_rows:
        if row.id not in seen_performance:
            s.delete(row)

    s.commit()
    write_audit(
        s, ctx["sub"], actor_name(s, ctx), ctx["office_n"],
        "governance.dashboard.update", f"governance:{selected.semester_key}",
        prev_state, selected.as_of_date.isoformat(),
        f"Updated governance dashboard for {selected.semester_label}",
        ctx.get("auth_level", "mfa"),
    )

    selected, snapshots, compliance_rows, performance_rows = _governance_snapshot_bundle(s, semester_key)
    semesters = [{"key": row.semester_key, "label": row.semester_label} for row in snapshots]
    payload = _governance_payload_from_snapshot(selected, compliance_rows, performance_rows, semesters)
    payload["can_edit"] = can(s, ctx, "governance", "edit_dashboard")
    return payload


@router.get("/admin/users")
def admin_users(ctx=Depends(auth), s=Depends(db)):
    require(gate(s, ctx, "admin", "view")[0])
    rows = s.query(User).limit(60).all()
    return {"users": [{"username": u.username, "office_n": u.office_n, "role": u.role,
                       "scope_level": u.scope_level, "mfa": u.mfa_enabled,
                       "status": u.status} for u in rows],
            "can_configure": can(s, ctx, "admin", "configure")}
