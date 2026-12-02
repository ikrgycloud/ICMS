# Excel creation import coverage

Implemented on 2 December 2026.

The shared **Excel templates & upload** panel is displayed above every authenticated workspace. It currently supports **124 creation operations** in **22 groups**.

## How to use

1. Open the destination workspace and select **Open Excel import**.
2. Choose the workspace and creation form. Use **All creation workspaces** for a form from another area.
3. Select **Download Excel template**. Fill the **Data** worksheet starting on row 2. Excel headings now use form labels; the technical request keys remain documented on **Fields**.
4. The **Fields** worksheet lists required/conditional fields, types, defaults, allowed values and constraints. The **Request schema** worksheet documents nested JSON structures.
5. Select the completed `.xlsx` file, then **Upload & preview**. Correct any row errors.
6. Select **Create valid rows**. Each row goes through the original creation endpoint, including its authority, institute scope, business rules, audit and approval workflow.

## Consistent creation fields

All 124 templates use the same field contract for the in-app Excel parameter table, workbook headings, required/optional metadata and preview conversion. A schema coverage check verifies that typed request fields are represented. The frontend source extractor supplies actual JSX field labels for 48 API paths; remaining headings use readable field names and explicit overrides for onboarding, payroll, buildings and rooms. This is schema/field coverage, not a claim that all 124 workflows have been manually exercised in a live institute.

Each workbook includes **Form fields**, mapping form inputs to Excel columns and repeating worksheets. Read-only result columns (generated IDs, calculated counts/totals, balances, payment dates and workflow results) remain generated through the existing workflows. They are documented, not accepted as arbitrary editable payroll/payment values.

Download the complete refreshed template pack from `docs/templates/ICMS-all-creation-templates.zip`; `START-HERE.xlsx` indexes every creation form. Existing workbooks using technical-key headers remain readable when their field set is unchanged.

To refresh labels after form changes, run `node frontend/scripts/sync-excel-form-fields.cjs` and run the Excel import tests. Refresh the downloadable pack with `.venv-audit/Scripts/python.exe backend/maintenance/export_excel_templates.py`.

## Employee onboarding template

On HR/onboarding screens, **Employee onboarding** is selected by default. Its template contains 96 columns covering account/role, personal details, address/emergency contacts, employment, category-specific details, work location, salary labels/amounts, bank information, qualifications, previous employment, and document filenames. The **Employee choices** sheet lists category-to-role numbers. Select photographs/documents separately using the attachment picker and matching `files.*` filenames. Employee IDs are generated, so no ID column is needed. The three-column `name`, `code`, `path.institute_id` workbook is a department template and cannot onboard employees.

Workspaces with multiple creation forms and no specific default now require an explicit form choice, rather than silently selecting the first alphabetically.

## Payroll template

Salary-payroll screens select **HR & payroll ? Payroll run** by default. The template contains `payroll_month` (required, YYYY-MM) and `run_name` (optional). Employee counts, payable totals, paid/remaining balances and status come from salary records and payment history; payment date is recorded during payment. `invoice_id`, `adjustment_type`, `amount` and `reason` belong to **Finance ? Adjustment**, a separate creation form.

## Import behavior

- Workbook limit: 200 nonempty data rows and 10 MB. Headers and template identity must remain unchanged.
- Use text cells for identifiers, room numbers, bank accounts and phone numbers to preserve leading zeros. ISO dates are supported; Excel date-formatted serial cells are converted to ISO strings.
- Repeating object rows (fee lines, qualifications, previous employment and similar sections) have separate **Rows** worksheets with one column per child field. Set `data_row` to the corresponding parent row number on Data. JSON in the corresponding Data cell remains supported as an alternative; filling both is rejected. Lists of simple IDs also support one value per linked worksheet row. Arbitrary free-form objects still use JSON, with examples/schema in the workbook.
- For employee onboarding, use the `files.*` filename columns and select matching PDF/JPG/PNG attachments with the workbook. Photograph is required. At most 20 attachments, 5 MB each and 30 MB combined; preview payloads are bounded at 40 MB.
- Buildings & Rooms is available to Campus Head and to Super Admin after opening an institute. Super Admin selects a campus in the workspace; Excel building rows can specify `campus_id`. Campus Head remains restricted to the assigned campus.
- Templates contain all JSON request-model fields plus path/query context. Existing parent IDs go in `path.*` columns. Conditional business requirements remain enforced by the original endpoint.
- Preview validates required/template fields and request-model constraints without creating records. It does not claim to validate database references, role permission, current workflow state or duplicates against saved records; these are checked during creation.
- Creation runs sequentially. Successful rows are retained in the current batch and never resubmitted when it continues. A service/network failure stops the batch and marks that row **Check records**, since its result may be uncertain.
- Correct rejected rows in a new workbook without already-created rows. Re-uploading a workbook is a new batch; entity-specific duplicate rules still apply.
- Existing multipart-only evidence uploaders, public applicant access/session flows, payment-gateway execution, approvals, publishing and deletion use their existing controls. The Excel catalog covers record creation, not a generic replacement for those actions.
- Creation choices are a catalog, not a grant of authority. A role can create only what the original endpoint permits. Keep the workspace open until a running batch completes, or use Stop after current row.

## Covered creation forms

| Workspace group | Forms |
|---|---|
| Academic governance | Assess program, Calendar version, Controlled record, Curriculum version, Delivery exception, Faculty conflict, Milestone, Set faculty availability, Set workload rule, Syllabus progress, Teaching plan |
| Academics | Allocation proposal, Announcement, Assignment, Committee, Committee member, Corrective action, Course, Course offering, Course outcome, Curriculum execution issue, Curriculum proposal, Dean scope assignment, Department, Faculty allocation, Meeting, Next plan, Program outcome, Program proposal, Programme, Quality review, Request hod appointment, Resolution, School / academic unit, Section, Start academic rollover, Student section, Student section members, Student section subjects, Teaching allocation, Timetable change, Timetable entry |
| Administration | Activity, Administration delegation, Approval policy, Comment, Evidence, Evidence policy, Plan, Promotion, Requirement, Routing rule, Sla policy, Specialist record |
| Admissions | Admission seat pool, Configure cycle program, Counselling session, Cycle, Eligibility rule, Quota, Record admission payment, Superadmin start application |
| Attendance | Attendance condonation, Attendance correction |
| Buildings & rooms | Building, Room |
| Calendar | Academic calendar entry, Academic calendar proposal, Calendar event |
| Campus & colleges | Campus |
| Campus governance | Branch operational plan, Campus escalation, Campus report, Chairman delegation, Delegation, Initiate chairman request, Risk, Risk action, Start workflow |
| Examinations | Assessment, Exam timetable |
| Faculty | Faculty assignment, Faculty material, Mentoring case, Mentoring note, Schedule mentoring follow up |
| Finance | Adjustment, Condonation invoice, Day close, Fee head, Fee structure, Reconciliation, Record payment, Refund, Vendor payment, Waiver request |
| Front office | Appointment, Call, Ticket, Visitor |
| Grievances | Raise complaint |
| HR & payroll | Faculty leave, Payroll run |
| Institute setup & employees | Department, Employee, Employee onboarding, Institute |
| Library | Book |
| Placements | Placement drive |
| Research | Research milestone, Research progress, Research project, Research publication |
| Student portal | Student calendar personal event, Student challan, Submit offline proof |
| Students | Student |
| Transport | Start transport trip, Transport allocation, Transport driver, Transport request, Transport route, Transport stop, Transport vehicle |

## Exact creation endpoint inventory

| Group | Creation form | Endpoint | Template columns |
|---|---|---|---:|
| Academic governance | Assess program | `POST /api/academic-governance/program/assessments` | 7 |
| Academic governance | Calendar version | `POST /api/academic-governance/calendar/versions` | 3 |
| Academic governance | Controlled record | `POST /api/academic-governance/records` | 4 |
| Academic governance | Curriculum version | `POST /api/academic-governance/curriculum/versions` | 5 |
| Academic governance | Delivery exception | `POST /api/academic-governance/delivery/exceptions` | 4 |
| Academic governance | Faculty conflict | `POST /api/academic-governance/faculty/conflicts` | 4 |
| Academic governance | Milestone | `POST /api/academic-governance/delivery/milestones` | 4 |
| Academic governance | Set faculty availability | `POST /api/academic-governance/faculty/availability` | 4 |
| Academic governance | Set workload rule | `POST /api/academic-governance/faculty/workload-rules` | 5 |
| Academic governance | Syllabus progress | `POST /api/academic-governance/delivery/plans/{plan_id}/progress` | 6 |
| Academic governance | Teaching plan | `POST /api/academic-governance/delivery/plans` | 3 |
| Academics | Allocation proposal | `POST /api/academics/allocation/proposals` | 3 |
| Academics | Announcement | `POST /api/academics/announcements` | 8 |
| Academics | Assignment | `POST /api/academics/section/{section_id}/assignments` | 6 |
| Academics | Committee | `POST /api/academics/committees` | 6 |
| Academics | Committee member | `POST /api/academics/committees/{committee_id}/members` | 3 |
| Academics | Corrective action | `POST /api/academics/quality/reviews/{review_id}/actions` | 6 |
| Academics | Course | `POST /api/academics/courses` | 12 |
| Academics | Course offering | `POST /api/academics/course-offerings` | 8 |
| Academics | Course outcome | `POST /api/academics/outcomes/course` | 4 |
| Academics | Curriculum execution issue | `POST /api/academics/curriculum-execution/issues` | 7 |
| Academics | Curriculum proposal | `POST /api/curriculum/proposals` | 15 |
| Academics | Dean scope assignment | `POST /api/academics/dean-scope-assignments` | 7 |
| Academics | Department | `POST /api/academics/departments` | 3 |
| Academics | Faculty allocation | `POST /api/academics/course-offerings/{offering_id}/faculty-allocations` | 3 |
| Academics | Meeting | `POST /api/academics/committees/meetings` | 3 |
| Academics | Next plan | `POST /api/academics/next-semester-plans` | 14 |
| Academics | Program outcome | `POST /api/academics/outcomes/program` | 4 |
| Academics | Program proposal | `POST /api/programs/proposals` | 8 |
| Academics | Programme | `POST /api/academics/programmes` | 7 |
| Academics | Quality review | `POST /api/academics/quality/reviews` | 12 |
| Academics | Request hod appointment | `POST /api/academics/hod-appointments` | 4 |
| Academics | Resolution | `POST /api/academics/committees/meetings/{meeting_id}/resolutions` | 6 |
| Academics | School / academic unit | `POST /api/academics/schools` | 2 |
| Academics | Section | `POST /api/academics/sections` | 8 |
| Academics | Start academic rollover | `POST /api/academic-rollover` | 4 |
| Academics | Student section | `POST /api/academics/student-sections` | 7 |
| Academics | Student section members | `POST /api/academics/student-sections/{identifier}/members` | 2 |
| Academics | Student section subjects | `POST /api/academics/student-sections/{identifier}/subjects` | 2 |
| Academics | Teaching allocation | `POST /api/academics/teaching-allocations` | 13 |
| Academics | Timetable change | `POST /api/academics/timetable-changes` | 8 |
| Academics | Timetable entry | `POST /api/academics/section/{section_id}/timetable` | 8 |
| Administration | Activity | `POST /api/administrative-plans/{plan_id}/activities` | 5 |
| Administration | Administration delegation | `POST /api/administration/delegations` | 9 |
| Administration | Approval policy | `POST /api/administration/approval-policies` | 9 |
| Administration | Comment | `POST /api/administrative-requirements/{requirement_id}/comments` | 3 |
| Administration | Evidence | `POST /api/administrative-requirements/{requirement_id}/evidence` | 6 |
| Administration | Evidence policy | `POST /api/administration/evidence-policies` | 7 |
| Administration | Plan | `POST /api/administrative-plans` | 7 |
| Administration | Promotion | `POST /api/specialist/hr/promotions` | 3 |
| Administration | Requirement | `POST /api/administrative-requirements` | 14 |
| Administration | Routing rule | `POST /api/administration/routing-rules` | 4 |
| Administration | Sla policy | `POST /api/administration/sla-policies` | 9 |
| Administration | Specialist record | `POST /api/specialist/{requirement_id}` | 3 |
| Admissions | Admission seat pool | `POST /api/admissions/seat-pools` | 8 |
| Admissions | Configure cycle program | `POST /api/admissions/cycles/{cycle_id}/programs` | 9 |
| Admissions | Counselling session | `POST /api/admissions/counselling/sessions` | 5 |
| Admissions | Cycle | `POST /api/admissions/cycles` | 7 |
| Admissions | Eligibility rule | `POST /api/admissions/eligibility/rules` | 6 |
| Admissions | Quota | `POST /api/admissions/eligibility/quotas` | 8 |
| Admissions | Record admission payment | `POST /api/admissions/{application_id}/payments` | 6 |
| Admissions | Superadmin start application | `POST /api/admissions/superadmin/start-application` | 4 |
| Attendance | Attendance condonation | `POST /api/attendance/condonation` | 5 |
| Attendance | Attendance correction | `POST /api/attendance/corrections` | 3 |
| Buildings & rooms | Building | `POST /api/campus-facilities/buildings` | 4 |
| Buildings & rooms | Room | `POST /api/campus-facilities/buildings/{building_id}/rooms` | 6 |
| Calendar | Academic calendar entry | `POST /api/academic-calendar` | 14 |
| Calendar | Academic calendar proposal | `POST /api/academic-calendar/proposals` | 16 |
| Calendar | Calendar event | `POST /api/calendar` | 10 |
| Campus & colleges | Campus | `POST /api/campus-groups` | 3 |
| Campus governance | Branch operational plan | `POST /api/bop` | 12 |
| Campus governance | Campus escalation | `POST /api/escalations` | 2 |
| Campus governance | Campus report | `POST /api/campus-reports` | 5 |
| Campus governance | Chairman delegation | `POST /api/delegations/chairman` | 17 |
| Campus governance | Delegation | `POST /api/delegations` | 5 |
| Campus governance | Initiate chairman request | `POST /api/approvals/chairman/initiate` | 6 |
| Campus governance | Risk | `POST /api/risks` | 10 |
| Campus governance | Risk action | `POST /api/risks/{risk_id}/actions` | 4 |
| Campus governance | Start workflow | `POST /api/workflows/start` | 5 |
| Examinations | Assessment | `POST /api/exams/assessments` | 9 |
| Examinations | Exam timetable | `POST /api/exams/timetable` | 11 |
| Faculty | Faculty assignment | `POST /api/faculty/assignments` | 7 |
| Faculty | Faculty material | `POST /api/portal/faculty/materials` | 7 |
| Faculty | Mentoring case | `POST /api/portal/faculty/mentees/{student_id}/mentoring-cases` | 6 |
| Faculty | Mentoring note | `POST /api/portal/faculty/mentoring-cases/{case_id}/notes` | 2 |
| Faculty | Schedule mentoring follow up | `POST /api/portal/faculty/mentoring-cases/{case_id}/follow-ups` | 2 |
| Finance | Adjustment | `POST /api/finance/adjustments` | 4 |
| Finance | Condonation invoice | `POST /api/finance/condonation-invoice` | 3 |
| Finance | Day close | `POST /api/finance/day-close` | 1 |
| Finance | Fee head | `POST /api/fees/heads` | 6 |
| Finance | Fee structure | `POST /api/fee-structures` | 14 |
| Finance | Reconciliation | `POST /api/finance/reconciliations` | 3 |
| Finance | Record payment | `POST /api/finance/payment` | 5 |
| Finance | Refund | `POST /api/finance/refunds` | 3 |
| Finance | Vendor payment | `POST /api/finance/vendor-payments` | 4 |
| Finance | Waiver request | `POST /api/finance/waiver-requests` | 3 |
| Front office | Appointment | `POST /api/frontdesk/appointments` | 10 |
| Front office | Call | `POST /api/frontdesk/calls` | 8 |
| Front office | Ticket | `POST /api/frontdesk/tickets` | 9 |
| Front office | Visitor | `POST /api/frontdesk/visitors` | 10 |
| Grievances | Raise complaint | `POST /api/grievance` | 3 |
| HR & payroll | Faculty leave | `POST /api/faculty/leave-requests` | 6 |
| HR & payroll | Payroll run | `POST /api/portal/payroll/runs` | 2 |
| Institute setup & employees | Department | `POST /api/institutes/{institute_id}/departments` | 3 |
| Institute setup & employees | Employee | `POST /api/institutes/{institute_id}/employees` | 7 |
| Institute setup & employees | Employee onboarding | `POST /api/institutes/faculty-onboarding` | 96 |
| Institute setup & employees | Institute | `POST /api/institutes` | 5 |
| Library | Book | `POST /api/library/books` | 5 |
| Placements | Placement drive | `POST /api/placements` | 5 |
| Research | Research milestone | `POST /api/faculty/research/projects/{project_id}/milestones` | 3 |
| Research | Research progress | `POST /api/faculty/research/projects/{project_id}/progress` | 2 |
| Research | Research project | `POST /api/faculty/research/projects` | 7 |
| Research | Research publication | `POST /api/faculty/research/publications` | 7 |
| Student portal | Student calendar personal event | `POST /api/portal/student/calendar/personal` | 4 |
| Student portal | Student challan | `POST /api/portal/student/fees/challans` | 3 |
| Student portal | Submit offline proof | `POST /api/portal/student/fees/offline-proofs` | 10 |
| Students | Student | `POST /api/students` | 7 |
| Transport | Start transport trip | `POST /api/transport/trips/start` | 3 |
| Transport | Transport allocation | `POST /api/transport/allocations` | 6 |
| Transport | Transport driver | `POST /api/transport/drivers` | 7 |
| Transport | Transport request | `POST /api/transport/requests` | 3 |
| Transport | Transport route | `POST /api/transport/routes` | 4 |
| Transport | Transport stop | `POST /api/transport/stops` | 8 |
| Transport | Transport vehicle | `POST /api/transport/vehicles` | 6 |

## Verification

- Workbook/template/preview tests cover all registered creation templates, required fields, types, JSON rows, wrong templates, formulas, row limits, role enforcement and preview without mutation.
- The facilities test executes an Excel-generated row through the real Campus Head creation route in an isolated database, then verifies persistence, duplicate rejection and role denial.
- Browser checks cover download, upload/preview, row errors, partial creation success, duplicate rejection, refresh and mobile layout.
- Frontend production build passed.
