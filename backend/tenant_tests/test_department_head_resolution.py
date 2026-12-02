
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from isolated_test_environment import prepare
prepare()

import unittest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from models import Base, User, Person
import domain_models as D
from teaching import department_head_staff
from faculty_api import _leave_reviewer


class DepartmentHeadResolutionTests(unittest.TestCase):
    def setUp(self):
        self.engine=create_engine('sqlite://')
        Base.metadata.create_all(self.engine)
        self.s=Session(self.engine)
        self.s.add(Person(id='person_hod',tenant_id='t',name='Department Head'))
        self.s.add(User(id='user_hod',tenant_id='t',person_id='person_hod',username='hod',office_n=10,status='active'))
        self.department=D.Department(id='dept',tenant_id='t',name='CSE',hod_person_id='person_hod')
        self.s.add(self.department)
        self.s.add(D.StaffMember(id='staff_hod',tenant_id='t',emp_id='HOD',name='Head',user_id='user_hod',dept_id='dept',status='active'))
        self.s.add(D.StaffMember(id='faculty',tenant_id='t',emp_id='FAC',name='Faculty',dept_id='dept',status='active'))
        self.s.commit()

    def tearDown(self):
        self.s.close();self.engine.dispose()

    def test_superadmin_person_reference_and_legacy_staff_reference_route_leave(self):
        leave=D.LeaveRequest(staff_id='faculty')
        for reference in ('person_hod','staff_hod'):
            self.department.hod_person_id=reference;self.s.commit()
            self.assertEqual(department_head_staff(self.s,self.department).user_id,'user_hod')
            self.assertEqual(_leave_reviewer(self.s,leave,1),'user_hod')

    def test_inactive_or_other_department_hod_is_not_used(self):
        staff=self.s.get(D.StaffMember,'staff_hod')
        staff.status='inactive';self.s.commit()
        self.assertIsNone(department_head_staff(self.s,self.department))
        staff.status='active';staff.dept_id='another';self.s.commit()
        self.assertIsNone(department_head_staff(self.s,self.department))
