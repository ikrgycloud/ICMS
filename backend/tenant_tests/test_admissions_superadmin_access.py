"""Admissions authorization checks using an isolated in-memory database."""

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from isolated_test_environment import prepare
prepare()

import unittest

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from admissions_phase5_service import _office
from admissions_service import transition_application
from models import Base
from tenancy_context import database_id
import domain_models as D


class AdmissionsSuperAdminAccessTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.session = sessionmaker(bind=self.engine)()
        self.session.add(D.Application(id="application", tenant_id="tenant-a", applicant_name="Test",
                                       email="test@example.test", current_status="SUBMITTED", status_version=0))
        self.session.commit()
        self.admin = {"sub": "platform-admin", "tenant_id": "tenant-a", "office_n": 28,
                      "role": "Super Admin", "scope_level": "institute", "auth_level": "mfa"}
        self.context_token = database_id.set("institute-a")

    def tearDown(self):
        database_id.reset(self.context_token)
        self.session.close()
        self.engine.dispose()

    def test_superadmin_can_review_but_cannot_skip_state_or_tenant(self):
        result = transition_application(self.session, self.admin, "application", "start_review", 0)
        self.assertEqual(result.current_status, "REVIEW_IN_PROGRESS")
        with self.assertRaises(HTTPException) as stale:
            transition_application(self.session, self.admin, "application", "start_review", 0)
        self.assertEqual(stale.exception.status_code, 409)
        other_tenant = {**self.admin, "tenant_id": "tenant-b"}
        with self.assertRaises(HTTPException) as denied:
            transition_application(self.session, other_tenant, "application", "request_correction", 1)
        self.assertEqual(denied.exception.status_code, 404)

    def test_superadmin_office_access_requires_selected_institute_and_role(self):
        _office(self.admin, {15})
        for actor in ({**self.admin, "role": "System Administrator"}, {**self.admin, "office_n": 4}):
            with self.assertRaises(HTTPException) as denied:
                _office(actor, {15})
            self.assertEqual(denied.exception.status_code, 403)
        token = database_id.set(None)
        try:
            with self.assertRaises(HTTPException) as denied:
                _office(self.admin, {15})
            self.assertEqual(denied.exception.status_code, 403)
        finally:
            database_id.reset(token)

    def test_system_administrator_remains_denied_from_review(self):
        actor = {**self.admin, "role": "System Administrator"}
        with self.assertRaises(HTTPException) as denied:
            transition_application(self.session, actor, "application", "start_review", 0)
        self.assertEqual(denied.exception.status_code, 403)


if __name__ == "__main__":
    unittest.main()
