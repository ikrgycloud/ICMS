"""Academic deletion is authorized, dependency-safe and atomic with its audit."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from isolated_test_environment import prepare
prepare()

import json
import os
import unittest
from uuid import uuid4
from unittest.mock import patch
from fastapi import HTTPException
from sqlalchemy import create_engine, event
from sqlalchemy.schema import CreateSchema, DropSchema
from sqlalchemy.orm import Session
from authority import audit_hash
from models import Base, AuditLog, WorkflowInstance
import domain_models as D
from domain_api import delete_programme, delete_course, delete_course_offering, delete_section
from tenancy_context import database_id


class AcademicDeletionTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(os.environ.get('ICMS_ACADEMIC_TEST_DATABASE_URL', 'sqlite://'))
        self.schema = None
        if self.engine.dialect.name == 'postgresql':
            # Explicitly supplied disposable PostgreSQL only; isolate each test
            # in its own generated schema, including teardown.
            self.schema = 'academic_test_' + uuid4().hex
            with self.engine.begin() as connection:
                connection.execute(CreateSchema(self.schema))
            self.engine = self.engine.execution_options(schema_translate_map={None: self.schema})
        else:
            @event.listens_for(self.engine, 'connect')
            def foreign_keys(connection, _):
                connection.execute('PRAGMA foreign_keys=ON')
        Base.metadata.create_all(self.engine)
        self.s = Session(self.engine)
        self.scope = database_id.set('institute-a')
        self.ctx = {'sub': 'superadmin', 'tenant_id': 't_main', 'office_n': 28, 'role': 'Super Admin', 'auth_level': 'password'}
        self.s.add(D.Department(id='department', tenant_id='t_main', code='TST', name='Test Department'))
        self.s.commit()
        self.s.add(D.Program(id='programme', tenant_id='t_main', dept_id='department', code='TEST', name='Test Programme'))
        self.s.commit()
        self.s.add(D.Course(id='course', tenant_id='t_main', dept_id='department', program_id='programme', code='T101', title='Test Course'))
        self.s.commit()

    def tearDown(self):
        self.s.close()
        if self.schema:
            with self.engine.begin() as connection:
                connection.execute(DropSchema(self.schema, cascade=True))
        self.engine.dispose()
        database_id.reset(self.scope)

    def assert_blocked(self, function, identifier):
        with self.assertRaises(HTTPException) as caught:
            function(identifier, self.ctx, self.s)
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(self.s.query(AuditLog).count(), 0)
        return caught.exception.detail

    def test_delete_course_then_programme_preserves_hash_chain_and_snapshot(self):
        self.assertEqual(delete_course('course', self.ctx, self.s), {'ok': True})
        delete_programme('programme', self.ctx, self.s)
        self.assertIsNone(self.s.get(D.Course, 'course'))
        records = self.s.query(AuditLog).order_by(AuditLog.id).all()
        self.assertEqual(len(records), 2)
        self.assertEqual(json.loads(records[0].prev_state)['code'], 'T101')
        self.assertEqual(records[0].auth_level, 'password')
        previous = '0' * 64
        for row in records:
            self.assertEqual(row.prev_hash, previous)
            self.assertEqual(row.hash, audit_hash(previous, {'actor': row.actor, 'action': row.action, 'entity': row.entity, 'new_state': row.new_state}))
            self.assertEqual(row.tenant_id, 't_main')
            previous = row.hash
        with self.assertRaises(HTTPException) as repeated:
            delete_course('course', self.ctx, self.s)
        self.assertEqual(repeated.exception.status_code, 404)
        self.assertEqual(self.s.query(AuditLog).count(), 2)

    def test_programme_dependency_reports_courses(self):
        detail = self.assert_blocked(delete_programme, 'programme')
        self.assertIn('courses.program_id', detail['dependencies'])

    def test_course_outcome_history_blocks_delete(self):
        self.s.add(D.CourseOutcome(id='outcome', tenant_id='t_main', course_id='course', code='CO1'))
        self.s.commit()
        self.assertIn('course_outcomes.course_id', self.assert_blocked(delete_course, 'course')['dependencies'])

    def test_workflow_history_blocks_delete(self):
        self.s.add(WorkflowInstance(id='request', tenant_id='t_main', source_type='course', source_id='course', state='approved'))
        self.s.commit()
        self.assertIn('workflow_instances.source_id', self.assert_blocked(delete_course, 'course')['dependencies'])

    def test_wrong_tenant_looks_missing(self):
        with self.assertRaises(HTTPException) as caught:
            delete_course('course', {**self.ctx, 'tenant_id': 'other'}, self.s)
        self.assertEqual(caught.exception.status_code, 404)
        self.assertIsNotNone(self.s.get(D.Course, 'course'))

    def test_wrong_office_or_platform_session_cannot_delete(self):
        with self.assertRaises(HTTPException) as caught:
            delete_course('course', {**self.ctx, 'office_n': 4}, self.s)
        self.assertEqual(caught.exception.status_code, 403)
        token = database_id.set(None)
        try:
            with self.assertRaises(HTTPException) as caught:
                delete_course('course', self.ctx, self.s)
            self.assertEqual(caught.exception.status_code, 403)
        finally:
            database_id.reset(token)

    def test_audit_failure_rolls_back_delete(self):
        with patch('academic_deletion.write_audit', side_effect=RuntimeError('audit unavailable')):
            with self.assertRaises(RuntimeError):
                delete_course('course', self.ctx, self.s)
        self.assertIsNotNone(self.s.get(D.Course, 'course'))
        self.assertEqual(self.s.query(AuditLog).count(), 0)

    def test_commit_failure_rolls_back_both(self):
        with patch.object(self.s, 'commit', side_effect=RuntimeError('commit unavailable')):
            with self.assertRaises(RuntimeError):
                delete_course('course', self.ctx, self.s)
        self.assertIsNotNone(self.s.get(D.Course, 'course'))
        self.assertEqual(self.s.query(AuditLog).count(), 0)

    def test_offering_and_section_dependency_and_order(self):
        self.s.add(D.CourseOffering(id='offering', tenant_id='t_main', course_id='course', program_id='programme'))
        self.s.commit()
        self.s.add(D.Section(id='section', tenant_id='t_main', course_id='course', offering_id='offering', dept_id='department'))
        self.s.commit()
        self.assert_blocked(delete_course_offering, 'offering')
        self.s.add(D.TimetableEntry(id='entry', tenant_id='t_main', section_id='section'))
        self.s.commit()
        self.assertIn('timetable_entries.section_id', self.assert_blocked(delete_section, 'section')['dependencies'])
        self.s.delete(self.s.get(D.TimetableEntry, 'entry'))
        self.s.commit()
        delete_section('section', self.ctx, self.s)
        delete_course_offering('offering', self.ctx, self.s)
        self.assertEqual([r.action for r in self.s.query(AuditLog).order_by(AuditLog.id)], ['academics.section.delete', 'academics.course_offering.delete'])


if __name__ == '__main__':
    unittest.main()
