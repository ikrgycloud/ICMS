"""Verify real institute role handoffs in one rolled-back database transaction.

Run inside the backend container: python tests/verify_student_section_workflow.py
No appointments, enrollments, plans, notifications, or other verification data persist.
"""
import sys
from datetime import date
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sqlalchemy.orm import Session
from institutes import ControlSession, institute_engine, institute_context
from institute_models import Institute
from models import User
import domain_models as D
from student_sections_api import (create_student_section, add_student_section_subjects,
    add_student_section_members, student_section_detail, StudentSectionIn, SubjectLinksIn, MembersIn)
from domain_api import (create_allocation_proposal, submit_allocation_proposal, decide_allocation_proposal,
    FacultyAllocationProposalIn, AcademicProposalTransitionIn, create_timetable_entry, TimetableEntryIn,
    submit_timetable_plan, timetable_hod_decision, timetable_dean_decision, timetable_vp_decision,
    publish_timetable_plan, section_timetable)
from portal_api import faculty_sections, student_courses, _section_schedule_string


def main():
    with ControlSession() as registry:
        institute = registry.query(Institute).filter_by(code="INST482721F8DA").one()
        target = institute_engine(institute)
    with institute_context(institute), target.connect() as connection:
        transaction = connection.begin()
        s = Session(bind=connection)
        # All existing endpoints (including notifications) flush into the outer
        # transaction. Even endpoints that call commit cannot persist test data.
        s.commit = s.flush
        try:
            users = {office: s.query(User).filter_by(office_n=office, status="active").first() for office in (5, 6, 10, 17)}
            def ctx(user):
                return dict(sub=user.id, tenant_id=user.tenant_id, office_n=user.office_n,
                            scope_ref=user.scope_ref, scope_level=user.scope_level, role=user.role)
            coordinator, dean, hod, vp = (ctx(users[n]) for n in (17, 6, 10, 5))
            department = s.query(D.StaffMember).filter_by(user_id=users[17].id).one().dept_id
            offerings = s.query(D.CourseOffering).join(D.Program, D.Program.id == D.CourseOffering.program_id).filter(D.Program.dept_id == department, D.CourseOffering.semester == 1).order_by(D.CourseOffering.id).limit(2).all()
            assert len(offerings) == 2
            first = offerings[0]
            for offering in offerings:
                assert (offering.program_id, offering.academic_year, offering.term, offering.semester) == (first.program_id, first.academic_year, first.term, first.semester)
                requirements = s.query(D.HODInput).filter_by(offering_id=offering.id).one()
                requirements.required_sections += 1
                requirements.status = "Submitted"
            group_id = create_student_section(StudentSectionIn(program_id=first.program_id, academic_year=first.academic_year,
                term=first.term, semester=1, code="VERIFY", capacity=60), coordinator, s)["section"]["id"]
            add_student_section_subjects(group_id, SubjectLinksIn(offering_ids=[o.id for o in offerings]), coordinator, s)
            student = s.query(D.Student).filter_by(program_id=first.program_id, semester=1, status="active").first()
            add_student_section_members(group_id, MembersIn(student_ids=[student.id]), coordinator, s)
            detail = student_section_detail(group_id, coordinator, s)
            assert len(detail["subjects"]) == 2 and len(detail["members"]) == 1
            assert student_section_detail(group_id, vp, s)["section"]["id"] == group_id
            assert student_section_detail(group_id, dean, s)["section"]["id"] == group_id
            assert student_section_detail(group_id, hod, s)["section"]["id"] == group_id
            faculty = s.query(D.StaffMember).filter_by(dept_id=department, office_n=11, status="active").order_by(D.StaffMember.name).limit(2).all()
            for index, subject in enumerate(detail["subjects"]):
                proposal = create_allocation_proposal(FacultyAllocationProposalIn(section_id=subject["id"], faculty_person_id=faculty[index].id, rationale="Rolled-back multi-subject verification"), hod, s)["proposal"]
                proposal = submit_allocation_proposal(proposal["id"], AcademicProposalTransitionIn(expected_status_version=proposal["status_version"]), hod, s)["proposal"]
                decide_allocation_proposal(proposal["id"], "approve", AcademicProposalTransitionIn(expected_status_version=proposal["status_version"]), dean, s)
                assert s.get(D.Section, subject["id"]).faculty_person_id == faculty[index].id
                hour = 17 + index
                slot_id = create_timetable_entry(subject["id"], TimetableEntryIn(day_of_week=6, start_time=f"{hour}:00", end_time=f"{hour+1}:00", room=f"VERIFY-{index}", effective_from="2026-11-29", effective_to="2026-11-29"), coordinator, s)["id"]
                plan = submit_timetable_plan(dict(section_id=subject["id"], offering_id=subject["offering_id"], timetable_entry_id=slot_id), coordinator, s)["plan"]
                for actor, handler in ((hod, timetable_hod_decision), (dean, timetable_dean_decision), (vp, timetable_vp_decision)):
                    plan = handler(plan["id"], dict(action="approve", expected_version=plan["version_no"]), actor, s)["plan"]
                result = publish_timetable_plan(plan["id"], coordinator, s)
                assert result["plan"]["status"] == "Published"
                assert result["sessions_generated"] == 1
                teacher = ctx(s.get(User, faculty[index].user_id))
                assert any(row["id"] == subject["id"] for row in faculty_sections(teacher, s)["sections"])
                assert _section_schedule_string(s, subject["id"])
            student_ctx = ctx(s.get(User, student.user_id))
            courses = student_courses(student_ctx, s)
            assert {subject["id"] for subject in detail["subjects"]}.issubset({row["section_id"] for row in courses["courses"]})
            for subject in detail["subjects"]:
                assert len(section_timetable(subject["id"], student_ctx, s)["entries"]) == 1
                assert s.query(D.Enrollment).filter_by(section_id=subject["id"], student_id=student.id, status="enrolled").count() == 1
            print("PASS: multi-subject cohort, shared roster, HOD nominations, Dean allocation approval, coordinator timetable, HOD/Dean/VP review, publication, sessions, teacher views and student timetable. ALL verification changes rolled back.")
        finally:
            s.close()
            transaction.rollback()


if __name__ == "__main__":
    main()
