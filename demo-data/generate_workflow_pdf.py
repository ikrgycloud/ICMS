"""Render the requested ICMS workflow guide using ReportLab."""
import csv
from html import escape
from pathlib import Path
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak, KeepTogether

ROOT = Path(__file__).resolve().parent
OUT = ROOT / 'ICMS-Complete-Workflow-Guide.pdf'
NAVY = colors.HexColor('#17324d')
RED = colors.HexColor('#8a1f2b')
styles = getSampleStyleSheet()
styles.add(ParagraphStyle(name='GuideTitle', fontName='Helvetica-Bold', fontSize=27, leading=33, textColor=NAVY, spaceAfter=14))
styles.add(ParagraphStyle(name='GuideHeading', fontName='Helvetica-Bold', fontSize=16, leading=21, textColor=NAVY, spaceAfter=11))
styles.add(ParagraphStyle(name='GuideSub', fontName='Helvetica-Bold', fontSize=11, leading=15, textColor=RED, spaceBefore=12, spaceAfter=6))
styles.add(ParagraphStyle(name='GuideBody', fontSize=10, leading=15, spaceAfter=9, textColor=colors.HexColor('#28384a')))
styles.add(ParagraphStyle(name='GuideCell', fontSize=8.4, leading=12))
styles.add(ParagraphStyle(name='GuideFlow', fontSize=11, leading=18, alignment=TA_CENTER, textColor=NAVY, spaceAfter=12))
story = []


def p(text, style='GuideBody'):
    return Paragraph(text, styles[style])


def heading(title):
    story.append(p(title, 'GuideHeading'))


def sub(title, text):
    story.append(KeepTogether([p(title, 'GuideSub'), p(text)]))


def flow(text):
    table = Table([[p(text, 'GuideFlow')]], colWidths=[174*mm])
    table.setStyle(TableStyle([('BACKGROUND',(0,0),(-1,-1),colors.HexColor('#edf3f8')),('BOX',(0,0),(-1,-1),.6,colors.HexColor('#d1dce8')),('LEFTPADDING',(0,0),(-1,-1),12),('RIGHTPADDING',(0,0),(-1,-1),12),('TOPPADDING',(0,0),(-1,-1),12),('BOTTOMPADDING',(0,0),(-1,-1),3)]))
    story.extend([table,Spacer(1,10)])


def table(headers, rows, widths):
    data = [[p(escape(str(x)),'GuideCell') for x in headers]] + [[p(escape(str(x)),'GuideCell') for x in row] for row in rows]
    result = Table(data, colWidths=[x*mm for x in widths], repeatRows=1, hAlign='LEFT')
    result.setStyle(TableStyle([('BACKGROUND',(0,0),(-1,0),colors.HexColor('#e7eef6')),('ROWBACKGROUNDS',(0,1),(-1,-1),[colors.white,colors.HexColor('#f6f8fb')]),('VALIGN',(0,0),(-1,-1),'TOP'),('LINEBELOW',(0,0),(-1,0),1,NAVY),('BOTTOMPADDING',(0,0),(-1,-1),7),('TOPPADDING',(0,0),(-1,-1),7),('LEFTPADDING',(0,0),(-1,-1),8),('RIGHTPADDING',(0,0),(-1,-1),8)]))
    story.append(result)


story.extend([Spacer(1,17*mm),p('ICMS<br/>Complete Workflow Guide','GuideTitle'),p('Institute setup, academics, onboarding, teaching and salary payments','GuideHeading'),p('Prepared for your current ICMS implementation | 27 November 2026'),Spacer(1,8*mm)])
flow('Institute &gt; Department / Branch &gt; Programme &gt; Semester &gt; Subject &gt; Course Offering &gt; Section')
story.append(p('Example: ICMS Workflow Demo &gt; CSE &gt; B.Tech CSE &gt; Semester 1 &gt; Programming &gt; November term offering &gt; Section A.'))
table(['Stage','Responsible role','Result'],[
    ('Foundation','Super Admin; Dean Academics','Institute, departments, leadership and programmes'),
    ('People','Super Admin; HR; Admissions','Faculty and student accounts with correct scope'),
    ('Teaching setup','Coordinator; HOD; Dean; VP','Offerings, faculty allocations and published timetable'),
    ('Delivery','Faculty; academic reviewers','Attendance, assignments, marks and published results'),
    ('Payroll','HR; Accountant; institute Super Admin','Leave deductions, salary payout and employee receipt'),
],[28,66,80])
story.extend([Spacer(1,8*mm),p('<b>How to read this guide:</b> Follow the stages in order. The guide describes the implemented ownership and handoffs. Super Admin can manage the selected institute, while operational roles work within their assigned scope.')])
story.append(PageBreak())

heading('1. Institute, departments and people')
sub('Step 1 - Create the institute | Super Admin','Sign in as Super Admin. Create the institute, then open its full workspace. Its departments, employees, students and operational records remain inside that institute.')
sub('Step 2 - Create departments / branches | Super Admin or Dean Academics','Create departments such as CSE, ECE and Mechanical with their codes and names. Link programmes to the correct department. In this structure, CSE is the department; B.Tech CSE is the programme.')
sub('Step 3 - Appoint leadership and the HOD | Super Admin','Under the selected institute, add the employee, choose Department Head / HOD and select the department. Use Reassign HOD to appoint an existing employee. Create Principal, Vice Principal, Dean, Academic Coordinator, HR, Finance and Accountant accounts with the appropriate institute or department scope.')
sub('Step 4 - Establish programmes | Authorized academic roles','Create a programme with department, code, name, level and duration. The app supports direct programme-master creation by authorized academic roles and a proposal route: HOD / Academic Coordinator / Programme Coordinator proposes; Dean Academics reviews; approval creates the programme.')
flow('Department + programme + leadership appointments<br/>&gt; Faculty onboarding &gt; Academic delivery setup')
sub('Step 5 - Onboard faculty | HR Manager or Super Admin','Open Human Resources and the Faculty account form. Enter personal and contact details, employment information, faculty role, department, qualifications, documents and assigned password. Configure basic salary, HRA, allowances, account holder, bank account and IFSC.')
story.append(p('The onboarding record creates the faculty login, staff profile and payroll salary structure. A login alone does not allocate teaching: an active teaching allocation is needed before courses appear under My Sections.'))
story.append(PageBreak())

heading('2. Subjects, faculty allocation and timetable')
sub('Step 6 - Create subjects and curriculum | Academic owners','Create each subject with code, title, programme, semester, academic credits and subject type. Organize subjects under the appropriate curriculum or regulation. Example: CS101 - Introduction to Programming - Semester 1 - 4 credits.')
sub('Step 7 - Create offerings and sections | Academic Coordinator','A catalogue subject becomes a course offering for a specific academic year and term. Select programme, subject, semester, term and teaching dates. Create sections such as A and B with capacity. The HOD supplies faculty needs, section count and delivery requirements.')
sub('Step 8 - Allocate faculty | HOD / Coordinator, reviewed by Dean','Select the section and proposed faculty member. Create and submit a Faculty Allocation proposal. The Dean reviews the submitted proposal. Approval activates the teaching allocation and links the faculty member to the section and its students. Super Admin also has a direct institute faculty-assignment action.')
flow('HOD / Coordinator proposes faculty allocation<br/>&gt; Dean reviews &gt; Approved allocation becomes active')
sub('Step 9 - Build and publish timetable | Academic Coordinator and reviewers','Add section, day, start and end times, room and teaching period. Resolve faculty, room and section clashes before publication.')
flow('Timetable Draft &gt; HOD Review &gt; Dean Review<br/>&gt; VP Review &gt; Approved &gt; Coordinator publishes')
story.append(p('Publication exposes the timetable to the relevant faculty and students and generates class sessions. Academic calendar approval is a separate flow: Coordinator drafts, Dean reviews, VP reviews when required, then Coordinator publishes.'))
sub('Step 10 - Run teaching | Faculty and academic reviewers','Faculty use allocated sections to conduct classes, mark attendance, provide materials and assignments, and enter marks. Student visibility follows enrollment. Marks pass through the configured review and publication steps before becoming published results.')
story.append(PageBreak())

heading('3. Student admissions and onboarding')
sub('Before applications | Admissions and academic / finance owners','Configure an admission cycle, programme intake, eligibility rules, seat capacity and fees. Programmes and the intended academic structure must exist before final student allocation.')
flow('Application &gt; Document verification &gt; Eligibility / selection<br/>&gt; Seat allocation &gt; Offer &gt; Applicant accepts')
sub('Class allocation | Admissions','Assign the final programme, campus, class section and group. This stage creates provisional student credentials and the admission invoice. Requested hostel and transport services are routed to their respective offices.')
flow('Admission payment &gt; Accountant verifies<br/>&gt; Finance Manager clears &gt; Principal final approval<br/>&gt; Admissions completes student conversion')
sub('Payment verification | Accountant','Verify the admission payment against the calculated payable amount. A recorded payment must complete the applicable verification step before Finance clearance.')
sub('Financial clearance | Finance Manager','Clear Finance only when verified payments and approved adjustments settle the required balance. The system calculates the balance on the server.')
sub('Final admission | Principal and Admissions','Admissions requests final approval after Finance clearance. The Principal completes the final admission approval. Admissions then completes conversion to an active student with the appropriate enrollments and portal access.')
sub('Student portal | Student and Parent','The student sees their enrolled subjects, timetable, attendance, assignments, published results, fee position and service information. Parent visibility follows the linked ward. A student account must have enrollment links to see its academic delivery records.')
story.append(PageBreak())

heading('4. Leave, payroll and salary credit')
flow('Employee submits leave &gt; HOD &gt; Vice Principal<br/>&gt; Principal final decision')
sub('Leave approvals | Employee and reviewers','Faculty submit through Leave &amp; Requests. HOD, VP and Principal use Approvals / My Approvals &gt; Faculty leave reviews. Each reviewer may approve, return or reject at their stage. Returned or rejected requests require a reason.')
sub('Generate payroll | HR Manager / HR Executive','Select the payroll month in Human Resources &gt; Payroll and generate monthly payroll. Only approved unpaid / loss-of-pay leave reduces salary. Paid leave and requests awaiting approval do not reduce it.')
flow('Gross salary - configured deductions - unpaid-leave deduction<br/>= Net salary payable')
story.append(p('<b>Unpaid-leave formula:</b> Gross monthly salary / calendar days in the payroll month x approved unpaid days. Half-days count as 0.5; cross-month leave contributes only the days in the selected month. Overlapping leave is counted once. The deduction is capped at the available salary after configured deductions.'))
story.append(p('<b>Example:</b> Gross salary INR 30,000; 30 calendar days; 2 approved unpaid days; no other deductions. Leave deduction is INR 2,000 and net salary is INR 28,000.'))
sub('Review and pay | Accountant or institute Super Admin','Open Finance &gt; Payroll payments or the institute Super Admin Salary payments screen. Open the run and review employees, gross salary, deductions, total payable, paid and remaining amounts. Choose Pay via RazorpayX and confirm the beneficiary and net amount.')
sub('Confirm credit | RazorpayX and ICMS','A submitted payout remains Processing until RazorpayX confirms Processed. ICMS then marks the salary Paid, updates the shared totals, creates the employee payslip record / printable receipt and sends an in-app notification. The employee can view payment amount, remaining salary, date and reference in My Payroll.')
story.append(p('<b>If leave changes:</b> HR must regenerate the month before an uninitiated payment. Existing payment postings retain their original amounts. Check payment reconciles an existing payout; do not create a replacement merely because confirmation is delayed.'))
story.append(PageBreak())

heading('5. Demo access, test payouts and verification')
sub('Open the demo','Visit <link href="http://localhost:8081" color="#17324d">http://localhost:8081</link>. Select one of the new demo login cards. The institute is <b>ICMS Workflow Demo</b>, code <b>INST482721F8DA</b>. Demo role passwords are <b>Demo@2026!</b>. Login aliases route to the institute automatically.')
sub('Super Admin access','Use your existing platform Super Admin account: username <b>superadmin</b>, current local demo password <b>demo123</b>, institute code blank. Select ICMS Workflow Demo and open its workspace. These credentials are for this local demonstration environment.')
sub('RazorpayX test-mode behavior','No real money moves in Test mode. After submitting a test payout, open it in RazorpayX and move its state to Processed. ICMS background reconciliation or Check payment then updates the employee payroll receipt. Test beneficiaries are explicitly marked and blocked when using live payout keys.')
story.append(p('<b>Current funding binding:</b> The configured RazorpayX funding account remains bound to ICMS-2. The separate ICMS Workflow Demo institute is not enabled to use it. Demo payroll can be reviewed without changing that binding. Its historical fee payments are synthetic DEMO-NO-MONEY ledger records.'))
sub('What was checked','Browser login and selected navigation screens were checked for representatives of all 43 roles. The live browser also exercised Professor leave submission, HOD approval, VP approval, Principal final approval, employee visibility, HR payroll regeneration and Accountant visibility of the same unpaid-leave deduction. Login routing, student enrollment links and payroll arithmetic were checked.')
story.append(p('<b>Verification limit:</b> These checks do not mean every possible action in every module was tested end to end. Most demonstration records were provisioned as synthetic examples; pending reviews remain for practice. No payouts were submitted while provisioning or checking this demo institute.'))
sub('Companion files','workflow-demo-role-logins.csv: one primary login for every role.<br/>workflow-demo-logins.csv: all 1,716 demo accounts.<br/>WORKFLOW-DEMO.txt: operational walkthrough.<br/>workflow-demo-role-audit.json and workflow-demo-leave-e2e.json: browser verification reports.')
story.append(PageBreak())

heading('Appendix: primary role logins')
story.append(p('All accounts below use <b>Demo@2026!</b> and belong to <b>ICMS Workflow Demo</b>. Additional department teams, faculty and student accounts are listed in the full login CSV.'))
with (ROOT/'workflow-demo-role-logins.csv').open(encoding='utf-8',newline='') as file:
    rows=list(csv.DictReader(file))
table(['Office','Role','Username'],[(r['office'],r['role'],r['username']) for r in rows],[15,79,80])


def footer(canvas,doc):
    canvas.saveState()
    canvas.setStrokeColor(colors.HexColor('#d6dfe9'))
    canvas.line(18*mm,16*mm,192*mm,16*mm)
    canvas.setFont('Helvetica',8)
    canvas.setFillColor(colors.HexColor('#5c6b7c'))
    canvas.drawString(18*mm,11*mm,'ICMS | Complete Workflow Guide | Local demo - 27 November 2026')
    canvas.drawRightString(192*mm,11*mm,f'Page {doc.page}')
    canvas.restoreState()


SimpleDocTemplate(str(OUT),pagesize=A4,rightMargin=18*mm,leftMargin=18*mm,
    topMargin=18*mm,bottomMargin=23*mm,title='ICMS Complete Workflow Guide',author='ICMS',
    subject='Institute, academics, onboarding, teaching and salary payment workflows').build(story,onFirstPage=footer,onLaterPages=footer)
print(OUT)
