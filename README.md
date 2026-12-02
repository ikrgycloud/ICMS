# ICMS — Integrated College / University Management System

A full-stack, enterprise-grade university management platform built from the ICMS
developer blueprint: **40 offices across 8 authority levels, 268 internal roles**,
on a single **authority engine** that computes every decision from role, permission,
organizational scope, approval limit, delegation, workflow state and time-validity —
never hardcoded. Every decision is written to an **append-only, hash-chained audit ledger**.

Unlike a static portal, **every office gets its own workspace and can do its real job.**
The sidebar, the modules, and the actions available inside each module are computed per
login from the office, the selected internal role, and the authority matrices — modeled on
how large institutions (IITs, Ivy-League universities) actually separate duties.

---

## What makes this role-differentiated (the core idea)

Sign in as different demo accounts and the app is genuinely different each time:

| Sign in as | Sidebar & abilities |
|------------|--------------------|
| **Lecturer** | Academics, Attendance (mark today's roster), Examinations (enter marks — but *cannot* publish results) |
| **Examination Controller** | Examinations with authority to **publish results** (segregation of duties) |
| **Admissions Officer** | Admissions pipeline — verify, offer, reject applicants |
| **Finance Manager** | Fee invoices, record payments, approve waivers (auto-escalates above the scope limit), budgets |
| **Librarian** | Catalogue + circulation — issue and return books |
| **HOD** | Department academics, students, attendance, examinations, staff leave approvals |
| **Hostel Warden** | Room occupancy and allocation approvals |
| **Principal / Governing Body** | Institution-wide governance dashboard, analytics, approvals |
| **Student** | Personal portal — courses, attendance, results, fees, library, hostel, transport, placements, grievance |

---

## Persona-scoped portals (v3 — every login sees *its own* data)

Earlier versions differentiated the sidebar, but every module still rendered the
same institution-wide data to everyone. v3 fixes this at the data layer: key
logins are bound to real domain records and get a **personalized home dashboard
scoped to themselves**, not an admin roster.

| Persona | Home experience | Data scope |
|---------|-----------------|------------|
| **Student** (`student`) | Profile band with live CGPA / attendance, tabs for My Courses, Attendance-by-course, Results, and Fees | Only *their own* enrollments, attendance, marks, invoices, library loans |
| **Faculty** (`professor`, `lecturer`, …) | "My sections" list → click a section → live class roster with per-student attendance | Only the sections *they* teach; a 403 is returned for any other section |
| **Parent** (`parent`) | Guardian summary for one linked ward — academic standing + fee status | Exactly one student; cannot see any other record |

The binding is enforced server-side in `portal_api.py` (`/api/portal/...`) via a
`persona()` resolver that maps the signed-in user to a `Student` / `StaffMember`
row and filters every query by it. The frontend renders the matching home from
`src/personas/` based on a `persona` field returned by `/api/me`.

## Integrations (`/api/integrations`)

A first-class **Integrations** module (visible to IT Manager, System Admin and
the Chairman) modeling the external systems a real university runs: SSO/OIDC
identity, LMS (Canvas/Moodle via LTI), payment gateway, email/SMS, library
federation (Z39.50), biometric attendance, HR/payroll, finance ERP, BI, video
conferencing, anti-plagiarism and accreditation feeds. Each connector shows
health, owner office and protocol; the owning office (or IT/SysAdmin) can toggle
or sync it — every action is written to the audit ledger. Other offices get
read-only visibility, enforced by `_can_manage()`.


Each office also has an in-app **role picker** (top-right): one account, many internal roles.
Switching role re-issues an authority-bound token and re-renders the workspace for that role.

Every action button reflects a **live authority decision** — permitted actions run and show the
engine's verdict (`ALLOW` / `ESCALATE` / `DENY`); actions your role can't take are disabled with
the reason. Try entering marks as a student: the engine returns *not authorized*. Try a Rs 6,00,000
fee waiver as Finance Manager: it **escalates to the Vice-Chancellor** per the approval matrix.

---

## Architecture

### Institute setup (separate database for every institute)

1. Sign in as **Super Admin**. The **Institutes & Employees** screen opens automatically.
2. Select **Create institute** and enter its name, location, address, email and phone. Wait until its status is **Ready**.
3. Select the institute and add a **Principal**, **Campus Head**, or **HR Manager**. Enter the person's name, contact details and an assigned password of at least eight characters.
4. The system generates a unique employee ID, such as `INST8A12BC34DE-EMP00001`. Share that ID and the assigned password with the employee.
5. The employee uses the regular sign-in screen. Their ID automatically selects their institute, and their existing role workspace opens. All subsequent database reads and writes use that institute's database.

The original `DATABASE_URL` is the management database. It stores the institute directory and login routing records; new employee passwords and profiles are stored in the relevant institute database. Each institute starts with roles, permissions, one campus and one academic unit, with no demo employees, students or financial records. The internal `t_main` value is retained inside each physically separate database for compatibility with existing modules; the signed token's `database_id` selects the actual institute database.

Existing accounts and records stay in the original database. This feature does **not** automatically move old operational records into newly created institutes or combine all institutes into the legacy dashboards. Only the dedicated **Super Admin** account can manage institute setup and employee provisioning; Chairman and Vice-Chairman no longer have this access.

**Super Admin bootstrap:** in local development, sign in with `superadmin` / `demo123`. In production, set `SUPERADMIN_INITIAL_PASSWORD` (and optionally `SUPERADMIN_EMAIL`) in the private server environment before the first startup. The password is used only to create the missing Super Admin account and is never stored as plain text. Remove that environment variable after the first successful sign-in.

**PostgreSQL setup:** the provisioning connection must be able to create databases on the same server. By default it uses `DATABASE_URL`. Optionally set `INSTITUTE_DATABASE_ADMIN_URL` to a provisioning account with `CREATEDB` and permission to create databases owned by the application role. Database names are generated by the server, never entered by users. PostgreSQL data must remain on persistent storage. If provisioning fails, the institute remains visible with **Retry setup**; fix the database permission/configuration and retry. Interrupted setup can be retried after ten minutes.

**SQLite development:** every institute gets a separate file under `backend/institute-databases/`, configurable through `INSTITUTE_DATABASE_DIR`. The API and worker must share this directory. Compose mounts persistent institute databases and upload storage. New employee passwords use salted PBKDF2 hashes; existing account hashes remain compatible.

Institute schemas are upgraded when the API restarts. The worker processes each institute's job queue, administration SLAs and outbox in its own database. Applicant links can include `?portal=applicant&institute=INSTITUTE_CODE`. Accounts created later by existing institute-specific workflows can sign in using their local username plus the optional institute code.

### SMTP email notifications

Copy the SMTP values from `backend/.env.example` into your private `backend/.env`, then restart the backend and worker. Required values are `SMTP_HOST`, `SMTP_PORT`, `SMTP_FROM`, and—when your provider requires authentication—`SMTP_USERNAME` and `SMTP_PASSWORD`. Use `SMTP_TLS=true` with port 587 for STARTTLS, or `SMTP_SSL=true` with port 465 for implicit TLS. Set `APP_PUBLIC_URL` to the address users open in their browser so email links point back to ICMS.

ICMS queues email only after the related database transaction is successful. It emails the institute setup summary, newly-created employee details (including employee ID, never the password), and existing in-app workflow notifications when the recipient has an email address. The worker retries delivery failures automatically; the Institutes & Employees page displays delivery state and permits retrying a failed setup or employee email. SMTP credentials are server configuration and must not be entered in the application UI or committed to Git.

Verification commands (temporary databases only):

```powershell
cd backend
pip install -r requirements-dev.txt
python -m unittest discover -s tenant_tests -v
# Optional: set ICMS_INSTITUTE_TEST_POSTGRES_URL to a disposable, empty
# PostgreSQL management database to exercise actual CREATE DATABASE operations.
```

For the browser test, start `python tenant_tests/test_institutes.py --serve`, then start Vite with `VITE_API_PROXY=http://127.0.0.1:8934` on port `5194` and run `node tests/institute-management-e2e.cjs` from `frontend`. This uses disposable accounts/databases and exercises Super Admin institute creation plus all three employee roles through the UI.

```
icms/
├── backend/                FastAPI + SQLAlchemy
│   ├── authority.py          authority engine — authorize() gate, token, hash-chain
│   ├── matrices.py           RBAC, approval chains, scope, limits
│   ├── capabilities.py       office → modules map + per-action office reservations
│   ├── models.py             authority-core entities
│   ├── domain_models.py      academic/admin entities (students, courses, marks, fees, …)
│   ├── database.py           engine + seed (40 offices, 268 roles, 40 demo users)
│   ├── domain_seed.py        realistic data (8 depts, 30 courses, 367 students, …)
│   ├── core.py               shared helpers (db, auth, audit, notify)
│   ├── domain_api.py         functional module APIs — every mutation authority-gated
│   ├── main.py               auth + workflow + directory APIs
│   └── catalog.json          40 offices → 268 roles (source of record)
├── frontend/               React + Vite + TypeScript
│   ├── src/App.tsx           workspace-driven shell: dynamic sidebar + role picker
│   ├── src/modules/          19 functional module views (Students, Attendance, Exams, …)
│   └── src/views/            authority views (Workflows, Delegation, Audit, Matrices, …)
├── database/               schema.sql reference
└── docker-compose.yml
```

**How role differentiation works technically.** `capabilities.py` maps each office to a set of
functional modules and reserves sensitive actions to the offices that own them (e.g. only the
Exam Controller publishes results; only faculty enter marks; only Admissions/Front-office admit
students). `GET /api/workspace` returns the modules + per-action booleans for the signed-in
session. The React shell builds the sidebar from that response. Every mutating endpoint calls
`authorize()` again server-side, so the UI flags and the API enforcement can never diverge.

---

## Run it — Docker (recommended)

```bash
docker compose up --build
```

- **Frontend** → http://localhost:8080
- **Backend API** → http://localhost:8010 (interactive docs at `/docs`; override with `ICMS_BACKEND_PORT`)
- **PostgreSQL** → localhost:5432 (`icms` / `icms_secret`)

The backend waits for Postgres, creates all tables, and seeds the 40 offices, 268 roles,
40 demo accounts **and** the full academic dataset automatically on first boot.

---

## Run it — local dev (no Docker)

**Backend** (Python 3.12+, falls back to SQLite when `DATABASE_URL` is unset):

```bash
cd backend
pip install -r requirements.txt
uvicorn main:app --reload --port 8000
```

**Frontend** (Node 20+):

```bash
cd frontend
npm install
npm run dev          # http://localhost:5173, proxies /api → :8000
```

---

## Signing in

Every demo account uses password **`demo123`**. The login screen lets you filter demo accounts
by authority level (L1–L8) and fills the credentials in for you. One head account per office;
a few good starting points:

Every seeded student also receives an individual portal account. Use the student's roll number
as the username (case-insensitive) and `demo123` as the initial password. The shared `student`
login remains available for the showcase student profile.

| Username | Office | What you can do |
|----------|--------|-----------------|
| `principal` | Principal (L3) | Governance, academics, finance, approvals |
| `hod` | HOD Office (L5) | Dept academics, attendance, exams, leave approvals |
| `lecturer` | Lecturer (L5) | Mark attendance, enter marks |
| `exam_controller` | Exam Controller (L6) | Enter marks **and** publish results |
| `admissions` | Admission Office (L6) | Verify / offer / reject applicants |
| `finance_manager` | Finance Manager (L7) | Payments, waivers (with escalation), budgets |
| `librarian` | Library (L6) | Issue / return books |
| `hostel_warden` | Hostel Warden (L7) | Allocate hostel rooms |
| `student` | Student Portal (L8) | Personal academic & campus services |
| `governing_body` | Governing Body (L8) | Institution-wide dashboards |

…and 30 more, one for each office.

---

## Seeing the authority engine work

- **Segregation of duties** — as `lecturer`, open Examinations: you can enter marks but the
  *Publish result* button is disabled. As `exam_controller`, it's enabled. The same invariant
  is enforced server-side.
- **Approval-limit escalation** — as `finance_manager`, waive Rs 6,00,000 of a fee: the engine
  routes it as **ESCALATE → Vice-Chancellor**. Waive Rs 50,000: approved in place.
- **Scope & least privilege** — only IT / System Admin see the System Administration module.
- **Audit integrity** — open **Audit** and press *Verify chain integrity*; every decision is
  hash-chained to the previous one.
- **Role picker** — switch internal roles (top-right) to see the working lens change.

---

## Tech stack

FastAPI · SQLAlchemy 2 · PostgreSQL 16 (SQLite fallback) · React 18 · Vite 5 · TypeScript ·
Nginx (production frontend) · Docker Compose.


could you find this type of duplicates or anything gaps could you  report me in the roles like academic coordinator , dean academics, vp , hod, principal , proffessor okay ,.. end to end workflow going or not , don't check directly on api's ,.. check in the live application along navigation data fetching properly or not check them okay ,.. 
