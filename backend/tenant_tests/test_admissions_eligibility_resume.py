"""Isolated coverage for recoverable, tenant-scoped eligibility evaluation."""

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from isolated_test_environment import prepare
prepare()

import json
import unittest
from datetime import datetime
from unittest.mock import patch

from fastapi import HTTPException
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

import domain_models as D
import admissions_eligibility_service as eligibility
from models import Base
from tenancy_context import database_id


class EligibilityResumeTests(unittest.TestCase):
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
                                 applicant_name='Test', email='test@example.test', current_status='DOCUMENT_VERIFIED',
                                 status_version=0, profile_json=json.dumps({'qualifying_percentage': 75})))
        self.s.add(D.AdmissionEligibilityRule(id='rule', tenant_id='tenant', cycle_id='cycle', program_id='program',
            rule_key='FIELD_COMPARISON', criteria_json=json.dumps({'field': 'qualifying_percentage', 'operator': '>=', 'value': 60}), active=True, version=1))
        self.s.commit()
        self.ctx = {'sub': 'platform-admin', 'tenant_id': 'tenant', 'office_n': 28,
                    'role': 'Super Admin', 'scope_level': 'institute'}
        self.context_token = database_id.set('institute')

    def tearDown(self):
        database_id.reset(self.context_token)
        self.s.close()
        self.engine.dispose()

    def test_superadmin_run_uses_real_foreign_keys_and_records_audit_actor(self):
        app, run = eligibility.evaluate_application(self.s, self.ctx, 'app', 0)
        self.assertEqual((app.current_status, run.outcome), ('ELIGIBLE', 'ELIGIBLE'))
        self.assertIsNone(run.initiated_by_user_id)
        self.assertEqual(json.loads(run.context_json)['actor_id'], 'platform-admin')
        check = self.s.query(D.ApplicationEligibilityCheck).filter_by(evaluation_run_id=run.id).one()
        self.assertEqual(check.outcome, 'PASS')
        self.assertIsNone(check.evaluated_by_user_id)

    def test_resume_stuck_pending_and_recover_completed_run(self):
        app = self.s.get(D.Application, 'app')
        app.current_status, app.status_version = 'ELIGIBILITY_PENDING', 1
        self.s.commit()
        app, run = eligibility.evaluate_application(self.s, self.ctx, 'app', 1)
        self.assertEqual((app.current_status, run.outcome), ('ELIGIBLE', 'ELIGIBLE'))
        app.current_status, app.status_version = 'ELIGIBILITY_PENDING', 3
        self.s.commit()
        app, recovered = eligibility.evaluate_application(self.s, self.ctx, 'app', 3)
        self.assertEqual(app.current_status, 'ELIGIBLE')
        self.assertEqual(recovered.id, run.id)
        self.assertEqual(self.s.query(D.EligibilityEvaluationRun).count(), 1)

    def test_failure_does_not_commit_start_or_result(self):
        with patch.object(eligibility, 'evaluate_rule', side_effect=RuntimeError('test interruption')):
            with self.assertRaises(RuntimeError):
                eligibility.evaluate_application(self.s, self.ctx, 'app', 0)
        self.s.rollback()
        self.assertEqual(self.s.get(D.Application, 'app').current_status, 'DOCUMENT_VERIFIED')
        self.assertEqual(self.s.query(D.EligibilityEvaluationRun).count(), 0)

    def test_stale_version_and_other_tenant_are_rejected(self):
        with self.assertRaises(HTTPException) as stale:
            eligibility.evaluate_application(self.s, self.ctx, 'app', 7)
        self.assertEqual(stale.exception.status_code, 409)
        with self.assertRaises(HTTPException) as other:
            eligibility.evaluate_application(self.s, {**self.ctx, 'tenant_id': 'other'}, 'app', 0)
        self.assertEqual(other.exception.status_code, 404)


if __name__ == '__main__':
    unittest.main()
