# Super Admin academic UAT flow

Use a disposable demonstration institute only. Do not use real employee, student, bank, or email data.

## Prerequisites

- A programme must be independently approved with feasibility evidence.
- Create only synthetic courses and use a synthetic faculty inbox.
- Use a consecutive academic year such as `2026-27`; `2027` alone is invalid.
- The course-offering term must exactly match the effective curriculum term.

## Super Admin flow

1. Sign in as **Super Admin**.
2. Open **Academics → Departments**. Create or verify the department.
3. Open **Academics → Programmes**. Confirm the programme is approved; do not bypass Dean/Principal governance.
4. Open **Academics → Courses** and select the programme/department. Create each course with code, title, credits and semester.
5. Open **Curriculum**. Create the curriculum version using those courses, then publish it only after the independent academic approval is complete.
6. Open **Academics → Course Offerings**. Select the programme, the matching effective curriculum version, academic year, term and course. Create the offering.
7. As **HOD**, open **Course Offerings** and submit staffing, section-count and capacity requirements.
8. As **Academic Coordinator**, open **Student Sections**. Create section `A` with the same programme, year, term and semester as the course offering.
9. In the section, choose **Add subjects**. Only offerings with matching context and submitted HOD requirements are selectable. If a checkbox is disabled, fix the offering year/term/semester or HOD input; do not force it.
10. As **HR Manager**, onboard a synthetic faculty member with complete approved test-only details. Verify the generated offer letter does not contain credentials and that the queued credential email does.
11. As **Super Admin** or authorized Academic Coordinator, assign the faculty member to the offering and section.
12. Add synthetic students up to the section capacity. Re-adding the same student must not duplicate enrolment.
13. As **Timetable Coordinator**, create non-overlapping draft sessions for the assigned faculty, room and section. Resolve conflicts before publishing.
14. Log in as Faculty and Student. Verify the faculty roster, course/section assignment, timetable visibility, attendance and marks permissions.

## Expected protections

- Duplicate department/course/section business keys are rejected.
- Invalid academic year format is rejected.
- A course not in the effective curriculum cannot become an offering.
- A section cannot link a subject with mismatched year, term or semester.
- Capacity overflow is rejected without partially enrolling students.
- Timetable overlaps are rejected; choose another slot/room/faculty assignment.
- Faculty credentials belong in the onboarding email only, never in the offer letter.

## Evidence to retain

For each UAT run, retain screenshots of approval state, offering, section subjects, faculty allocation, timetable and faculty/student views. Record the synthetic IDs, API/browser outcome and any failed request; never place passwords, bank numbers or tokens in the evidence.
