"""Requested 22-student invariant using disposable DB fixtures, not UI creation."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from isolated_test_environment import prepare
prepare()
import unittest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from fastapi import HTTPException
from models import Base
import domain_models as D
from student_sections_api import (StudentSectionIn, SubjectLinksIn, MembersIn,
    create_student_section, add_student_section_subjects, add_student_section_members, student_section_detail)


class RequestedRosterTests(unittest.TestCase):
    def test_twenty_two_students_five_subjects_and_capacity(self):
        engine = create_engine('sqlite://')
        try:
            Base.metadata.create_all(engine)
            with Session(engine) as session:
                ctx = dict(sub='qa-coordinator', tenant_id='t_main', office_n=17,
                           scope_level='department', scope_ref='qa-dept', role='Academic Coordinator')
                session.add(D.Department(id='qa-dept', tenant_id='t_main', code='CSE-QA-001', name='QA', status='active'))
                session.add(D.Program(id='qa-program', tenant_id='t_main', dept_id='qa-dept', code='BT-CSE-QA-001', name='QA Programme', duration_years=4))
                for number in range(1, 32):
                    session.add(D.Student(id=f'qa-student-{number}', tenant_id='t_main', dept_id='qa-dept', program_id='qa-program',
                        name=f'ICMS QA Student {number:03}', roll_no=f'ICMS-QA-2026-1129-{number:03}', semester=3, status='active'))
                for number, title in enumerate(['Database Management Systems','Operating Systems','Computer Networks','Mathematics','Python Programming']):
                    session.add(D.Course(id=f'qa-course-{number}', tenant_id='t_main', dept_id='qa-dept', program_id='qa-program', code=f'QA{number}', title=title, semester=3))
                    session.add(D.CourseOffering(id=f'qa-offering-{number}', tenant_id='t_main', course_id=f'qa-course-{number}', program_id='qa-program', academic_year='2026-27', term='QA-Odd', semester=3))
                    session.add(D.HODInput(id=f'qa-hod-{number}', tenant_id='t_main', offering_id=f'qa-offering-{number}', required_sections=1, required_faculty_count=1, expected_capacity=30, status='Submitted'))
                session.commit()
                group = create_student_section(StudentSectionIn(program_id='qa-program', academic_year='2026-27', term='QA-Odd', semester=3, code='A', capacity=30), ctx, session)['section']['id']
                # Exactly 22 students belong to the requested class; the other
                # nine fixtures are solely used to challenge capacity.
                students = [f'qa-student-{number}' for number in range(1, 23)]
                add_student_section_members(group, MembersIn(student_ids=students), ctx, session)
                add_student_section_subjects(group, SubjectLinksIn(offering_ids=[f'qa-offering-{number}' for number in range(5)]), ctx, session)
                add_student_section_members(group, MembersIn(student_ids=students), ctx, session)
                self.assertEqual(session.query(D.StudentSectionMember).count(), 22)
                self.assertEqual(session.query(D.Enrollment).filter_by(status='enrolled').count(), 110)
                detail = student_section_detail(group, ctx, session)
                self.assertEqual(detail['section']['student_count'], 22)
                self.assertEqual(detail['section']['subject_count'], 5)
                with self.assertRaises(HTTPException) as error:
                    add_student_section_members(group, MembersIn(student_ids=[f'qa-student-{number}' for number in range(23, 32)]), ctx, session)
                self.assertEqual(error.exception.status_code, 409)
                session.rollback()
                self.assertEqual(session.query(D.StudentSectionMember).count(), 22)
        finally:
            engine.dispose()
