
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from isolated_test_environment import prepare
prepare()

import os
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from io import BytesIO
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from fastapi import HTTPException
from models import Base
import domain_models as D
from payroll_gateway import pay, configured, reconcile_pending, remote as gateway_remote
from tenancy_context import database_id
from datetime import datetime, date
from payroll_service import unpaid_leave, leave_snapshot
from database import TENANT
from models import User, Notification
from portal_api import create_payroll_run, payroll_runs, payroll_run_details, update_payroll_entry_status, my_payroll


class SalaryGatewayTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite://')
        Base.metadata.create_all(self.engine)
        self.s = Session(self.engine)
        self.token = database_id.set('institute')
        self.env = patch.dict(os.environ, {'RAZORPAYX_DATABASE_ID': 'institute', 'RAZORPAYX_KEY_ID': 'test',
                             'RAZORPAYX_KEY_SECRET': 'test', 'RAZORPAYX_ACCOUNT_NUMBER': '123'})
        self.env.start()
        self.ctx = {'office_n': 23, 'sub': 'accountant'}
        self.s.add_all([D.StaffMember(id='s', emp_id='E1', name='Employee Name', status='active'),
            D.PayrollEmployee(id='p', staff_member_id='s', employee_code='E1', bank_account_no='1234567890', bank_ifsc='SBIN0001234', status='active'),
            D.PayrollRun(id='r', payroll_month='2026-11', run_name='November'),
            D.PayrollEntry(id='e', employee_id='p', run_id='r', net_salary=20000, payment_status='pending')])
        self.s.commit()

    def tearDown(self):
        self.s.close()
        self.engine.dispose()
        database_id.reset(self.token)
        self.env.stop()

    def test_status_and_duplicate_reconciliation(self):
        with patch('payroll_gateway.remote', return_value={'id': 'pout_123', 'amount': 2000000, 'status': 'processing'}) as remote:
            self.assertEqual(pay('e', self.ctx, self.s)['status'], 'processing')
            self.assertEqual(remote.call_args.kwargs['payload']['amount'], 2000000)
            self.assertEqual(len(remote.call_args.kwargs['key']),36)
        with patch('payroll_gateway.remote', return_value={'id': 'pout_123', 'amount': 2000000, 'status': 'processed'}) as remote:
            self.assertEqual(pay('e', self.ctx, self.s)['status'], 'paid')
            remote.assert_called_once_with(payout_id='pout_123')
        self.assertEqual(self.s.query(D.PayrollPaymentPosting).count(), 1)
        with patch('payroll_gateway.remote', return_value={'id': 'pout_123', 'amount': 2000000, 'status': 'reversed'}):
            self.assertEqual(pay('e', self.ctx, self.s, refresh=True)['status'], 'failed')

    def test_provider_error_is_visible_and_bank_details_are_redacted(self):
        response = BytesIO(b'{"error":{"description":"Account 1234567890 cannot make payouts"}}')
        error = HTTPError('https://api.razorpay.com/v1/payouts',400,'Bad request',{},response)
        with patch('payroll_gateway.request.urlopen',side_effect=error):
            with self.assertRaises(HTTPException) as denied:
                gateway_remote(payload={'amount':2000000},key='12345678-1234-1234-1234-123456789012')
            self.assertEqual(denied.exception.status_code,422)
            self.assertIn('RazorpayX:',denied.exception.detail)
            self.assertIn('cannot make payouts',denied.exception.detail)
            self.assertNotIn('1234567890',denied.exception.detail)

    def test_employee_sees_confirmed_payment_payslip_and_one_receipt(self):
        self.s.add(User(id='employee', username='employee', role='Professor', office_n=11))
        self.s.get(D.StaffMember, 's').user_id = 'employee'
        self.s.commit()
        with patch('payroll_gateway.remote', return_value={'id':'pout_receipt','amount':2000000,'status':'processing'}):
            pay('e', self.ctx, self.s)
        self.assertEqual(self.s.query(D.PayrollPayslip).count(),0)
        pending = my_payroll('2026-11', {'sub':'employee'}, self.s)
        self.assertEqual(pending['payment']['amount_paid'],0)
        self.assertEqual(pending['payment']['amount_remaining'],20000)
        with patch('payroll_gateway.remote', return_value={'id':'pout_receipt','amount':2000000,'status':'processed'}):
            self.assertEqual(reconcile_pending(self.s),1)
            paid = my_payroll('2026-11', {'sub':'employee'}, self.s)
            self.assertEqual(paid['entry']['payment_status'],'paid')
            self.assertEqual(paid['entry']['payslip_status'],'generated')
            self.assertEqual(paid['payment']['amount_paid'],20000)
            self.assertEqual(paid['payment']['amount_remaining'],0)
            self.assertEqual(paid['last_paid_receipt']['bank_ref_no'],'pout_receipt')
            self.assertEqual(paid['last_paid_receipt']['net_salary'],20000)
            posted_at = paid['payment']['posted_at']
            pay('e', self.ctx, self.s, refresh=True)
            self.assertEqual(my_payroll('2026-11', {'sub':'employee'}, self.s)['payment']['posted_at'],posted_at)
        self.assertEqual(self.s.query(D.PayrollPayslip).count(),1)
        self.assertEqual(self.s.query(Notification).filter_by(user_id='employee').count(),1)

    def test_timeout_reuses_saved_request_and_key(self):
        with patch('payroll_gateway.remote', side_effect=HTTPException(502, 'timeout')) as remote:
            with self.assertRaises(HTTPException):
                pay('e', self.ctx, self.s)
            original = remote.call_args
        self.s.get(D.PayrollEntry, 'e').net_salary = 999
        self.s.commit()
        with patch('payroll_gateway.remote', return_value={'id': 'pout_123', 'amount': 2000000, 'status': 'queued'}) as remote:
            pay('e', self.ctx, self.s, refresh=True)
            self.assertEqual(remote.call_args, original)

    def test_authorization_configuration_and_validation(self):
        with self.assertRaises(HTTPException) as denied:
            pay('e', {'office_n': 24}, self.s)
        self.assertEqual(denied.exception.status_code, 403)
        with patch.dict(os.environ, {'RAZORPAYX_DATABASE_ID': 'another'}):
            self.assertFalse(configured())
            with self.assertRaises(HTTPException):
                pay('e', self.ctx, self.s)
        self.s.get(D.PayrollEmployee, 'p').bank_ifsc = ''
        with patch('payroll_gateway.remote') as remote:
            with self.assertRaises(HTTPException):
                pay('e', self.ctx, self.s)
            remote.assert_not_called()
        self.assertEqual(self.s.query(D.PayrollPaymentPosting).count(), 0)

    def test_dummy_beneficiary_cannot_be_used_with_live_keys(self):
        self.s.add(D.FacultyRegistration(id='test-reg', tenant_id=TENANT, staff_id='s', details_json='{"bank_details_test_only":true,"bank_holder":"Razorpay Test Beneficiary"}'))
        self.s.commit()
        with patch.dict(os.environ, {'RAZORPAYX_KEY_ID':'rzp_live_test_guard'}), patch('payroll_gateway.remote') as remote:
            with self.assertRaises(HTTPException) as denied:
                pay('e', self.ctx, self.s)
            self.assertIn('dummy test beneficiary',denied.exception.detail)
            remote.assert_not_called()

    def test_superadmin_can_pay_and_reconcile_but_platform_admin_cannot(self):
        admin = {'office_n': 28, 'role': 'Super Admin', 'sub': 'admin'}
        with patch('payroll_gateway.remote', return_value={'id': 'pout_admin', 'amount': 2000000, 'status': 'processed'}):
            self.assertEqual(pay('e', admin, self.s)['status'], 'paid')
            self.assertEqual(self.s.get(D.PayrollRun, 'r').status, 'paid')
            self.assertIsNotNone(self.s.get(D.PayrollRun, 'r').payment_date)
        token = database_id.set(None)
        try:
            with self.assertRaises(HTTPException) as denied:
                pay('e', admin, self.s, refresh=True)
            self.assertEqual(denied.exception.status_code, 403)
        finally:
            database_id.reset(token)

    def test_hr_handoff_totals_notifications_and_shared_payments(self):
        for model, row_id in [(D.StaffMember, 's'), (D.PayrollEmployee, 'p')]:
            self.s.get(model, row_id).tenant_id = TENANT
        self.s.add_all([D.PayrollSalaryStructure(id='salary', tenant_id=TENANT, employee_id='p',
            basic_pay=20000, income_tax=1000, effective_from=datetime(2026, 1, 1)),
            User(id='accounts', tenant_id=TENANT, username='accounts', office_n=23, role='Accountant'),
            User(id='admin', tenant_id=TENANT, username='admin', office_n=28, role='Super Admin')])
        self.s.commit()
        hr = {'office_n': 24, 'sub': 'hr'}
        admin = {'office_n': 28, 'role': 'Super Admin', 'sub': 'admin'}
        # Production sessions disable autoflush; exercise the same behavior.
        self.s.autoflush = False
        generated = create_payroll_run({'payroll_month': '2026-12'}, hr, self.s)
        self.assertEqual(generated['net_total'], 19000)
        self.assertEqual(generated['employee_count'], 1)
        self.assertEqual(self.s.query(Notification).count(), 2)
        again = create_payroll_run({'payroll_month': '2026-12'}, hr, self.s)
        self.assertEqual(again['run_id'], generated['run_id'])
        self.assertEqual(self.s.query(Notification).count(), 2)
        for role in (admin, self.ctx):
            run = next(row for row in payroll_runs(role, self.s)['runs'] if row['id'] == generated['run_id'])
            self.assertEqual(run['outstanding_total'], 19000)
        detail = payroll_run_details(generated['run_id'], admin, self.s)
        entry_id = detail['entries'][0]['id']
        with self.assertRaises(HTTPException):
            update_payroll_entry_status(entry_id, {'status': 'paid', 'reference': 'BANK'}, hr, self.s)
        update_payroll_entry_status(entry_id, {'status': 'paid', 'reference': 'BANK'}, admin, self.s)
        for role in (admin, self.ctx):
            totals = payroll_run_details(generated['run_id'], role, self.s)['summary']
            self.assertEqual(totals['paid_total'], 19000)
            self.assertEqual(totals['outstanding_total'], 0)
        self.assertEqual(self.s.get(D.PayrollRun, generated['run_id']).status, 'paid')

    def test_partial_payment_run_progress(self):
        self.s.add(D.PayrollEntry(id='e2', employee_id='p', run_id='r', net_salary=1000, payment_status='pending'))
        self.s.commit()
        update_payroll_entry_status('e', {'status': 'paid', 'reference': 'BANK1'}, self.ctx, self.s)
        self.assertEqual(self.s.get(D.PayrollRun, 'r').status, 'partially_paid')
        update_payroll_entry_status('e2', {'status': 'paid', 'reference': 'BANK2'}, self.ctx, self.s)
        self.assertEqual(self.s.get(D.PayrollRun, 'r').status, 'paid')

    def test_unpaid_leave_month_boundaries_half_days_and_paid_leave(self):
        self.s.get(D.PayrollEmployee, 'p').tenant_id = TENANT
        run = self.s.get(D.PayrollRun, 'r')
        run.tenant_id = TENANT
        for idx, kind, start, end, half, status, tenant in [
            ('cross', 'Unpaid', date(2026,10,30), date(2026,11,2), False, 'approved', TENANT),
            ('overlap', 'LOP', date(2026,11,2), date(2026,11,2), False, 'approved', TENANT),
            ('half', 'Loss of pay', date(2026,11,5), date(2026,11,5), True, 'approved', TENANT),
            ('paid', 'Casual', date(2026,11,6), date(2026,11,7), False, 'approved', TENANT),
            ('pending', 'Unpaid', date(2026,11,8), date(2026,11,8), False, 'pending', TENANT),
            ('rejected', 'Unpaid', date(2026,11,9), date(2026,11,9), False, 'rejected', TENANT),
            ('cancelled', 'Unpaid', date(2026,11,10), date(2026,11,10), False, 'cancelled', TENANT),
            ('other', 'Unpaid', date(2026,11,11), date(2026,11,11), False, 'approved', 'another'),
        ]:
            self.s.add(D.LeaveRequest(id=idx, tenant_id=tenant, staff_id='s', kind=kind,
                from_date=start, to_date=end, half_day=half, status=status))
        self.s.commit()
        snapshot = unpaid_leave(self.s, self.s.get(D.PayrollEmployee, 'p'), run, 30000)
        self.assertEqual(snapshot['unpaid_leave_days'], 2.5)
        self.assertEqual(snapshot['leave_deduction'], 2500)
        self.assertEqual(snapshot['paid_days'], 27.5)

    def test_leave_regeneration_net_gateway_amount_and_posting_freeze(self):
        for model, row_id in [(D.StaffMember, 's'), (D.PayrollEmployee, 'p')]:
            self.s.get(model, row_id).tenant_id = TENANT
        self.s.add(D.PayrollSalaryStructure(id='salary', tenant_id=TENANT, employee_id='p',
            basic_pay=31000, income_tax=1000, effective_from=datetime(2026,1,1)))
        self.s.add(D.LeaveRequest(id='unpaid', tenant_id=TENANT, staff_id='s', kind='Unpaid',
            from_date=date(2026,12,1), to_date=date(2026,12,1), half_day=True, status='approved'))
        self.s.commit()
        hr = {'office_n':24,'sub':'hr'}
        generated = create_payroll_run({'payroll_month':'2026-12'}, hr, self.s)
        entry = self.s.query(D.PayrollEntry).filter_by(run_id=generated['run_id']).one()
        self.assertEqual(entry.net_salary, 29500)
        self.assertEqual(leave_snapshot(entry)['unpaid_leave_days'], .5)
        self.s.get(D.LeaveRequest, 'unpaid').half_day = False
        self.s.commit()
        with patch('payroll_gateway.remote') as remote:
            with self.assertRaises(HTTPException) as conflict:
                pay(entry.id, self.ctx, self.s)
            self.assertEqual(conflict.exception.status_code, 409)
            remote.assert_not_called()
        create_payroll_run({'payroll_month':'2026-12'}, hr, self.s)
        self.assertEqual(entry.net_salary, 29000)
        with patch('payroll_gateway.remote', return_value={'id':'pout_net','amount':2900000,'status':'processed'}) as remote:
            pay(entry.id, self.ctx, self.s)
            self.assertEqual(remote.call_args.kwargs['payload']['amount'],2900000)
        self.s.get(D.LeaveRequest, 'unpaid').to_date = date(2026,12,3)
        self.s.commit()
        create_payroll_run({'payroll_month':'2026-12'}, hr, self.s)
        self.assertEqual(entry.net_salary,29000)
        self.assertEqual(leave_snapshot(entry)['unpaid_leave_days'],1)
