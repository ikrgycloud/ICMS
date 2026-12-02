"""Real HTTP auth checks against disposable persisted identity changes."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from isolated_test_environment import prepare
prepare()

import unittest
from unittest.mock import patch
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from authority import issue_token
from core import auth
from models import Base, Person, User
from tenancy_context import database_id


class AuthorityRevocationTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.factory = sessionmaker(bind=self.engine)
        with self.factory() as s:
            s.add(Person(id='person', tenant_id='t_main', name='Test Identity'))
            s.flush()
            s.add(User(id='user', person_id='person', tenant_id='t_main', office_n=4, role='Principal',
                       scope_level='campus', scope_ref='campus-a', status='active'))
            s.commit()
        self.app = FastAPI()
        @self.app.get('/private')
        def private(ctx=Depends(auth)):
            return {'office': ctx['office_n'], 'scope': ctx['scope_ref']}
        self.client = TestClient(self.app)
        self.patch = patch('core.SessionLocal', self.factory)
        self.patch.start()
        self.token = issue_token('user', 't_main', 4, 'Principal', 'campus', 'campus-a', 'password')

    def tearDown(self):
        self.client.close()
        self.patch.stop()
        self.engine.dispose()

    def request(self, token=None):
        return self.client.get('/private', headers={'Authorization': 'Bearer ' + (token or self.token)})

    def change(self, **values):
        with self.factory() as s:
            user = s.get(User, 'user')
            for key, value in values.items():
                setattr(user, key, value)
            s.commit()

    def test_current_authority_and_internal_lens_remain_valid(self):
        self.assertEqual(self.request().status_code, 200)
        lens = issue_token('user', 't_main', 4, 'Internal office lens', 'campus', 'campus-a', 'password')
        self.assertEqual(self.request(lens).status_code, 200)

    def test_office_change_revokes_old_token(self):
        self.change(office_n=14, role='Lecturer')
        self.assertEqual(self.request().status_code, 401)

    def test_scope_change_revokes_old_token(self):
        self.change(scope_ref='campus-b')
        self.assertEqual(self.request().status_code, 401)

    def test_scope_level_change_revokes_old_token(self):
        self.change(scope_level='department')
        self.assertEqual(self.request().status_code, 401)

    def test_inactive_user_and_wrong_tenant_are_rejected(self):
        self.change(status='inactive')
        self.assertEqual(self.request().status_code, 401)
        self.change(status='active')
        token = issue_token('user', 'other', 4, 'Principal', 'campus', 'campus-a', 'password')
        self.assertEqual(self.request(token).status_code, 401)

    def test_platform_workspace_scope_exception_does_not_bypass_identity(self):
        self.change(office_n=28, role='Super Admin', scope_level='global', scope_ref='scope_global')
        context = database_id.set('selected-institute')
        try:
            token = issue_token('user', 't_main', 28, 'Super Admin', 'institute', 'selected-institute', 'password')
        finally:
            database_id.reset(context)
        @self.app.middleware('http')
        async def selected_institute(request, call_next):
            context = database_id.set('selected-institute')
            try:
                return await call_next(request)
            finally:
                database_id.reset(context)
        with patch('institutes.ControlSession', self.factory):
            self.assertEqual(self.request(token).status_code, 200)
            self.change(role='System Administrator')
            self.assertEqual(self.request(token).status_code, 401)


if __name__ == '__main__':
    unittest.main()
