"""Shared payroll permissions, totals and payment progress."""
from datetime import datetime, date, timedelta
from decimal import Decimal, ROUND_HALF_UP
import calendar
import json
import re

import domain_models as D
from tenancy_context import database_id


def validate_bank_details(account, ifsc, *, purpose='salary'):
    from fastapi import HTTPException
    account, ifsc = str(account or '').strip(), str(ifsc or '').strip().upper()
    errors = []
    if not re.fullmatch(r'[A-Za-z0-9]{5,35}', account):
        errors.append('Bank account number must contain 5–35 letters or digits only')
    if not re.fullmatch(r'[A-Z]{4}0[A-Z0-9]{6}', ifsc):
        errors.append('IFSC must contain 11 characters: four letters, zero, then six letters or digits')
    if errors:
        instruction = ('Correct the bank details before creating the faculty account.' if purpose == 'onboarding'
                       else 'Correct the employee bank details before paying salary.')
        raise HTTPException(422, '. '.join(errors) + '. ' + instruction)
    return account, ifsc


def leave_snapshot(entry):
    try:
        value = json.loads(entry.notes or '{}')
        return value.get('payroll_leave', {}) if isinstance(value, dict) else {}
    except (ValueError, TypeError):
        return {}


def unpaid_leave(s, employee, run, gross):
    year, month = map(int, run.payroll_month.split('-'))
    days_in_month = calendar.monthrange(year, month)[1]
    start, end = date(year, month, 1), date(year, month, days_in_month)
    from staff_attendance import attendance_month
    attendance = attendance_month(s, run.tenant_id, employee.staff_member_id, run.payroll_month)
    unpaid = Decimal(str(attendance['unpaid_leave_days']))
    absent = Decimal(str(attendance['absence_days']))
    count = min(Decimal(days_in_month), unpaid + absent)
    rate = Decimal(str(gross)) / Decimal(days_in_month)
    deduction = (rate * count).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
    unpaid_amount = (rate * unpaid).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
    return {'unpaid_leave_days': float(unpaid), 'absence_days': float(absent), 'loss_of_pay_days': float(count),
            'calendar_days': days_in_month, 'paid_days': float(Decimal(days_in_month) - count),
            'leave_deduction': float(deduction), 'unpaid_leave_deduction': float(unpaid_amount),
            'absence_deduction': float(deduction - unpaid_amount),
            'scheduled_work_days': attendance['scheduled_work_days'], 'present_work_days': attendance['present_work_days'],
            'approved_paid_leave_days': attendance['approved_paid_leave_days'], 'pending_work_days': attendance['pending_work_days'],
            'attendance_fingerprint': attendance['fingerprint'],
            'basis': 'Gross monthly salary / calendar days in month * (approved unpaid leave + past scheduled days without attendance or approved paid leave). No duplicate deduction for overlapping days.'}


def check_leave_current(s, entry):
    from fastapi import HTTPException
    employee = s.get(D.PayrollEmployee, entry.employee_id)
    run = s.get(D.PayrollRun, entry.run_id)
    if employee and run:
        current = unpaid_leave(s, employee, run, entry.gross_salary)
        if current['unpaid_leave_days'] != leave_snapshot(entry).get('unpaid_leave_days', 0) or current['absence_days'] != leave_snapshot(entry).get('absence_days', 0) or (leave_snapshot(entry).get('attendance_fingerprint') and current['attendance_fingerprint'] != leave_snapshot(entry)['attendance_fingerprint']):
            raise HTTPException(409, 'Teacher attendance or approved leave has changed. Ask HR to regenerate this month payroll before payment.')


def can_pay(ctx):
    return ctx.get('office_n') == 23 or bool(database_id.get() and ctx.get('office_n') == 28 and ctx.get('role') == 'Super Admin')


def record_receipt(s, entry, posting):
    """Create the employee's printable payslip and one in-app payment notice."""
    if entry.payment_status != 'paid':
        return
    from models import Notification
    receipt_id = 'salary_receipt_' + entry.id
    if not s.query(D.PayrollPayslip).filter_by(entry_id=entry.id).first():
        s.add(D.PayrollPayslip(id=receipt_id, tenant_id=entry.tenant_id, entry_id=entry.id,
                              generated_at=posting.posted_at or datetime.utcnow()))
    entry.payslip_status = 'generated'
    employee = s.get(D.PayrollEmployee, entry.employee_id)
    staff = s.get(D.StaffMember, employee.staff_member_id) if employee else None
    run = s.get(D.PayrollRun, entry.run_id)
    notice_id = 'salary_paid_' + entry.id
    if staff and staff.user_id and not s.get(Notification, notice_id):
        s.add(Notification(id=notice_id, tenant_id=entry.tenant_id, user_id=staff.user_id,
            severity='info', title=f'Salary paid: {run.payroll_month if run else ""}',
            body=f'INR {entry.net_salary:,.2f} salary paid through {posting.payment_method}. Reference: {posting.bank_ref_no}. Open My Payroll for your payslip and payment receipt.'))


def summary(entries):
    def total(rows, field):
        return float(sum((Decimal(str(getattr(row, field) or 0)) for row in rows), Decimal(0)))
    paid = [row for row in entries if row.payment_status == 'paid']
    return {'employee_count': len(entries), 'gross_total': total(entries, 'gross_salary'),
            'deductions_total': total(entries, 'total_deductions'), 'net_total': total(entries, 'net_salary'),
            'paid_total': total(paid, 'net_salary'),
            'outstanding_total': total([row for row in entries if row.payment_status != 'paid'], 'net_salary'),
            'paid_count': len(paid)}


def update_run(s, run_id):
    s.flush()
    run = s.query(D.PayrollRun).filter_by(id=run_id).with_for_update().first()
    entries = s.query(D.PayrollEntry).filter_by(run_id=run_id).all()
    if not run or not entries:
        return
    if all(row.payment_status == 'paid' for row in entries):
        run.status = 'paid'
        run.payment_date = run.payment_date or datetime.utcnow()
    else:
        run.status = 'partially_paid' if any(row.payment_status == 'paid' for row in entries) else 'processing' if any(row.payment_status == 'processing' for row in entries) else 'generated'
        run.payment_date = None
