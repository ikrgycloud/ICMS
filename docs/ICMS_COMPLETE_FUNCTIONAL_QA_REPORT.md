# ICMS complete functional QA report

**Audit date:** 29 November 2026  
**Verdict:** Development-ready, but **not ready to be signed off as a complete end-to-end release**.

## Post-audit implementation update — 29 November 2026

The P1 demo-college provisioning defect has been corrected after this audit. The workflow demo provisioner now attaches faculty registration, payroll setup, offer-letter generation and credential-email queueing **only** to faculty offices (Professor, Associate Professor, Assistant Professor and Lecturer). Non-faculty offices now use normal employee provisioning and cannot trigger a faculty offer letter without a department.

Verification after the change:

- Dedicated regression test passed (`1 passed`).
- A fresh disposable academic college started with the complete synthetic role fixture and 32 synthetic baseline students; it reached `QA_READY` without the prior 503 failure or a QA-only workaround.
- Frontend production build passed.

This fixes the observed provisioning error. The historical finding below is retained as audit traceability, not as an open release blocker.

## Executive result

The core flows that were safely executable in an isolated test institute worked: department administration, HOD approval and scope assignment, programme drafting and independent review hand-off, library circulation, faculty course data, timetable PDF download, responsive faculty scheduling, role login/navigation, tenancy isolation, RBAC tests, and frontend build.

However, the exact requested journey cannot honestly be marked complete. It stops before a newly-created programme is independently approved and operational courses are created; the requested faculty account needs real personal, salary, banking, and credential information; and the 22-student roster was verified at service/database level rather than through a complete admissions UI journey. No real account, email, payment, timetable publication, or production data was created.

## Test environment and safety boundary

- Dedicated disposable institute: `ICMS-QA-2026-1129 Test Institute`.
- Separate local QA servers and a short-lived PostgreSQL container; no normal demo/production institute was intentionally altered.
- All browser mutations used synthetic QA records only.
- No credentials were emailed and no offer letter, payment, or actual account for `hackerpratap7@gmail.com` was submitted.
- Evidence directory: `docs/qa-evidence/ICMS-QA-2026-1129/`.

## What passed

| Area | Result | Evidence |
|---|---:|---|
| Backend automated tests | PASS | 142 tests + 88 subtests passed |
| Tenancy/unit suite | PASS | 68 tests passed |
| PostgreSQL multi-college isolation | PASS | 16 tests passed |
| RBAC matrix | PASS | Project RBAC test passed |
| Frontend production build | PASS | Build completed successfully |
| Login and role routing | PASS | 43 role logins passed |
| Navigation/render sweep | PASS with review items | 574 pass, 15 needs review, 1 fixture-dependent failure across 590 route checks |
| Department flow | PASS | required validation, create, refresh persistence, edit, duplicate-code rejection, HOD candidates |
| HOD approval | PASS | Dean submits, independent Principal approves, approved HOD receives department scope |
| Programme governance | PASS / review | HOD creates draft, submits, Dean opens the original proposal; approval intentionally not forced |
| Faculty onboarding validation | PASS | mandatory-field validation prevented an incomplete submission and made no request |
| Section validation | PASS | invalid academic-year input rejected with HTTP 422 |
| 22-student capacity/enrolment service flow | PASS | 22 students, 5 offerings and 110 enrolments; duplicate add was idempotent; over-capacity attempt rejected and rolled back |
| Library circulation | PASS | validation, create, search, persistence, issue, return, and copy balance restoration |
| Faculty dashboard | PASS | course/section KPI matched source, details modal worked |
| Faculty timetable | PASS | PDF download worked; 390px viewport had no document overflow |

## Requested end-user workflow status

| Requested step | Status | Outcome |
|---|---:|---|
| Create a new department | PASS | Synthetic CSE QA department created, reloaded, edited, and duplicate-protected. |
| Nominate/approve HOD | PASS | Dean submission and independent Principal approval verified. |
| Create programme | PASS | HOD created and submitted a programme draft. |
| Approve programme | NEEDS REVIEW | The system correctly requires feasibility, faculty, and infrastructure evidence. I did not bypass those prerequisites merely to force approval. |
| Create operational course/offering | BLOCKED | Depends on an approved programme and Super Admin-controlled course master; that governance chain was deliberately not bypassed. |
| Create a section and attach course | BLOCKED | Depends on the operational course/offering above. Validation itself was verified. |
| Create `hackerpratap` faculty account | BLOCKED BY REQUIRED DATA | UI requires contact, family, DOB, address, emergency, employment, salary, bank/IFSC, photograph, and temporary password. Creating it would also create access and queue credentials. No information was invented. |
| Assign new faculty to course/section | BLOCKED | Requires completed faculty account plus approved course/section. Existing faculty dashboard assignment data was verified. |
| Add 22 students | PASS (service level) | Capacity and enrolment transaction verified with 22 synthetic students; complete admissions-browser flow remains untested. |
| Build/publish timetable | PARTIAL | Faculty schedule viewing/PDF is verified. Drafting and publishing a new timetable was not authorized without the completed course/section/faculty chain. |

## Confirmed defects and concerns

### Resolved P1 — standard demo-college provisioning could fail

Creating a fresh demo-style college can return HTTP 503 because the demo provisioning path tries to make an offer PDF for a non-faculty employee without a department, then dereferences `department.name`. This was reproduced in the isolated fixture and is logged in `demo-provisioning-failure.log`.

**Impact:** a new demo/tenant setup may fail part-way through provisioning.  
**Recommended correction:** guard the offer-letter generation path for roles without departments, or supply an appropriate neutral department/letter template; add a provisioning regression test covering every seeded office type.

**Resolution:** implemented by limiting faculty registration artifacts in `provision_workflow_demo.py` to offices 11–14, with regression coverage in `tenant_tests/test_workflow_demo_provisioning.py`.

### P2 — navigation exposes pages that can immediately return 403

In the generic seeded data, Campus Head could see **Campus & Colleges** but lacked an explicit leadership grant, and System Admin screens requested endpoints denied to that role. This may be policy-correct, but the user experience is misleading.

**Recommended correction:** hide/disable unavailable entries or show a clear access-state screen instead of a generic failing page. Confirm entitlement design with product owners.

### P2 — generic Associate Professor fixture has incomplete linkage

The generic seed showed faculty portal 404/403 behaviour for one Associate Professor record, while the linked test fixture and the user’s existing faculty dashboard behaved correctly. Treat this as a fixture/data-linkage concern until reproduced against a normal newly-onboarded faculty member.

### Review item — calendar conflict alerts

Multiple roles displayed exam-scheduling conflict alerts in generic fixture data. This may correctly reflect intentionally conflicting seeded events, not a defect. Clean fixture data and retest the alert lifecycle.

## Button and functionality coverage

Static inspection found 688 decorated API route declarations, 245 ORM table declarations, 104 frontend files with controls, and 2,096 declared controls. During browser runs, 7,773 rendered control instances were recorded across the role pages.

That inventory is **not** evidence that every button was clicked. The detailed CSV labels unexecuted controls as `NOT TESTED`; potentially destructive, approval, financial, email, account, and external-integration actions were intentionally not triggered. The tested business controls are listed above and in the JSON evidence.

## Accessibility and usability observations

- The tested faculty schedule had no document-level horizontal overflow at a 390px viewport.
- The faculty dashboard had dense/visually cramped content in the supplied screenshot; this merits a design pass even though its data and download operation worked.
- Academic workflow governance is strong, but the dependency chain needs clearer in-product guidance: a coordinator needs to know that a course cannot be attached until programme approval, offerings, HOD requirements, and section context all align.

## Required follow-up before full release/UAT sign-off

1. Fix and regress-test the tenant/demo provisioning failure.
2. Provision a fully synthetic faculty profile approved by the business owner (including a safe test inbox), then run onboarding → credential email → offer letter → course/section assignment.
3. Complete the programme feasibility and independent approval chain, then test course master, offering, section, subject selection, 22-student admissions/enrolment UI, faculty assignment, and timetable draft/publish.
4. Execute a planned control-by-control UAT matrix for finance, payroll, HR, hostel, transport, examinations, admissions, grievances, procurement, and external connectors in a disposable environment.
5. Resolve or document the generic fixture 403s and calendar conflicts so role-based smoke tests have reliable expected data.

## Evidence index

- `qa-evidence/ICMS-QA-2026-1129/navigation-summary.json` — role and route sweep.
- `qa-evidence/ICMS-QA-2026-1129/button-control-audit.csv` — rendered-control inventory and test status.
- `qa-evidence/ICMS-QA-2026-1129/academic-browser.json` and `academic-final.json` — academic workflow results.
- `qa-evidence/ICMS-QA-2026-1129/crossmodule-browser.json` — library and faculty browser tests.
- `qa-evidence/ICMS-QA-2026-1129/demo-provisioning-failure.log` — reproducible provisioning failure.
- `demo-data/complete-qa-backend.log`, `complete-qa-postgres.log`, and `complete-qa-crossmodule.log` — raw test logs.

