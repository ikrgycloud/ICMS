"""Isolated cohort integration checks: python -m unittest discover -s tests -p test_student_sections.py -v."""
import unittest
from types import SimpleNamespace
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session
from fastapi import HTTPException
from models import Base
import domain_models as D
from migrations.v0074_student_sections import upgrade
from student_sections_api import (StudentSectionIn, SubjectLinksIn, MembersIn, create_student_section,
    add_student_section_subjects, add_student_section_members, student_section_detail)
from domain_api import _validate_timetable_slot


class StudentSectionTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.s = Session(self.engine)
        self.ctx = dict(sub="coordinator", tenant_id="t_main", office_n=17, scope_ref="dept", scope_level="department", role="Academic Coordinator")
        self.s.add(D.Department(id="dept", tenant_id="t_main", code="AI", name="AI", status="active"))
        self.s.add(D.Department(id="other", tenant_id="t_main", code="ECE", name="ECE", status="active"))
        self.s.add(D.Program(id="program", tenant_id="t_main", dept_id="dept", name="B.Tech AI", code="AI", duration_years=4))
        for index in range(3):
            self.s.add(D.Course(id=f"c{index}", tenant_id="t_main", dept_id="dept", program_id="program", code=f"AI{index}", title=f"Subject {index}", semester=1))
            self.s.add(D.CourseOffering(id=f"o{index}", tenant_id="t_main", course_id=f"c{index}", program_id="program", academic_year="2026-27", term="Odd", semester=1))
            self.s.add(D.HODInput(id=f"h{index}", tenant_id="t_main", offering_id=f"o{index}", required_sections=3, required_faculty_count=1, status="Submitted"))
        for index in range(3):
            self.s.add(D.Student(id=f"s{index}", tenant_id="t_main", program_id="program", dept_id="dept", name=f"Student {index}", roll_no=f"R{index}", semester=1, status="active"))
        self.s.commit()
        self.group = create_student_section(StudentSectionIn(program_id="program", academic_year="2026-27", term="Odd", semester=1, code="A", capacity=2), self.ctx, self.s)["section"]["id"]

    def tearDown(self):
        self.s.close()
        self.engine.dispose()

    def link(self, *ids):
        return add_student_section_subjects(self.group, SubjectLinksIn(offering_ids=list(ids)), self.ctx, self.s)

    def test_multiple_subjects_share_roster_and_later_subjects_receive_it(self):
        self.link("o0", "o1")
        add_student_section_members(self.group, MembersIn(student_ids=["s0", "s1"]), self.ctx, self.s)
        self.assertEqual(self.s.query(D.Enrollment).filter_by(status="enrolled").count(), 4)
        self.link("o2")
        self.assertEqual(self.s.query(D.Enrollment).filter_by(status="enrolled").count(), 6)
        self.link("o0")
        add_student_section_members(self.group, MembersIn(student_ids=["s0"]), self.ctx, self.s)
        self.assertEqual(self.s.query(D.Enrollment).count(), 6)
        detail = student_section_detail(self.group, self.ctx, self.s)
        self.assertEqual(len(detail["subjects"]), 3)
        self.assertEqual(len(detail["members"]), 2)

    def test_student_portal_uses_explicit_roster_over_legacy_section_label(self):
        from portal_api import _student_current_enrollments
        self.s.get(D.Student, "s0").section = "OLD"
        self.s.add(D.Section(id="legacy", tenant_id="t_main", course_id="c0", dept_id="dept", section_code="OLD"))
        self.s.add(D.Enrollment(id="legacy-enrollment", tenant_id="t_main", student_id="s0", section_id="legacy", status="enrolled"))
        self.s.commit()
        self.link("o0", "o1")
        add_student_section_members(self.group, MembersIn(student_ids=["s0"]), self.ctx, self.s)
        current = _student_current_enrollments(self.s, self.s.get(D.Student, "s0"))
        self.assertEqual(len(current), 2)
        self.assertTrue(all(self.s.get(D.Section, row.section_id).student_section_id == self.group for row in current))

    def test_student_added_before_subjects_is_enrolled_when_subjects_are_linked(self):
        add_student_section_members(self.group, MembersIn(student_ids=["s0"]), self.ctx, self.s)
        self.link("o0", "o1")
        self.assertEqual(self.s.query(D.Enrollment).count(), 2)

    def test_capacity_and_second_section_membership_are_enforced(self):
        add_student_section_members(self.group, MembersIn(student_ids=["s0", "s1"]), self.ctx, self.s)
        with self.assertRaises(HTTPException) as error:
            add_student_section_members(self.group, MembersIn(student_ids=["s2"]), self.ctx, self.s)
        self.assertEqual(error.exception.status_code, 409)
        self.s.rollback()
        other = create_student_section(StudentSectionIn(program_id="program", academic_year="2026-27", term="Odd", semester=1, code="B"), self.ctx, self.s)["section"]["id"]
        with self.assertRaises(HTTPException) as error:
            add_student_section_members(other, MembersIn(student_ids=["s0"]), self.ctx, self.s)
        self.assertEqual(error.exception.status_code, 409)

    def test_hod_requirements_and_matching_term_are_required(self):
        self.s.get(D.HODInput, "h1").status = "Draft"
        self.s.commit()
        with self.assertRaises(HTTPException):
            self.link("o0", "o1")
        self.s.rollback()
        self.assertEqual(self.s.query(D.Section).count(), 0)
        self.s.get(D.CourseOffering, "o1").term = "Even"
        self.s.commit()
        with self.assertRaises(HTTPException) as error:
            self.link("o1")
        self.assertEqual(error.exception.status_code, 422)

    def test_subject_catalog_explains_missing_offerings_without_allowing_wrong_term(self):
        self.s.get(D.CourseOffering, 'o1').term = 'Even'
        self.s.add(D.Course(id='hidden-course', tenant_id='t_main', dept_id='other', program_id='other-program', code='OTHER', title='Other department', semester=1))
        self.s.commit()
        detail = student_section_detail(self.group, self.ctx, self.s)
        self.assertEqual([item['id'] for item in detail['unoffered_subjects']], ['c1'])
        self.assertIn({'academic_year': '2026-27', 'term': 'Even'}, detail['other_offering_contexts'])
        self.assertNotIn('o1', [item['id'] for item in detail['offerings']])
        with self.assertRaises(HTTPException) as error:
            self.link('o1')
        self.assertEqual(error.exception.status_code, 422)

    def test_context_correction_validates_year_and_protects_linked_records(self):
        from student_sections_api import correct_section_context, SectionContextIn
        self.s.get(D.StudentSection, self.group).academic_year = '2027'
        self.s.commit()
        result = correct_section_context(self.group, SectionContextIn(academic_year='2026-27', term='Odd'), self.ctx, self.s)
        self.assertEqual(result['section']['academic_year'], '2026-27')
        with self.assertRaises(HTTPException) as error:
            correct_section_context(self.group, SectionContextIn(academic_year='2026-28', term='Odd'), self.ctx, self.s)
        self.assertEqual(error.exception.status_code, 422)
        self.s.rollback()
        self.link('o0')
        with self.assertRaises(HTTPException) as error:
            correct_section_context(self.group, SectionContextIn(academic_year='2027-28', term='Odd'), self.ctx, self.s)
        self.assertEqual(error.exception.status_code, 409)

    def test_create_rejects_invalid_academic_year(self):
        with self.assertRaises(HTTPException) as error:
            create_student_section(StudentSectionIn(program_id='program', academic_year='2027', term='Odd', semester=1, code='BAD'), self.ctx, self.s)
        self.assertEqual(error.exception.status_code, 422)

    def test_duplicate_context_rejected_and_migration_idempotent(self):
        with self.assertRaises(HTTPException) as error:
            create_student_section(StudentSectionIn(program_id="program", academic_year="2026-27", term="Odd", semester=1, code="A"), self.ctx, self.s)
        self.assertEqual(error.exception.status_code, 409)
        upgrade(self.engine)
        upgrade(self.engine)
        self.assertIn("student_section_id", {c["name"] for c in inspect(self.engine).get_columns("sections")})

    def test_migration_preserves_legacy_subject_classes(self):
        legacy = create_engine("sqlite://")
        try:
            with legacy.begin() as connection:
                connection.execute(text("CREATE TABLE sections (id VARCHAR PRIMARY KEY)"))
                connection.execute(text("INSERT INTO sections(id) VALUES ('legacy-class')"))
            upgrade(legacy)
            upgrade(legacy)
            with legacy.connect() as connection:
                self.assertEqual(connection.execute(text("SELECT id, student_section_id FROM sections")).fetchall(), [("legacy-class", None)])
        finally:
            legacy.dispose()

    def test_campus_leadership_can_review_only_its_sections(self):
        self.s.add(D.School(id="school", tenant_id="t_main", name="AI Campus", code="AIC"))
        self.s.get(D.Department, "dept").school_id = "school"
        self.s.commit()
        vp = {**self.ctx, "office_n": 5, "scope_level": "campus", "scope_ref": "AI Campus"}
        self.assertEqual(student_section_detail(self.group, vp, self.s)["section"]["id"], self.group)
        with self.assertRaises(HTTPException) as error:
            student_section_detail(self.group, {**vp, "scope_ref": "Other Campus"}, self.s)
        self.assertEqual(error.exception.status_code, 404)

    def test_cross_department_and_unauthorized_writes_blocked(self):
        with self.assertRaises(HTTPException) as error:
            student_section_detail(self.group, {**self.ctx, "scope_ref": "other"}, self.s)
        self.assertEqual(error.exception.status_code, 404)
        with self.assertRaises(HTTPException) as error:
            add_student_section_members(self.group, MembersIn(student_ids=["s0"]), {**self.ctx, "office_n": 10}, self.s)
        self.assertEqual(error.exception.status_code, 403)
        with self.assertRaises(HTTPException) as error:
            student_section_detail(self.group, {**self.ctx, "tenant_id": "foreign"}, self.s)
        self.assertEqual(error.exception.status_code, 404)

    def test_two_subjects_cannot_overlap_even_with_different_teachers_and_rooms(self):
        self.link("o0", "o1")
        a, b = self.s.query(D.Section).order_by(D.Section.course_id).all()
        a.faculty_person_id, b.faculty_person_id = "f0", "f1"
        self.s.add(D.TimetableEntry(id="slot", tenant_id="t_main", section_id=a.id, day_of_week=0, start_time="09:00", end_time="10:00", room="Room 1", status="active"))
        self.s.commit()
        slot = SimpleNamespace(day_of_week=0, start_time="09:30", end_time="10:30", room="Room 2", effective_from="", effective_to="")
        with self.assertRaises(HTTPException) as error:
            _validate_timetable_slot(self.s, b, slot)
        self.assertEqual(error.exception.status_code, 409)
        slot.start_time, slot.end_time = "10:00", "11:00"
        _validate_timetable_slot(self.s, b, slot)


if __name__ == "__main__":
    unittest.main()
