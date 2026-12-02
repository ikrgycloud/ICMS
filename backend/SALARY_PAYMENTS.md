Accountant salary payments
=========================

In Accountant > Payroll, open an HR-generated run and choose Pay salary for an employee.
HR selects a month and generates payroll. The same monthly run, employee count,
total payable, paid amount and remaining balance are visible to Accounts and to
Super Admin inside that institute. Accounts and institute Super Admin receive an
in-app notification when a run is generated or new employees are added to it.
Super Admin can generate and pay from HR > Payroll, or pay from Finance > Payroll
payments. Both roles share the same postings and duplicate-payment protection.
Platform Super Admin must open the institute workspace before paying salaries.
Run status progresses from generated to processing/partially_paid to paid, with
the payment date set only when every employee has been paid.
Confirm the net salary and masked beneficiary account. Check payment reconciles the
provider status. Only a processed payout becomes paid; queued or pending payouts
remain processing. Failed/reversed payouts require reconciliation with the provider
before making any replacement transfer. Automatic replacement payouts are disabled.
Record bank transfer is available for salaries paid outside the application.

Configure RAZORPAYX_KEY_ID, RAZORPAYX_KEY_SECRET, RAZORPAYX_ACCOUNT_NUMBER and
RAZORPAYX_DATABASE_ID on the backend. The database ID must equal the selected
institute database ID, or `platform` for the main database. This prevents another
institute from using this funding account. This deployment configuration supports
one institute funding account; other institutes retain manual payment recording.
Existing Razorpay merchants may use their existing API keys for RazorpayX once
payouts are activated; this app still expects the explicit RAZORPAYX variables.
Fee checkout configuration by itself does not enable payouts. Recreate the backend
and worker containers after environment changes.

Enable RazorpayX composite payouts with Razorpay support, activate/fund the account,
and allowlist the backend's outgoing IP. See https://razorpay.com/docs/api/x/payout-composite/
and https://razorpay.com/docs/x/payouts/best-practices/ . No live transfer is needed
to run the mocked tests.

The server sends the registered bank account and IFSC using NEFT. The saved request
and stable idempotency key allow recovery after a timeout without creating another
payout. A deterministic payment posting and database row lock protect concurrent
requests. Gateway postings cannot be overwritten with manual payment statuses.
Beneficiary request snapshots contain bank details and must be protected like the
existing payroll bank records. No payout credentials are returned to the browser.

The worker checks processing payouts once per minute and creates the employee's
printable payslip and in-app payment notice after a confirmed processed response.
Run the worker with the same payout environment as the backend. The employee
portal refreshes every 30 seconds and on window focus; Refresh payment updates it
immediately. Check payment is also available to accounts. Webhook reconciliation
is not configured. Check completed payments again if a reversal is reported.

Approved unpaid / loss-of-pay leave reduces salary. Paid leave, pending requests,
rejected requests and cancelled requests do not. The calculation uses gross salary
divided by calendar days in the payroll month, multiplied by unpaid leave days,
rounded to two decimals. Half-days count as 0.5, cross-month requests contribute
only dates inside the month, and overlapping records do not double-count a date.
The deduction is capped at salary remaining after configured deductions.
Exact leave quantities and deduction amounts are saved in each entry's notes
snapshot and displayed to HR, Accounts, Super Admin and the employee.

Regenerating the month refreshes entries with no payment posting. Paid or initiated
payouts retain their original amounts. If approved unpaid leave changes before
payment, the server blocks payment until HR regenerates the month. RazorpayX
receives the resulting net salary in paise. Select Unpaid when requesting leave;
the request must complete the existing approval workflow before it affects payroll.
