"""Run independently: python -m unittest discover -s tenant_tests -v.

Uses temporary databases, never backend/.env's database or existing demo data.
"""
import os
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from isolated_test_environment import prepare
TEST_ROOT = prepare()

from fastapi.testclient import TestClient
from sqlalchemy import inspect
from sqlalchemy.orm import sessionmaker
from main import app
from authority import pwhash, decode_token, issue_token
from database import Base, engine, SessionLocal, TENANT
from models import OutboundEmail, Person, User, Tenant
from institute_models import Institute, EmployeeDirectory
from institutes import ensure_registry, ControlSession, institute_engine, institute_context, register_student_login, _engines
import domain_models as D


class InstituteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Base.metadata.create_all(engine)
        ensure_registry()
        with SessionLocal() as s:
            s.add(Tenant(id=TENANT, name="Management"))
            for office_n, name, role in [(1, "chairman", "chairman"), (2, "vice_chairman", "vice_chairman"),
                                         (4, "principal", "principal"), (28, "superadmin", "Super Admin")]:
                s.add(Person(id=f"p{office_n}", tenant_id=TENANT, name=name))
                s.flush()
                s.add(User(id=f"u{office_n}", person_id=f"p{office_n}", tenant_id=TENANT,
                           username=name, password_hash=pwhash("management123"), role=role,
                           office_n=office_n, scope_level="global", scope_ref="scope_global", mfa_enabled=False))
            s.commit()
        cls.client = TestClient(app)
        cls.chairman = cls.login("chairman", "management123")["token"]
        cls.vice = cls.login("vice_chairman", "management123")["token"]
        cls.superadmin = cls.login("superadmin", "management123")["token"]
        cls.a = cls.create_institute("Sunrise College", cls.superadmin)
        cls.b = cls.create_institute("River College", cls.superadmin)

    @classmethod
    def tearDownClass(cls):
        cls.client.close()
        for target in _engines.values():
            target.dispose()
        engine.dispose()
        TEST_ROOT.cleanup()

    @classmethod
    def login(cls, username, password, **extra):
        response = cls.client.post("/api/auth/login", json={"username": username, "password": password, **extra})
        assert response.status_code == 200, response.text
        return response.json()

    @staticmethod
    def headers(token):
        return {"Authorization": f"Bearer {token}"}

    @classmethod
    def create_institute(cls, name, token):
        response = cls.client.post("/api/institutes", headers=cls.headers(token), json={"name": name, "location": "Hyderabad"})
        assert response.status_code == 201, response.text
        row = response.json()["institute"]
        assert row["status"] == "active", row
        return row

    def employee(self, institute, office_n=4):
        response = self.client.post(f"/api/institutes/{institute['id']}/employees", headers=self.headers(self.superadmin),
                                    json={"name": "Test Employee", "office_n": office_n, "password": "employee123", "email": "employee@example.test"})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["employee"]

    def test_separate_empty_databases_and_reference_data(self):
        with ControlSession() as registry:
            first, second = registry.get(Institute, self.a["id"]), registry.get(Institute, self.b["id"])
        self.assertNotEqual(institute_engine(first).url.database, institute_engine(second).url.database)
        for row in (first, second):
            with sessionmaker(bind=institute_engine(row))() as s:
                self.assertEqual(s.query(D.Student).count(), 0)
                self.assertEqual(s.query(User).filter(User.username == "chairman").count(), 0)
                self.assertIsNotNone(s.get(D.Campus, "campus_institute"))
                self.assertNotIn("managed_institutes", inspect(s.bind).get_table_names())

    def test_campus_groups_aggregate_isolated_colleges_with_explicit_head_grants(self):
        from institute_models import CampusGroup, CampusCollege, CampusLeadership
        headers = self.headers(self.superadmin)
        created = self.client.post('/api/campus-groups', headers=headers,
            json={'code': 'TEST-CAMPUS', 'name': 'Test Campus', 'location': 'Chennai'})
        self.assertEqual(created.status_code, 201, created.text)
        campus = created.json()['campus']['id']
        duplicate = self.client.post('/api/campus-groups', headers=headers,
            json={'code': 'test-campus', 'name': 'Duplicate Campus', 'location': 'Chennai'})
        self.assertEqual(duplicate.status_code, 409)
        for institute in (self.a, self.b):
            linked = self.client.post(f'/api/campus-groups/{campus}/colleges', headers=headers,
                                      json={'institute_id': institute['id']})
            self.assertEqual(linked.status_code, 200, linked.text)
        repeated = self.client.post(f'/api/campus-groups/{campus}/colleges', headers=headers, json={'institute_id': self.a['id']})
        self.assertTrue(repeated.json()['already_associated'])
        head_a, head_b = self.employee(self.a, 3), self.employee(self.b, 3)
        login_a = self.login(head_a['employee_id'], 'employee123')
        login_b = self.login(head_b['employee_id'], 'employee123')
        head_headers = self.headers(login_a['token'])
        self.assertEqual(self.client.get(f'/api/campus-groups/{campus}', headers=head_headers).status_code, 403)
        self.assertEqual(self.client.post('/api/campus-groups', headers=head_headers,
            json={'code': 'DENIED', 'name': 'Denied', 'location': 'Chennai'}).status_code, 403)
        granted = self.client.post(f'/api/campus-groups/{campus}/leaders', headers=headers,
            json={'institute_id': self.a['id'], 'employee_id': head_a['employee_id']})
        self.assertEqual(granted.status_code, 200, granted.text)
        self.assertEqual(self.client.get(f'/api/campus-groups/{campus}', headers=self.headers(login_b['token'])).status_code, 403)
        summary = self.client.get(f'/api/campus-groups/{campus}', headers=head_headers)
        self.assertEqual(summary.status_code, 200, summary.text)
        result = summary.json()
        self.assertEqual({row['id'] for row in result['colleges']}, {self.a['id'], self.b['id']})
        self.assertTrue(result['complete'])
        self.assertEqual(result['totals']['employees'], sum(row['counts']['employees'] for row in result['colleges']))
        self.assertNotIn('password', summary.text)
        self.assertNotIn('student_ids', summary.text)
        self.assertEqual(result['leaders'], [])  # Grant identities are admin-only.
        with ControlSession() as registry:
            self.assertEqual(registry.query(CampusCollege).filter_by(campus_id=campus).count(), 2)
            self.assertIsNotNone(registry.get(CampusLeadership, (campus, self.a['id'], login_a['user']['id'])))
        other = self.client.post('/api/campus-groups', headers=headers,
            json={'code': 'OTHER-CAMPUS', 'name': 'Other Campus', 'location': 'Pune'}).json()['campus']['id']
        self.assertEqual(self.client.get(f'/api/campus-groups/{other}', headers=head_headers).status_code, 403)
        self.assertEqual(self.client.post(f'/api/campus-groups/{other}/colleges', headers=headers,
            json={'institute_id': self.a['id']}).status_code, 409)
        from campus_api import college_summary as actual_summary
        def unavailable(institute):
            if institute.id == self.b['id']:
                return {'id': institute.id, 'name': institute.name, 'code': institute.code, 'status': 'unavailable', 'counts': None}
            return actual_summary(institute)
        with patch('campus_api.college_summary', side_effect=unavailable):
            partial = self.client.get(f'/api/campus-groups/{campus}', headers=head_headers).json()
            self.assertFalse(partial['complete'])
            self.assertEqual(partial['totals']['employees'], next(r for r in partial['colleges'] if r['id'] == self.a['id'])['counts']['employees'])
        revoked = self.client.delete(f"/api/campus-groups/{campus}/leaders/{self.a['id']}/{login_a['user']['id']}", headers=headers)
        self.assertEqual(revoked.status_code, 200, revoked.text)
        self.assertEqual(self.client.get(f'/api/campus-groups/{campus}', headers=head_headers).status_code, 403)
        self.assertEqual(self.client.get('/api/campus-groups').status_code, 401)

    def test_connector_preferences_are_durable_and_institute_scoped(self):
        def workspace(institute):
            response = self.client.post(f"/api/institutes/{institute['id']}/open-workspace", headers=self.headers(self.superadmin))
            self.assertEqual(response.status_code, 200, response.text)
            return self.headers(response.json()['token'])
        first, second = workspace(self.a), workspace(self.b)
        def connector(headers):
            response = self.client.get('/api/integrations', headers=headers)
            self.assertEqual(response.status_code, 200, response.text)
            return next(item for item in response.json()['integrations'] if item['key'] == 'lms')
        self.assertFalse(connector(first)['enabled'])
        changed = self.client.post('/api/integrations/toggle', headers=first, json={'key': 'lms'})
        self.assertEqual(changed.status_code, 200, changed.text)
        self.assertTrue(changed.json()['enabled'])
        self.assertEqual(changed.json()['health'], 'unconfigured')
        self.assertIsNone(changed.json()['last_sync'])
        self.assertFalse(connector(second)['enabled'])
        self.assertTrue(connector(workspace(self.a))['enabled'])
        sync = self.client.post('/api/integrations/sync', headers=first, json={'key': 'lms'})
        self.assertEqual(sync.status_code, 501)
        self.assertIsNone(connector(first)['last_sync'])
        principal = self.employee(self.b)
        token = self.login(principal['employee_id'], 'employee123')['token']
        denied = self.client.post('/api/integrations/toggle', headers=self.headers(token), json={'key': 'lms'})
        self.assertEqual(denied.status_code, 403)
        self.assertFalse(connector(second)['enabled'])

    def test_employee_transfer_revokes_previously_issued_token(self):
        employee = self.employee(self.b)
        previous = self.login(employee['employee_id'], 'employee123')['token']
        self.assertEqual(self.client.get('/api/me', headers=self.headers(previous)).status_code, 200)
        changed = self.client.put(f"/api/institutes/{self.b['id']}/employees/{employee['employee_id']}",
            headers=self.headers(self.superadmin), json={'name': 'Transferred Employee', 'office_n': 14})
        self.assertEqual(changed.status_code, 200, changed.text)
        self.assertEqual(self.client.get('/api/me', headers=self.headers(previous)).status_code, 401)
        new_login = self.login(employee['employee_id'], 'employee123')
        self.assertEqual(new_login['user']['office_n'], 14)

    def test_employees_can_login_all_three_roles_and_switch_role(self):
        for office_n in (3, 4, 24):
            employee = self.employee(self.a, office_n)
            self.assertTrue(employee["employee_id"].startswith(self.a["code"] + "-EMP"))
            session = self.login(employee["employee_id"], "employee123")
            token = session["token"]
            self.assertEqual(session["user"]["office_n"], office_n)
            self.assertEqual(session["user"]["institute_id"], self.a["id"])
            self.assertEqual(decode_token(token)["database_id"], self.a["id"])
            for endpoint in ("/api/me", "/api/workspace", "/api/notifications"):
                self.assertEqual(self.client.get(endpoint, headers=self.headers(token)).status_code, 200, endpoint)
            response = self.client.post("/api/auth/switch-role", headers=self.headers(token), json={"role": session["user"]["internal_roles"][0]})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(decode_token(response.json()["token"])["database_id"], self.a["id"])
            self.assertEqual(self.client.get("/api/institutes", headers=self.headers(token)).status_code, 403)

    def test_hr_faculty_registration_is_institute_scoped(self):
        hr = self.employee(self.a, 24)
        hr_token = self.login(hr["employee_id"], "employee123")["token"]
        response = self.client.get('/api/institutes/faculty-onboarding/options', headers=self.headers(hr_token))
        self.assertEqual(response.status_code, 200, response.text)
        with ControlSession() as registry:
            row = registry.get(Institute, self.a['id'])
        with institute_context(row), SessionLocal() as s:
            department = D.Department(id='faculty_test_dept', tenant_id=TENANT, name='Faculty Test', code='FAC', status='active')
            s.add(department); s.commit()
        required = ['father_name','mother_name','gender','nationality','permanent_address','present_address','state','district','city','pin_code','emergency_name','emergency_phone','emergency_relationship','employment_type','work_location','salary_structure','bank_holder','bank_account','ifsc','bank_name']
        details = {key: 'Test' for key in required}
        details.update(employment_type='Permanent', date_of_birth='1990-01-01', joining_date='2026-01-01', basic_salary='20000', hra='5000', gross_salary='25000', bank_account='1234567890', ifsc='SBIN0001234')
        body = {'name':'Faculty Test', 'email':'faculty@example.test', 'phone':'9999999999', 'office_n':13, 'department_id':'faculty_test_dept', 'password':'example-password', 'details':details, 'documents':[{'kind':'photograph','filename':'test.png','content_type':'image/png','data':'iVBORw0KGgo='}]}
        for office_n, category in [(19, 'Library'), (27, 'IT and technical services'), (29, 'Facilities and maintenance'), (31, 'Transport'), (34, 'Security')]:
            staff_body = {**body, 'email': f'staff{office_n}@example.test', 'office_n': office_n, 'department_id': '', 'details': {**details, 'employee_category': category}}
            created = self.client.post('/api/institutes/faculty-onboarding', headers=self.headers(hr_token), json=staff_body)
            self.assertEqual(created.status_code, 201, created.text)
            self.assertEqual(self.login(created.json()['employee']['employee_id'], 'example-password')['user']['office_n'], office_n)
        for patch_details in [
            {'employment_type': 'Contract'},
            {'employment_type': 'Contract', 'contract_end_date': '2025-01-01'},
            {'employment_type': 'Outsourced', 'contract_end_date': '2027-01-01'},
            {'employee_category': 'Transport'},
            {'employment_type': 'Unknown'},
        ]:
            invalid = self.client.post('/api/institutes/faculty-onboarding', headers=self.headers(hr_token), json={**body, 'details': {**details, **patch_details}})
            self.assertEqual(invalid.status_code, 422, invalid.text)
        outsourced = self.client.post('/api/institutes/faculty-onboarding', headers=self.headers(hr_token), json={**body, 'email': 'outsourced@example.test', 'office_n': 29, 'department_id': '', 'details': {**details, 'employee_category': 'Facilities and maintenance', 'employment_type': 'Outsourced', 'contract_end_date': '2027-01-01', 'agency_name': 'Campus Services'}})
        self.assertEqual(outsourced.status_code, 201, outsourced.text)
        invalid_bank = self.client.post('/api/institutes/faculty-onboarding', headers=self.headers(hr_token),
            json={**body, 'details': {**details, 'ifsc': 'SBINO001234'}})
        self.assertEqual(invalid_bank.status_code, 422)
        self.assertIn('before creating the faculty account', invalid_bank.json()['detail'])
        with institute_context(row), SessionLocal() as s:
            self.assertIsNone(s.query(D.FacultyRegistration).join(D.StaffMember, D.FacultyRegistration.staff_id == D.StaffMember.id).filter(D.StaffMember.office_n == 13).first())
        response = self.client.post('/api/institutes/faculty-onboarding', headers=self.headers(hr_token),
            json={**body, 'details': {**details, 'ifsc': '  sbin0001234  '}})
        self.assertEqual(response.status_code, 201, response.text)
        employee_id = response.json()['employee']['employee_id']
        self.assertEqual(self.login(employee_id, 'example-password')['user']['office_n'], 13)
        self.assertEqual(self.client.get(f'/api/institutes/faculty-onboarding/{employee_id}', headers=self.headers(hr_token)).status_code, 200)
        self.assertEqual(self.client.get(f'/api/institutes/faculty-onboarding/{employee_id}', headers=self.headers(self.login(employee_id, 'example-password')['token'])).status_code, 403)
        opened = self.client.post(f"/api/institutes/{self.a['id']}/open-workspace", headers=self.headers(self.superadmin))
        self.assertEqual(opened.status_code, 200, opened.text)
        scoped_admin = opened.json()['token']
        self.assertEqual(self.client.get(f'/api/institutes/faculty-onboarding/{employee_id}', headers=self.headers(scoped_admin)).status_code, 200)
        second = self.client.post('/api/institutes/faculty-onboarding', headers=self.headers(scoped_admin), json={**body, 'email':'faculty2@example.test'})
        self.assertEqual(second.status_code, 201, second.text)
        with institute_context(row), SessionLocal() as s:
            staff = s.query(D.StaffMember).filter_by(emp_id=employee_id).one()
            self.assertEqual(staff.dept_id, 'faculty_test_dept')
            self.assertIsNotNone(s.query(D.FacultyRegistration).filter_by(staff_id=staff.id).one())
            self.assertIsNotNone(s.query(D.PayrollEmployee).filter_by(staff_member_id=staff.id).one())
            self.assertEqual(s.query(D.PayrollEmployee).filter_by(staff_member_id=staff.id).one().bank_ifsc, 'SBIN0001234')
            from email_notifications import readable_email_body, process_email_outbox
            from io import BytesIO
            from pypdf import PdfReader
            offer = s.query(D.FacultyDocument).filter_by(staff_id=staff.id, kind='generated_offer').one()
            pdf_text = '\n'.join(page.extract_text() for page in PdfReader(BytesIO(offer.content)).pages)
            for expected in ('Faculty Test', '20,000.00', '5,000.00', '25,000.00', '300,000.00', 'Gross salary'):
                self.assertIn(expected, pdf_text)
            self.assertNotIn('example-password', pdf_text)
            self.assertNotIn(employee_id, pdf_text)
            mail = s.query(OutboundEmail).filter_by(event_key=f'faculty-onboarding:{staff.id}').one()
            self.assertNotIn('example-password', mail.body)
        # Prove a newly onboarded faculty record can be assigned to a real
        # course offering/section through the existing authorized API.
        with institute_context(row), SessionLocal() as s:
            s.add(D.Program(id='onboard_program', tenant_id=TENANT, dept_id='faculty_test_dept', code='ONB', name='Onboarding Programme'))
            s.commit()
            s.add(D.Course(id='onboard_course', tenant_id=TENANT, dept_id='faculty_test_dept', program_id='onboard_program', code='ONB101', title='Onboarding Course', credits=3))
            s.commit()
            s.add(D.CourseOffering(id='onboard_offering', tenant_id=TENANT, course_id='onboard_course', program_id='onboard_program', academic_year='2026-27', term='Odd'))
            s.commit()
            s.add(D.Section(id='onboard_section', tenant_id=TENANT, course_id='onboard_course', offering_id='onboard_offering', dept_id='faculty_test_dept', section_code='A', term='Odd'))
            s.commit()
            faculty_id = s.query(D.StaffMember).filter_by(emp_id=employee_id).one().id
        assigned = self.client.post('/api/academics/course-offerings/onboard_offering/superadmin-faculty',
            headers=self.headers(scoped_admin), json={'faculty_id': faculty_id, 'section_id': 'onboard_section'})
        self.assertEqual(assigned.status_code, 200, assigned.text)
        with institute_context(row), SessionLocal() as s:
            self.assertEqual(s.get(D.Section, 'onboard_section').faculty_person_id, faculty_id)
            self.assertIsNotNone(s.query(D.TeachingAllocation).filter_by(faculty_id=faculty_id, section_id='onboard_section', status='active').one())
            mail = s.query(OutboundEmail).filter_by(event_key=f'faculty-onboarding:{faculty_id}').one()
            clear = readable_email_body(mail.body)
            self.assertIn(f'Username: {employee_id}', clear)
            self.assertIn('Initial password: example-password', clear)
            self.assertEqual(s.query(OutboundEmail).filter_by(notification_id=f'welcome_{staff.user_id}').count(), 1)
            delivered = []
            with patch.dict(os.environ, {'SMTP_HOST': 'smtp.example.test', 'SMTP_FROM': 'hr@example.test', 'SMTP_ENABLED': 'true'}), patch('email_notifications.send_message', side_effect=lambda message, settings: delivered.append(message) or True):
                process_email_outbox(s)
            message = next(message for message in delivered if message['To'] == body['email'] and list(message.iter_attachments()))
            self.assertIn('Initial password: example-password', message.get_body(preferencelist=('plain',)).get_content())
            self.assertEqual(list(message.iter_attachments())[0].get_filename(), 'Faculty-Offer-Letter.pdf')
            s.refresh(mail)
            self.assertEqual(mail.status, 'sent')
            self.assertNotIn('example-password', mail.body)

    def test_existing_api_reads_and_writes_remain_in_institute(self):
        employee = self.employee(self.a, 24)
        session = self.login(employee["employee_id"], "employee123")
        token = session["token"]
        # Shared HR API must expose only staff in A, despite a forged selector.
        response = self.client.get(f"/api/faculty-staff?institute={self.b['code']}", headers={**self.headers(token), "X-Institute-ID": self.b["id"]})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn(employee["employee_id"], response.text)
        self.assertNotIn("vice_chairman", response.text)
        # Reuse an existing self-service mutation, not a test-only data endpoint.
        response = self.client.put("/api/portal/faculty/profile", headers=self.headers(token), json={"phone": "9991234567", "office_hours": "Monday"})
        self.assertEqual(response.status_code, 200, response.text)
        with ControlSession() as registry:
            first, second = registry.get(Institute, self.a["id"]), registry.get(Institute, self.b["id"])
        with institute_context(first), SessionLocal() as s:
            self.assertEqual(s.query(D.StaffMember).filter_by(emp_id=employee["employee_id"]).one().phone, "9991234567")
        with institute_context(second), SessionLocal() as s:
            self.assertIsNone(s.get(User, session["user"]["id"]))
        with SessionLocal() as s:
            self.assertIsNone(s.get(User, session["user"]["id"]))

    def test_wrong_password_and_wrong_institute_are_rejected(self):
        employee = self.employee(self.a)
        token = self.login(employee["employee_id"], "employee123")["token"]
        for extra in ({"password": "wrong"}, {"password": "employee123", "institute_code": self.b["code"]}):
            response = self.client.post("/api/auth/login", json={"username": employee["employee_id"], **extra})
            self.assertEqual(response.status_code, 401, response.text)
        with ControlSession() as s:
            entry = s.get(EmployeeDirectory, employee["employee_id"].lower())
            row = s.get(Institute, entry.institute_id)
        with institute_context(row), SessionLocal() as s:
            user = s.get(User, entry.user_id)
            self.assertTrue(user.password_hash.startswith("pbkdf2_sha256$"))
            user.status = "inactive"
            s.commit()
        self.assertEqual(self.client.post("/api/auth/login", json={"username": employee["employee_id"], "password": "employee123"}).status_code, 401)
        self.assertEqual(self.client.get("/api/me", headers=self.headers(token)).status_code, 401)

    def test_student_login_is_scoped_and_roll_does_not_rename_account(self):
        institute = self.create_institute("Student Test College", self.superadmin)
        with ControlSession() as registry:
            row = registry.get(Institute, institute["id"])
        with institute_context(row), SessionLocal() as s:
            s.add(Person(id="student_test_person", tenant_id=TENANT, name="Test Student"))
            s.flush()
            s.add(User(id="student_test_user", tenant_id=TENANT, person_id="student_test_person",
                       username="student-test", password_hash=pwhash("student-password"),
                       office_n=36, role="Student", scope_level="individual", scope_ref="", status="active"))
            s.flush()
            s.add(D.Student(id="student_test_record", tenant_id=TENANT, roll_no="TESTROLL123",
                            name="Test Student", user_id="student_test_user"))
            s.commit()
        self.assertEqual(self.client.post("/api/auth/login", json={"username": "student-test", "password": "student-password"}).status_code, 401)
        register_student_login(institute["id"], "student_test_user", "student-test", "TESTROLL123")
        self.login("TESTROLL123", "student-password")
        self.login("student-test", "student-password")
        with institute_context(row), SessionLocal() as s:
            user = s.get(User, "student_test_user")
            self.assertEqual(user.username, "student-test")
            self.assertEqual(user.scope_ref, "student_test_record")
            user.status = "inactive"
            s.commit()
        self.assertEqual(self.client.post("/api/auth/login", json={"username": "TESTROLL123", "password": "student-password", "institute_code": institute["code"]}).status_code, 401)
        with SessionLocal() as s:
            self.assertIsNone(s.get(D.Student, "student_test_record"))

    def test_permissions_validation_and_forged_token(self):
        principal = self.login("principal", "management123")["token"]
        self.assertEqual(self.client.post("/api/institutes", headers=self.headers(principal), json={"name": "Denied", "location": "Delhi"}).status_code, 403)
        self.assertEqual(self.client.post("/api/institutes", headers=self.headers(self.chairman), json={"name": "Denied", "location": "Delhi"}).status_code, 403)
        self.assertEqual(self.client.post("/api/institutes", headers=self.headers(self.vice), json={"name": "Denied", "location": "Delhi"}).status_code, 403)
        self.assertEqual(self.client.get("/api/institutes").status_code, 401)
        for body in ({"name": "  ", "location": "  "}, {"name": "Valid", "location": "Delhi", "database_url": "sqlite:///forbidden"}):
            self.assertEqual(self.client.post("/api/institutes", headers=self.headers(self.superadmin), json=body).status_code, 422)
        # Chairman is currently a supported institute employee office; an
        # unknown office must still be rejected. Platform rights stay separate.
        self.assertEqual(self.client.post(f"/api/institutes/{self.a['id']}/employees", headers=self.headers(self.superadmin), json={"name": "Invalid office", "office_n": 999, "password": "employee123"}).status_code, 422)
        tampered = self.chairman.rsplit(".", 1)[0] + ".invalid"
        self.assertEqual(self.client.get("/api/me", headers=self.headers(tampered)).status_code, 401)

    def test_concurrent_creation_has_unique_employee_ids(self):
        with ThreadPoolExecutor(max_workers=3) as executor:
            employees = list(executor.map(lambda _: self.employee(self.b), range(3)))
        self.assertEqual(len({p["employee_id"] for p in employees}), 3)

    def test_connection_cache_is_bounded_without_losing_institute_data(self):
        with ControlSession() as registry:
            first, second = registry.get(Institute, self.a["id"]), registry.get(Institute, self.b["id"])
        with patch.dict(os.environ, {"INSTITUTE_ENGINE_CACHE_SIZE": "1"}):
            previous = institute_engine(first)
            institute_engine(second)
            self.assertEqual(len(_engines), 1)
            reopened = institute_engine(first)
            self.assertIsNot(previous, reopened)
            with sessionmaker(bind=reopened)() as s:
                self.assertEqual(s.get(Tenant, TENANT).name, self.a["name"])

    def test_failed_provisioning_can_be_retried(self):
        with patch("institutes.provision_database", side_effect=RuntimeError("test failure")):
            response = self.client.post("/api/institutes", headers=self.headers(self.superadmin), json={"name": "Retry College", "location": "Delhi"})
        row = response.json()["institute"]
        self.assertEqual(row["status"], "failed")
        response = self.client.post(f"/api/institutes/{row['id']}/retry", headers=self.headers(self.superadmin))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["institute"]["status"], "active")

    def test_parallel_requests_and_cross_database_token_fail_closed(self):
        employees = [self.employee(institute) for institute in (self.a, self.b)]
        sessions = [self.login(employee["employee_id"], "employee123") for employee in employees]
        def check(index):
            response = self.client.get("/api/me", headers=self.headers(sessions[index]["token"]))
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["user"]["id"], sessions[index]["user"]["id"])
            self.assertEqual(response.json()["user"]["institute_id"], (self.a, self.b)[index]["id"])
        with ThreadPoolExecutor(max_workers=4) as executor:
            list(executor.map(check, [0, 1] * 6))
        with ControlSession() as registry:
            row = registry.get(Institute, self.b["id"])
        with institute_context(row):
            forged = issue_token(sessions[0]["user"]["id"], TENANT, 4, "Principal", "campus", row.name, "password")
        self.assertEqual(self.client.get("/api/me", headers=self.headers(forged)).status_code, 401)

    def test_uploads_notifications_and_worker_use_institute_context(self):
        from io import BytesIO
        from unittest.mock import Mock
        from admission_storage import AdmissionDocumentStorage
        from evidence_storage import EvidenceStorageAdapter
        from core import notify
        from models import Notification
        import worker
        from sqlalchemy import text
        employee = self.employee(self.a)
        session = self.login(employee["employee_id"], "employee123")
        with ControlSession() as registry:
            first, second = registry.get(Institute, self.a["id"]), registry.get(Institute, self.b["id"])
        storage = AdmissionDocumentStorage()
        storage.bucket = "isolated-test-bucket"
        storage._client = Mock()
        storage._client.get_object.return_value = {"Body": BytesIO(b"private"), "ContentType": "text/plain"}
        with institute_context(first), SessionLocal() as s:
            key = storage.put("same-application", "proof.txt", b"private", "text/plain", "same-object")
            evidence_a = EvidenceStorageAdapter(root=Path(TEST_ROOT.name) / "evidence")
            evidence_key, _ = evidence_a.put(b"private", "proof.txt", TENANT)
            notify(s, "user_4", "Office delivery test", "Private notification")
            self.assertTrue(s.query(Notification).filter_by(user_id=session["user"]["id"], title="Office delivery test").count())
            self.assertFalse(s.query(Notification).filter_by(user_id="user_4").count())
            worker.ensure_queue()
            s.execute(text("INSERT INTO icms_jobs(id,queue,payload) VALUES ('isolated-noop', 'academic', '{\"operation\":\"noop\"}')"))
            s.commit()
            self.assertTrue(worker.run_once())
            self.assertEqual(s.execute(text("SELECT status FROM icms_jobs WHERE id='isolated-noop'")).scalar(), "completed")
        with institute_context(second), SessionLocal() as s:
            with self.assertRaises(FileNotFoundError):
                storage.read(key)
            evidence_b = EvidenceStorageAdapter(root=Path(TEST_ROOT.name) / "evidence")
            self.assertNotEqual(evidence_a.root, evidence_b.root)
            with self.assertRaises(FileNotFoundError):
                evidence_b.get(evidence_key)
            worker.ensure_queue()
            self.assertEqual(s.execute(text("SELECT COUNT(*) FROM icms_jobs WHERE id='isolated-noop'")).scalar(), 0)

    def test_smtp_queue_delivers_institute_and_employee_notifications(self):
        """Email is queued in its owning database and only sent by the worker."""
        from email_notifications import process_email_outbox

        class FakeSMTP:
            sent = []
            def __init__(self, *args, **kwargs): pass
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def starttls(self, *args, **kwargs): pass
            def login(self, *args, **kwargs): pass
            def send_message(self, message): self.sent.append(message)

        smtp = {"SMTP_ENABLED": "true", "SMTP_HOST": "smtp.example.test", "SMTP_PORT": "587",
                "SMTP_FROM": "no-reply@example.test", "SMTP_USERNAME": "", "SMTP_PASSWORD": "",
                "SMTP_TLS": "true", "SMTP_SSL": "false", "APP_PUBLIC_URL": "https://icms.example.test"}
        with patch.dict(os.environ, smtp, clear=False), patch("email_notifications.smtplib.SMTP", FakeSMTP):
            response = self.client.post("/api/institutes", headers=self.headers(self.superadmin), json={
                "name": "Email College", "location": "Pune", "email": "institute@example.test"})
            self.assertEqual(response.status_code, 201, response.text)
            institute = response.json()["institute"]
            with ControlSession() as s:
                setup = s.query(OutboundEmail).filter_by(event_key=f"institute-ready:{institute['id']}").one()
                self.assertEqual(setup.status, "queued")
                self.assertIn("Institute: Email College", setup.body)
                self.assertEqual(process_email_outbox(s)["sent"], 1)
                self.assertEqual(s.get(OutboundEmail, setup.id).status, "sent")
            employee = self.client.post(f"/api/institutes/{institute['id']}/employees", headers=self.headers(self.superadmin), json={
                "name": "Email Principal", "office_n": 4, "password": "employee123", "email": "principal@example.test"})
            self.assertEqual(employee.status_code, 201, employee.text)
            with ControlSession() as registry:
                row = registry.get(Institute, institute["id"])
            with sessionmaker(bind=institute_engine(row))() as s:
                # Notification IDs use the internal user id, so verify through the employee directory.
                directory = s.query(User).filter_by(username=employee.json()["employee"]["employee_id"].lower()).one()
                welcome = s.query(OutboundEmail).filter_by(notification_id=f"welcome_{directory.id}").one()
                self.assertEqual(welcome.recipient, "principal@example.test")
                self.assertNotIn("employee123", welcome.body)
                self.assertEqual(process_email_outbox(s)["sent"], 1)
                self.assertEqual(s.get(OutboundEmail, welcome.id).status, "sent")
        self.assertEqual(len(FakeSMTP.sent), 2)


if __name__ == "__main__":
    if "--serve" in sys.argv:
        # Dedicated disposable API for the browser test. No live app DB is used.
        import uvicorn
        InstituteTests.setUpClass()
        app.router.on_startup.clear()
        try:
            uvicorn.run(app, host="127.0.0.1", port=8934)
        finally:
            InstituteTests.tearDownClass()
    else:
        unittest.main()
