"""Merit and assessment regression tests with tenant foreign keys enabled."""

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from isolated_test_environment import prepare
prepare()

import json
import unittest

from fastapi import HTTPException
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

import domain_models as D
from admissions_phase4_service import calculate_merit, record_assessment
from admissions_schemas import AssessmentIn
from models import AuditLog, Base, Person, User
from tenancy_context import database_id


class SuperAdminMeritTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite:///:memory:')
        @event.listens_for(self.engine, 'connect')
        def enable_foreign_keys(connection, _):
            connection.execute('PRAGMA foreign_keys=ON')
        Base.metadata.create_all(self.engine)
        self.s = sessionmaker(bind=self.engine, autoflush=False)()
        self.s.add(D.AdmissionCycle(id='cycle', tenant_id='tenant', code='C', name='Admissions', academic_year='2026-27'))
        self.s.add(D.Program(id='program', tenant_id='tenant', code='IT', name='IT', level='UG'))
        self.s.commit()
        self.s.add(D.Application(id='app', tenant_id='tenant', cycle_id='cycle', selected_program_id='program',
            applicant_name='Test', email='test@example.test', current_status='ELIGIBLE', status_version=0,
            profile_json=json.dumps({'qualifying_percentage': 90})))
        self.s.commit()
        self.admin = {'sub': 'platform-admin', 'tenant_id': 'tenant', 'office_n': 28,
                      'role': 'Super Admin', 'scope_level': 'institute'}
        self.token = database_id.set('institute')

    def tearDown(self):
        database_id.reset(self.token)
        self.s.close()
        self.engine.dispose()

    def test_superadmin_merit_is_idempotent_and_actor_is_audited(self):
        first = calculate_merit(self.s, self.admin, 'app')
        again = calculate_merit(self.s, self.admin, 'app')
        self.assertEqual(first.id, again.id)
        self.assertEqual((again.merit_score, again.rank), (90, 1))
        self.assertIsNone(again.verified_by_user_id)
        self.assertEqual(json.loads(again.merit_context_json)['actor_id'], 'platform-admin')
        self.assertEqual(self.s.query(D.ApplicationAssessment).filter_by(application_id='app').count(), 1)
        self.assertEqual(self.s.query(AuditLog).filter_by(actor='platform-admin', action='admission.merit.calculate').count(), 2)

    def test_tenant_local_employee_remains_linked(self):
        self.s.add(Person(id='person', tenant_id='tenant', name='Officer'))
        self.s.flush()
        self.s.add(User(id='officer', tenant_id='tenant', person_id='person', username='officer',
                        password_hash='unused', office_n=15, role='Admission Officer'))
        self.s.commit()
        actor = {'sub': 'officer', 'tenant_id': 'tenant', 'office_n': 15, 'role': 'Admission Officer'}
        self.assertEqual(calculate_merit(self.s, actor, 'app').verified_by_user_id, 'officer')

    def test_superadmin_can_record_assessment_without_local_user(self):
        app = self.s.get(D.Application, 'app')
        app.current_status = 'ASSESSMENT_PENDING'
        self.s.commit()
        body = AssessmentIn(assessment_type='ENTRANCE_EXAM', score=80, max_score=100,
                            source='Verified test record', expected_status_version=0)
        app, assessment = record_assessment(self.s, self.admin, 'app', body)
        self.assertEqual(app.current_status, 'ALLOCATION_PENDING')
        self.assertIsNone(assessment.verified_by_user_id)

    def test_other_tenant_and_wrong_state_are_rejected(self):
        with self.assertRaises(HTTPException) as wrong_tenant:
            calculate_merit(self.s, {**self.admin, 'tenant_id': 'other'}, 'app')
        self.assertEqual(wrong_tenant.exception.status_code, 404)
        self.s.get(D.Application, 'app').current_status = 'SUBMITTED'
        self.s.commit()
        with self.assertRaises(HTTPException) as wrong_state:
            calculate_merit(self.s, self.admin, 'app')
        self.assertEqual(wrong_state.exception.status_code, 409)


if __name__ == '__main__':
    unittest.main()
