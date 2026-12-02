"""Payroll must use registered institute salaries, never fabricated data."""

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from isolated_test_environment import prepare
prepare()

import unittest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from models import Base
from database import TENANT
from tenancy_context import database_id
import domain_models as D
from portal_api import _ensure_payroll_run_entries, update_payroll_entry_status
from fastapi import HTTPException
from datetime import datetime


class PayrollRegistrationTests(unittest.TestCase):
    def test_registered_salary_and_payment_reference(self):
        engine = create_engine('sqlite://')
        Base.metadata.create_all(engine)
        token = database_id.set('institute')
        try:
            with Session(engine) as s:
                s.add_all([D.StaffMember(id='s', tenant_id=TENANT, emp_id='E1', name='Faculty', status='active'),
                           D.StaffMember(id='unconfigured', tenant_id=TENANT, emp_id='E2', name='Other', status='active'),
                           D.PayrollEmployee(id='p', tenant_id=TENANT, staff_member_id='s', employee_code='E1', status='active'),
                           D.PayrollSalaryStructure(id='salary', tenant_id=TENANT, employee_id='p', basic_pay=12000, hra=4000, other_earnings=4000, effective_from=datetime.utcnow()),
                           D.PayrollRun(id='run', tenant_id=TENANT, payroll_month='2026-11', run_name='November')])
                s.commit()
                self.assertEqual(_ensure_payroll_run_entries(s, s.get(D.PayrollRun, 'run')), 1)
                s.commit()
                entry = s.query(D.PayrollEntry).one()
                self.assertEqual(entry.gross_salary, 20000)
                self.assertEqual(s.query(D.PayrollEmployee).count(), 1)
                self.assertEqual(_ensure_payroll_run_entries(s, s.get(D.PayrollRun, 'run')), 0)
                with self.assertRaises(HTTPException):
                    update_payroll_entry_status(entry.id, {'status':'paid'}, {'office_n':23, 'sub':'accounts'}, s)
                update_payroll_entry_status(entry.id, {'status':'paid', 'reference':'BANK-123'}, {'office_n':23, 'sub':'accounts'}, s)
                self.assertEqual(s.query(D.PayrollPaymentPosting).one().bank_ref_no, 'BANK-123')
        finally:
            database_id.reset(token)
            engine.dispose()
