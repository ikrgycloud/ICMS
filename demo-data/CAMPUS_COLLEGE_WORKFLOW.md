# Campus with separate college databases

This implementation adds a campus registry and a consolidated, read-only count dashboard above existing institutes (colleges). It does not combine college databases.

## Setup and role workflow

1. Platform Super Admin signs in to the management workspace and opens **Institutes**. Create each college there if it does not already exist. Each college retains its own database and employee/student identities.
2. Open **Campus & Colleges**, enter a campus code, name and location, and select **Create campus**.
3. Select the campus. Under **Link college**, choose an active college and link it. Repeat for the other colleges. Repeating the same link is safe. A college already attached to another campus cannot be silently transferred.
4. In a linked college, onboard the employee with the **Campus Head** office through the existing employee workflow. Record that employee's ID.
5. In the management workspace, open **Campus & Colleges → Assign Campus Head oversight**. Select the employee's linked college and enter their employee ID. Only an active employee with the Campus Head office is eligible.
6. The Campus Head signs in using their own college employee account and opens **Campus & Colleges**. They see only campuses explicitly assigned to them, with totals and a breakdown by college for active students, employees and departments, plus programmes and courses.
7. Platform Super Admin can revoke oversight from this screen. The existing Campus Head token loses access on the next request.

College Principals, HR staff, Academic Coordinators, HODs, faculty and students continue using their own college workspaces. Campus oversight does not grant access to individual records in other colleges or the ability to edit their records.

## Academic execution inside each college

1. HR onboards the faculty member and completes employment, salary and bank details.
2. The Academic Coordinator selects the programme's effective curriculum and creates a course offering for the academic year and term.
3. The HOD supplies department requirements and proposes the faculty allocation through the existing approval workflow.
4. The assigned academic approver reviews the proposal. Approved allocations establish the faculty's teaching assignments.
5. The timetable role schedules the approved offering/allocation using the existing timetable workflow; faculty then use their teaching workspace.

This release does not add cross-college faculty sharing, combined payroll, consolidated financial reporting or cross-college timetable conflict management. Those require separate workflows and permissions.

## Storage and reporting behavior

The existing management registry gains three additive tables: `campus_groups`, `campus_colleges` and `campus_leadership`. Registry initialization creates them using the existing `ensure_registry` mechanism. College schemas and records are unchanged by linking.

Dashboard queries use a separate session/context for each linked college and return counts only. An unavailable college is marked unavailable, its values are not represented as zero, and the dashboard warns that totals are partial. There is no cross-database transaction or record copying.

Campus creation, college linking, and leadership grant/revocation are audited in the same management-database transaction as their changes.

## Validation (29 November 2026)

- `python -m unittest tenant_tests.test_institutes -v`: 16 tests passed against disposable databases. Campus coverage includes duplicate code handling, link idempotency, transfer rejection, explicit grants, unassigned head denial, partial college availability, and access revocation with an existing token.
- `python -m pytest tests/test_phase1_security_api.py -q`: 13 tests and 15 subtests passed, including missing offering references, missing curriculum programme, and Coordinator direct-publish denial.
- `npm run build`: passed; the final navigation change also passed the Docker frontend build.
- `node tests/campus-colleges-e2e.cjs`: passed against disposable API port 8934 and Vite port 5197 using installed Chrome. Actual browser forms covered campus creation, linking two colleges, assigning oversight, Campus Head navigation/reporting, revocation, and the resulting empty campus list.

Existing live colleges were not linked or modified by these tests. The broader academic audit and later implementation phases are not declared complete by this campus release.
