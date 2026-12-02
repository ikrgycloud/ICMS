"""RazorpayX salary disbursements; persist the immutable request before sending."""
import base64
import hashlib
import json
import os
import re
from datetime import datetime
from decimal import Decimal
from urllib import request
from urllib.error import HTTPError
from uuid import uuid5, NAMESPACE_URL

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
import domain_models as D
from tenancy_context import database_id
from payroll_service import can_pay, update_run, check_leave_current, record_receipt, validate_bank_details


def configured():
    return bool(all(os.getenv(k) for k in ('RAZORPAYX_KEY_ID', 'RAZORPAYX_KEY_SECRET', 'RAZORPAYX_ACCOUNT_NUMBER'))
                and os.getenv('RAZORPAYX_DATABASE_ID') == (database_id.get() or 'platform'))


def remote(payload=None, payout_id=None, key=None):
    token = base64.b64encode(f"{os.environ['RAZORPAYX_KEY_ID']}:{os.environ['RAZORPAYX_KEY_SECRET']}".encode()).decode()
    headers = {'Authorization': f'Basic {token}', 'Content-Type': 'application/json'}
    if key:
        headers['X-Payout-Idempotency'] = key
    req = request.Request('https://api.razorpay.com/v1/payouts' + (f'/{payout_id}' if payout_id else ''),
                          data=json.dumps(payload).encode() if payload else None,
                          headers=headers, method='GET' if payout_id else 'POST')
    try:
        with request.urlopen(req, timeout=25) as response:
            return json.load(response)
    except HTTPError as exc:
        try:
            detail = json.loads(exc.read()).get('error', {})
            description = str(detail.get('description') or 'The payout request was rejected.')[:500]
        except (ValueError, AttributeError, TypeError):
            description = 'The payout request was rejected.'
        sensitive = [os.getenv('RAZORPAYX_KEY_ID'), os.getenv('RAZORPAYX_KEY_SECRET'), os.getenv('RAZORPAYX_ACCOUNT_NUMBER')]
        if payload:
            bank = payload.get('fund_account', {}).get('bank_account', {})
            sensitive.extend([bank.get('account_number'), bank.get('name')])
        for value in sensitive:
            if value:
                description = description.replace(str(value), '[redacted]')
        description = re.sub(r'\d{5,}', '[redacted]', description)
        raise HTTPException(422 if 400 <= exc.code < 500 else 502,
                            f'RazorpayX: {description} Use Check payment to reconcile this request.')
    except Exception:
        # Never expose provider responses containing beneficiary or credential details.
        raise HTTPException(502, 'Payout could not be confirmed. Use Check payment to reconcile before any other transfer.')


def pay(entry_id, ctx, s, refresh=False):
    if not can_pay(ctx):
        raise HTTPException(403, 'Only Accounts Office or institute Super Admin can transfer salaries')
    if not configured():
        raise HTTPException(503, 'RazorpayX salary payouts are not configured for this institute')
    entry = s.query(D.PayrollEntry).filter_by(id=entry_id).with_for_update().first()
    if not entry:
        raise HTTPException(404, 'Payroll entry not found')
    posting_id = 'salary_gateway_' + entry.id
    posting = s.get(D.PayrollPaymentPosting, posting_id)
    if not posting:
        if refresh:
            raise HTTPException(404, 'No gateway payout has been initiated')
        if entry.payment_status == 'paid' or s.query(D.PayrollPaymentPosting).filter_by(entry_id=entry.id).first():
            raise HTTPException(409, 'Salary already has a payment posting')
        check_leave_current(s, entry)
        emp = s.get(D.PayrollEmployee, entry.employee_id)
        staff = s.get(D.StaffMember, emp.staff_member_id) if emp else None
        if not emp or not staff or emp.status != 'active' or staff.status != 'active':
            raise HTTPException(422, 'Employee must be active')
        registration = s.query(D.FacultyRegistration).filter_by(staff_id=staff.id).first()
        details = json.loads(registration.details_json) if registration else {}
        if details.get('bank_details_test_only') and not os.getenv('RAZORPAYX_KEY_ID', '').startswith('rzp_test_'):
            raise HTTPException(422, 'This employee has a dummy test beneficiary. Replace it with verified bank details before using live payouts.')
        holder = details.get('bank_holder', staff.name)
        bank_account, bank_ifsc = validate_bank_details(emp.bank_account_no, emp.bank_ifsc)
        amount = Decimal(str(entry.net_salary))
        if not amount.is_finite() or amount <= 0 or amount != amount.quantize(Decimal('.01')):
            raise HTTPException(422, 'Net salary must be a positive amount with at most two decimal places')
        payload = {'account_number': os.environ['RAZORPAYX_ACCOUNT_NUMBER'], 'amount': int(amount * 100),
                   'currency': 'INR', 'mode': 'NEFT', 'purpose': 'salary', 'queue_if_low_balance': False,
                   'reference_id': hashlib.sha256(entry.id.encode()).hexdigest()[:40],
                   'fund_account': {'account_type': 'bank_account',
                       'bank_account': {'name': holder, 'account_number': bank_account, 'ifsc': bank_ifsc},
                       'contact': {'name': staff.name, 'type': 'employee', 'reference_id': emp.id[:40]}}}
        posting = D.PayrollPaymentPosting(id=posting_id, tenant_id=entry.tenant_id, entry_id=entry.id,
                    payment_method='razorpayx', posted_by=ctx['sub'], status='initiating',
                    remarks=json.dumps(payload))
        s.add(posting)
        entry.payment_status = 'processing'
        try:
            update_run(s, entry.run_id)
            s.commit()
        except IntegrityError:
            s.rollback()
            raise HTTPException(409, 'Another salary payment request is in progress. Check payment.')
    key = str(uuid5(NAMESPACE_URL, f'icms:salary:{database_id.get() or "platform"}:{entry.id}'))
    result = remote(payout_id=posting.bank_ref_no) if posting.bank_ref_no else remote(payload=json.loads(posting.remarks), key=key)
    if not str(result.get('id', '')).startswith('pout_') or result.get('amount') != json.loads(posting.remarks)['amount']:
        raise HTTPException(502, 'Unexpected payout response; reconcile with the provider')
    posting.bank_ref_no = result['id']
    posting.status = result.get('status', 'processing')
    posting.posted_at = (posting.posted_at or datetime.utcnow()) if posting.status == 'processed' else None
    entry.payment_status = 'paid' if posting.status == 'processed' else 'failed' if posting.status in {'failed', 'reversed', 'rejected', 'cancelled'} else 'processing'
    entry.updated_at = datetime.utcnow()
    record_receipt(s, entry, posting)
    update_run(s, entry.run_id)
    s.commit()
    return {'entry_id': entry.id, 'status': entry.payment_status, 'gateway_status': posting.status, 'reference': posting.bank_ref_no}


def reconcile_pending(s):
    """Worker fallback for asynchronous payouts, restricted to this funding account."""
    if not configured():
        return 0
    rows = s.query(D.PayrollPaymentPosting).join(D.PayrollEntry, D.PayrollEntry.id == D.PayrollPaymentPosting.entry_id).filter(
        D.PayrollPaymentPosting.payment_method == 'razorpayx', D.PayrollEntry.payment_status == 'processing'
    ).order_by(D.PayrollEntry.updated_at).limit(20).all()
    count = 0
    for row in rows:
        try:
            pay(row.entry_id, {'office_n': 23, 'sub': row.posted_by}, s, refresh=True)
            count += 1
        except HTTPException:
            s.rollback()
    return count
