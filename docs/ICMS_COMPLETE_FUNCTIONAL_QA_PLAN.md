# ICMS functional QA plan

Run identifier: ICMS-QA-2026-1129. Requested scope: attached complete functional QA instructions.

## Boundaries

Audit application behavior without product fixes. Preserve the existing local colleges and their records. Use disposable SQLite databases for mutations, with provider credentials cleared, no worker, no real messages or payments, and no timetable publication. Existing test identities are fixture identities only. The named requested faculty profile must not result in real access or emails; missing mandatory personal details are a blocker, not permission to invent them.

The architecture is a FastAPI modular monolith behind Nginx, React/Vite frontend, management registry and separate college databases, plus a worker. Do not describe the modules as independently deployed microservices.

## Execution

1. Inventory frontend pages, visible control declarations, backend routes, table mappings, roles, migrations and test suites. Static discovery is not a functional PASS.
2. Launch a disposable seeded API and Vite frontend on dedicated ports; confirm isolation and disabled providers before mutations.
3. Use real browser navigation and forms for the academic journey. Capture screenshots, control labels, network outcomes and persisted records. Record blockers without bypasses or API substitutions presented as UI success.
4. Run existing isolated backend and tenancy/security tests. Attribute mocked UI tests separately; never count them as full-stack verification.
5. Inspect role navigation and representative cross-module screens in browser. Record each untouched operation as NOT TESTED; inventory counts are not executed feature counts.
6. Check desktop/mobile, browser errors, failed requests and observed response timings. No load attack, no real financial or external actions.
7. Publish the report with exact run counts, failures, blockers, record identifiers, evidence links, limitations, and prioritized roadmap. Production readiness cannot be inferred from test success alone.

## Academic acceptance cases

Department create/view/edit/duplicate rejection; programme fields/department relationship; eligible HOD assignment and scope; valid year/term/semester; section A capacity 30 semester 3; five requested programme subjects; effective curriculum/offering/HOD dependencies; subject linkage and duplicate protection; faculty onboarding eligibility and missing-field behavior; 22 synthetic students and roster enrollment; faculty approval handoff; nonoverlapping draft timetable; consistent faculty/student/section counts. Stop publication and live-access operations.

## Evidence

Detailed inventory, browser artifacts and sanitized outcomes go under `docs/qa-evidence/ICMS-QA-2026-1129/`. Reports contain no passwords or tokens. Test output containing credentials must be sanitized before inclusion. Historical validation is not counted as a new audit result.
