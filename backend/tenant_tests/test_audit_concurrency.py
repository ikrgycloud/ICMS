"""Both audit entry points must append to one serialized database chain."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from isolated_test_environment import prepare
prepare()

import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateSchema, DropSchema
from authority import audit_hash
from core import write_audit
from main import write_audit as identity_audit
from models import AuditLog


class AuditConcurrencyTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.TemporaryDirectory(prefix='icms-audit-chain-')
        self.engine = create_engine(os.environ.get('ICMS_ACADEMIC_TEST_DATABASE_URL') or
                                   f'sqlite:///{Path(self.root.name).as_posix()}/audit.sqlite3')
        self.schema = None
        if self.engine.dialect.name == 'postgresql':
            self.schema = 'audit_test_' + uuid4().hex
            with self.engine.begin() as connection:
                connection.execute(CreateSchema(self.schema))
            self.engine = self.engine.execution_options(schema_translate_map={None: self.schema})
        AuditLog.__table__.create(self.engine)

    def tearDown(self):
        if self.schema:
            with self.engine.begin() as connection:
                connection.execute(DropSchema(self.schema, cascade=True))
        self.engine.dispose()
        self.root.cleanup()

    def test_concurrent_identity_and_domain_writers_have_no_fork(self):
        def append(index):
            with Session(self.engine) as session:
                writer = write_audit if index % 2 else identity_audit
                writer(session, f'actor-{index}', 'Test actor', 28, 'concurrency.test', f'object:{index}', new_state='DONE')
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(append, range(18)))
        with Session(self.engine) as session:
            rows = session.query(AuditLog).order_by(AuditLog.id).all()
            self.assertEqual(len(rows), 18)
            previous = '0' * 64
            for row in rows:
                self.assertEqual(row.prev_hash, previous)
                self.assertEqual(row.hash, audit_hash(previous, {'actor': row.actor, 'action': row.action, 'entity': row.entity, 'new_state': row.new_state}))
                previous = row.hash

    def test_rollback_does_not_advance_chain(self):
        with Session(self.engine) as session:
            write_audit(session, 'actor', 'Test', 28, 'rolled_back', 'object', commit=False)
            session.rollback()
        with Session(self.engine) as session:
            row = write_audit(session, 'actor', 'Test', 28, 'committed', 'object')
            self.assertEqual(row.prev_hash, '0' * 64)
            self.assertEqual(session.query(AuditLog).count(), 1)


if __name__ == '__main__':
    unittest.main()
