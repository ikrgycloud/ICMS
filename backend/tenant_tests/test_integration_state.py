"""Connector preferences cannot claim sync success or survive failed auditing."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from isolated_test_environment import prepare
prepare()

import unittest
from unittest.mock import patch
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from integrations_api import ToggleIn, list_integrations, toggle_integration, sync_integration
from models import IntegrationState, AuditLog
from migrations.v0075_integration_state import upgrade


class IntegrationStateTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite://')
        upgrade(self.engine)
        AuditLog.__table__.create(self.engine)
        self.s = Session(self.engine)
        self.ctx = {'tenant_id': 'a', 'sub': 'it', 'office_n': 27, 'role': 'IT Manager'}

    def tearDown(self):
        self.s.close()
        self.engine.dispose()

    def test_defaults_are_honest_and_reads_do_not_create_state(self):
        result = list_integrations(self.ctx, self.s)
        self.assertEqual(result['summary']['healthy'], 0)
        self.assertTrue(all(not item['can_sync'] and not item['last_sync'] for item in result['integrations']))
        self.assertEqual(self.s.query(IntegrationState).count(), 0)

    def test_toggle_persists_and_does_not_change_other_tenant(self):
        toggle_integration(ToggleIn(key='lms'), self.ctx, self.s)
        self.s.close()
        self.s = Session(self.engine)
        self.assertTrue(self.s.get(IntegrationState, ('a', 'lms')).enabled)
        other = list_integrations({**self.ctx, 'tenant_id': 'b'}, self.s)
        self.assertFalse(next(item for item in other['integrations'] if item['key'] == 'lms')['enabled'])
        toggle_integration(ToggleIn(key='lms'), self.ctx, self.s)
        self.assertFalse(self.s.get(IntegrationState, ('a', 'lms')).enabled)
        self.assertEqual(self.s.query(AuditLog).count(), 2)

    def test_audit_failure_rolls_back_first_creation_and_toggle(self):
        with patch('integrations_api.write_audit', side_effect=RuntimeError('unavailable')):
            with self.assertRaises(RuntimeError):
                toggle_integration(ToggleIn(key='lms'), self.ctx, self.s)
        self.assertEqual(self.s.query(IntegrationState).count(), 0)

    def test_unimplemented_sync_and_unauthorized_toggle_have_no_side_effects(self):
        with self.assertRaises(HTTPException) as caught:
            sync_integration(ToggleIn(key='lms'), self.ctx, self.s)
        self.assertEqual(caught.exception.status_code, 501)
        with self.assertRaises(HTTPException) as caught:
            toggle_integration(ToggleIn(key='lms'), {**self.ctx, 'office_n': 4}, self.s)
        self.assertEqual(caught.exception.status_code, 403)
        self.assertEqual(self.s.query(AuditLog).count(), 0)

    def test_migration_can_be_reapplied_without_losing_configuration(self):
        toggle_integration(ToggleIn(key='lms'), self.ctx, self.s)
        upgrade(self.engine)
        self.assertTrue(self.s.get(IntegrationState, ('a', 'lms')).enabled)


if __name__ == '__main__':
    unittest.main()
