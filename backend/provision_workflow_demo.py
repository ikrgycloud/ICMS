"""Explicit, isolated demo institute using the same provisioning as Super Admin.

Run: python provision_workflow_demo.py --apply
No real payments, email delivery or changes to existing institutes are performed.
"""
import argparse
import csv
import json
import os
from datetime import date, datetime, timedelta
from pathlib import Path

from sqlalchemy import insert
from database import TENANT, SessionLocal, DEMO_USERNAMES
from authority import secure_pwhash
from models import (User, Person, OrgScope, UserRole, AuthorityMembership,
                    Notification, WorkflowInstance, Approval)
import domain_models as D
from institute_models import Institute, EmployeeDirectory
from institutes import (ControlSession, institute_context, create_institute, InstituteIn,
                        EmployeeIn, _create_employee)

NAME = 'ICMS Workflow Demo'
PASSWORD = os.getenv('ICMS_DEMO_PASSWORD', 'Demo@2026!')
TODAY = date(2026, 11, 27)
TERM = '2026-Odd'
YEAR = '2026-27'
DEPTS = [('CSE', 'Computer Science'), ('ECE', 'Electronics and Communication'),
         ('MEC', 'Mechanical Engineering'), ('CIV', 'Civil Engineering'),
         ('EEE', 'Electrical Engineering'), ('MAT', 'Mathematics and Computing'),
         ('MGT', 'Management Studies'), ('HSS', 'Humanities and Sciences')]
FACULTY_OFFICES = frozenset({11, 12, 13, 14})


def put(s, model, identifier, **fields):
    obj = s.get(model, identifier)
    if obj is None:
        obj = model(id=identifier, **({'tenant_id': TENANT} if 'tenant_id' in model.__table__.columns else {}), **fields)
        s.add(obj)
        s.flush()
    return obj


def account_alias(row, user_id, username):
    with institute_context(row), SessionLocal() as s:
        user = s.get(User, user_id)
        user.username = username
        s.commit()
    with ControlSession() as registry:
        current = registry.get(EmployeeDirectory, username)
        if current and (current.institute_id != row.id or current.user_id != user_id):
            raise RuntimeError('Demo login alias already belongs to a different account')
        if not current:
            registry.add(EmployeeDirectory(employee_id=username, institute_id=row.id, user_id=user_id))
            registry.commit()


def employee(row, ctx, username, name, office, department=None):
    with institute_context(row), SessionLocal() as s:
        existing = s.query(User).filter_by(username=username).first()
        if existing:
            return s.query(D.StaffMember).filter_by(user_id=existing.id).one().id
    registration = dict(bank_account='1121431121541121', ifsc='HDFC0001234',
        bank_holder='ICMS Demo Test Beneficiary', bank_name='Dummy test beneficiary',
        bank_details_test_only=True, basic_salary='40000', hra='10000', allowances='5000',
        gross_salary='55000', salary_structure='Demo monthly salary')
    body = dict(name=name, office_n=office, department_id=department or '', password=PASSWORD)
    if office <= 35:
        # Registration, payroll records, an offer letter and credential email are
        # faculty-onboarding artifacts.  Passing them to campus roles such as
        # Principal or Librarian used to attempt an offer letter with no faculty
        # department and fail provisioning with an HTTP 503.
        faculty_registration = registration if office in FACULTY_OFFICES else None
        result = _create_employee(row.id, EmployeeIn(**body), ctx,
                                  registration=faculty_registration, documents=[])
        employee_id = result['employee']['employee_id']
        with institute_context(row), SessionLocal() as s:
            staff = s.query(D.StaffMember).filter_by(emp_id=employee_id).one()
            staff_id, user_id = staff.id, staff.user_id
    else:
        with institute_context(row), SessionLocal() as s:
            person_id, user_id, staff_id = 'person_' + username, 'user_' + username, 'staff_' + username
            role = s.query(__import__('models').Role).filter_by(office_n=office).first()
            put(s, Person, person_id, name=name, email='')
            put(s, User, user_id, person_id=person_id, username=username, password_hash=secure_pwhash(PASSWORD),
                office_n=office, role=role.name, scope_level='department' if department else 'campus',
                scope_ref=department or row.name, status='active', mfa_enabled=False)
            put(s, UserRole, 'ur_' + username, user_id=user_id, role_id=role.id,
                org_scope_id='scope_' + department if department else 'scope_institute')
            put(s, AuthorityMembership, 'authority_' + username, user_id=user_id, office_n=office,
                org_scope_id='scope_' + department if department else 'scope_institute', status='active')
            put(s, D.StaffMember, staff_id, emp_id=username.upper(), name=name, designation=role.name,
                office_n=office, user_id=user_id, dept_id=department, school_id='school_institute', campus=row.name)
            s.commit()
    account_alias(row, user_id, username)
    return staff_id


def make_people(row, ctx):
    roles = {}
    for office in list(range(1, 36)) + [38, 39, 40, 41, 42, 43]:
        if office in (10, 11, 12, 13, 14):
            continue
        label = DEMO_USERNAMES.get(office, f'office_{office}').replace('_', '-')
        dept = 'demo_dept_CSE' if office in (17, 41, 42, 43) else None
        roles[office] = employee(row, ctx, 'demo-' + label, 'Demo ' + label.replace('-', ' ').title(), office, dept)
    for d, (code, _) in enumerate(DEPTS):
        dept = 'demo_dept_' + code
        roles[('coordinator',code)] = roles[17] if d==0 else employee(row,ctx,'demo-academic-coordinator-'+code.lower(),
            'Demo '+code+' Academic Coordinator',17,dept)
        roles[('hod', code)] = employee(row, ctx, 'demo-hod' if d == 0 else 'demo-hod-' + code.lower(),
            'Demo ' + code + ' Department Head', 10, dept)
        for index in range(8):
            office = (11, 12, 13, 14)[index % 4]
            username = 'demo-' + DEMO_USERNAMES[office].replace('_', '-') if d == 0 and index < 4 else f'demo-faculty-{code.lower()}-{index+1:02}'
            roles[('faculty', code, index)] = employee(row, ctx, username,
                f'Demo Faculty {code} {index+1:02}', office, dept)
    return roles


def academics(row, roles, size):
    with institute_context(row), SessionLocal() as s:
        if s.get(Notification, 'demo_academics_complete'):
            return
        dean = s.get(D.StaffMember, roles[6])
        put(s, D.DeanScopeAssignment, 'demo_dean_scope', dean_user_id=dean.user_id,
            school_id='school_institute', active=True, effective_from=datetime(2026, 1, 1))
        for d, (code, _) in enumerate(DEPTS):
            dept = 'demo_dept_' + code
            program = 'demo_program_' + code
            put(s, D.Program, program, dept_id=dept, school_id='school_institute', code='BTECH-' + code,
                name='Bachelor of ' + code, level='UG', duration_years=4)
        s.commit()
        password_hash = secure_pwhash(PASSWORD)
        per_group = size // 32
        student_rows, user_rows, person_rows = [], [], []
        for d, (code, _) in enumerate(DEPTS):
            for sem_index, sem in enumerate((1, 3, 5, 7)):
                for index in range(per_group):
                    n = d * 4 * per_group + sem_index * per_group + index + 1
                    sid, uid, pid = f'demo_student_{n:04}', f'demo_user_student_{n:04}', f'demo_person_student_{n:04}'
                    student_rows.append(dict(id=sid, tenant_id=TENANT, roll_no=f'DEMO2026{code}{sem}{index+1:03}',
                        name=f'Demo Student {code} {sem} {index+1:03}', email=f'student{n:04}@example.test',
                        program_id='demo_program_' + code, dept_id='demo_dept_' + code, campus=row.name,
                        campus_scope_id='scope_institute', batch=str(2026 - sem//2), semester=sem, section='A',
                        status='active', cgpa=round(5.5 + (n % 40) / 10, 1), hosteller=n%3 == 0,
                        scholarship=n%7 == 0, student_type='Regular', user_id=uid))
                    person_rows.append(dict(id=pid, tenant_id=TENANT, name=student_rows[-1]['name'], email=student_rows[-1]['email']))
                    user_rows.append(dict(id=uid, tenant_id=TENANT, person_id=pid, username=f'demo-student-{n:04}',
                        password_hash=password_hash, office_n=36, role='Student', scope_level='individual',
                        scope_ref=sid, status='active', mfa_enabled=False))
        if not s.query(D.Student).filter(D.Student.id.like('demo_student_%')).count():
            s.execute(insert(Person), person_rows)
            s.execute(insert(User), user_rows)
            s.execute(insert(D.Student), student_rows)
            s.commit()
        else:
            student_rows = [dict((col.name,getattr(item,col.name)) for col in D.Student.__table__.columns)
                for item in s.query(D.Student).filter(D.Student.id.like('demo_student_%')).all()]
        for d, (code, _) in enumerate(DEPTS):
            dept, program = 'demo_dept_' + code, 'demo_program_' + code
            for sem_index, sem in enumerate((1,3,5,7)):
                group = [student for student in student_rows if student['dept_id']==dept and student['semester']==sem]
                for c in range(4):
                    suffix = f'{code}_{sem}_{c+1}'
                    course_id, offering_id, section_id = 'demo_course_'+suffix, 'demo_offering_'+suffix, 'demo_section_'+suffix
                    faculty = s.get(D.StaffMember, roles[('faculty',code,(sem_index*4+c)%8)])
                    put(s,D.Course,course_id,dept_id=dept,program_id=program,school_id='school_institute',
                        code=f'{code}{sem}0{c+1}',title=f'{code} {("Foundations","Applied Studies","Laboratory","Project Studio")[c]} {sem}',
                        credits=3,semester=sem,status='Active')
                    put(s,D.CourseOffering,offering_id,course_id=course_id,program_id=program,academic_year=YEAR,
                        term=TERM,semester=sem,status='Published',created_by=s.get(D.StaffMember,roles[17]).user_id,
                        course_start_date=date(2026,8,3),expected_completion_date=date(2026,12,19),execution_status='In Progress')
                    put(s,D.HODInput,'demo_hod_input_'+suffix,offering_id=offering_id,required_faculty_count=1,
                        required_sections=1,expected_capacity=per_group,delivery_type='theory',status='Submitted',
                        created_by=s.get(D.StaffMember,roles[('hod',code)]).user_id)
                    put(s,D.Section,section_id,course_id=course_id,offering_id=offering_id,dept_id=dept,
                        school_id='school_institute',term=TERM,section_code='A',faculty_person_id=faculty.id,
                        room=f'{code}-{sem}{c+1}',schedule=f'Mon–Fri {9+sem_index*2:02}:00',capacity=per_group+10,scope_ref=dept)
                    put(s,D.TeachingAllocation,'demo_teaching_'+suffix,faculty_id=faculty.id,course_id=course_id,
                        section_id=section_id,academic_year=YEAR,term=TERM,status='active',lecture_hours=3,
                        workload_units=3,is_coordinator=True,effective_from=date(2026,8,1),effective_to=date(2026,12,31),assigned_by=dean.user_id)
                    put(s,D.FacultyAllocation,'demo_fac_alloc_'+suffix,offering_id=offering_id,section_id=section_id,
                        faculty_person_id=faculty.id,term=TERM,workload_units=3,status='APPROVED',created_by=dean.user_id,approved_by=dean.user_id)
                    for meeting in range(2):
                        tid=f'demo_timetable_{suffix}_{meeting}'
                        put(s,D.TimetableEntry,tid,section_id=section_id,day_of_week=(c+meeting*2)%5,
                            start_time=f'{9+sem_index*2:02}:00',end_time=f'{10+sem_index*2:02}:00',room=f'{code}-{sem}{c+1}',
                            building=code+' Academic Block',effective_from=date(2026,8,1),effective_to=date(2026,12,31),status='active')
                        put(s,D.TimetablePlanWorkflow,'demo_plan_'+tid,offering_id=offering_id,section_id=section_id,
                            timetable_entry_id=tid,status='Published',submitted_by=dean.user_id,updated_by=dean.user_id,last_action='publish',reason='Seeded published demo timetable')
                    enrollments, attendance, marks = [], [], []
                    for student in group:
                        enrollments.append(dict(id=f"enr_{suffix}_{student['id']}",tenant_id=TENANT,student_id=student['id'],section_id=section_id,status='enrolled'))
                        for day_index in range(20):
                            on_date=TODAY-timedelta(days=day_index+1)
                            present=(int(student['id'][-4:])+day_index+c)%8 != 0
                            attendance.append(dict(id=f"att_{suffix}_{student['id']}_{day_index}",tenant_id=TENANT,
                                section_id=section_id,student_id=student['id'],on_date=on_date,present=present,
                                status='present' if present else 'absent',marked_by=faculty.user_id,note='Synthetic demo attendance'))
                    for a in range(2):
                        aid=f'demo_assessment_{suffix}_{a}'
                        put(s,D.Assessment,aid,section_id=section_id,name=('Midterm 1','Midterm 2')[a],
                            max_marks=100,weight=.5,assessment_type='exam',academic_year=YEAR,
                            scheduled_at=datetime(2026,10+a,12,10),published=True,status='published',
                            marks_state='published',created_by=faculty.user_id,published_by=faculty.user_id)
                        for student in group:
                            marks.append(dict(id=f"mark_{aid}_{student['id']}",tenant_id=TENANT,assessment_id=aid,
                                student_id=student['id'],score=40+(int(student['id'][-4:])+a*7+c*3)%61,status='published',entered_by=faculty.user_id))
                    if not s.query(D.Enrollment).filter_by(section_id=section_id).count(): s.execute(insert(D.Enrollment),enrollments)
                    if not s.query(D.AttendanceRecord).filter_by(section_id=section_id).count(): s.execute(insert(D.AttendanceRecord),attendance)
                    if not s.query(D.Mark).filter(D.Mark.assessment_id.like('demo_assessment_'+suffix+'_%')).count(): s.execute(insert(D.Mark),marks)
                    s.commit()
                for category,title,day in [('Teaching','Teaching period',3),('Examination','Midterm examination',12),('Review','Academic progress review',20)]:
                    put(s,D.AcademicCalendarEntry,f'demo_cal_{code}_{sem}_{category}',term=TERM,academic_year=YEAR,
                        program_id=program,department_id=dept,student_year=sem//2+1,title=f'{code} semester {sem}: {title}',
                        category=category,campus=row.name,start_date=date(2026,11,day),end_date=date(2026,11,day),
                        status='Published',created_by=dean.user_id,owner_office_n=17)
        put(s,Notification,'demo_academics_complete',user_id=dean.user_id,title='Demo academic data ready',
            body='128 course offerings, active faculty allocations, published timetables, enrollments, attendance and marks are linked.')
        s.commit()
    with ControlSession() as registry:
        for student in student_rows:
            username=f"demo-student-{int(student['id'][-4:]):04}"
            for alias in (username,student['roll_no'].lower()):
                if not registry.get(EmployeeDirectory,alias):
                    registry.add(EmployeeDirectory(employee_id=alias,institute_id=row.id,user_id=student['user_id']))
        registry.commit()


def operations(row, roles):
    from portal_api import create_payroll_run
    with institute_context(row),SessionLocal() as s:
        if s.get(Notification,'demo_operations_complete'): return
        students=s.query(D.Student).order_by(D.Student.id).all()
        parent_person=put(s,Person,'demo_parent_person',name='Demo Parent',email='parent@example.test')
        parent=put(s,User,'demo_parent_user',person_id=parent_person.id,username='demo-parent',password_hash=secure_pwhash(PASSWORD),
            office_n=37,role='Parent',scope_level='individual',scope_ref=students[0].id,status='active',mfa_enabled=False)
        s.commit()
        with ControlSession() as registry:
            if not registry.get(EmployeeDirectory,'demo-parent'):
                registry.add(EmployeeDirectory(employee_id='demo-parent',institute_id=row.id,user_id=parent.id));registry.commit()
        accounts=s.get(D.StaffMember,roles[23])
        for n,student in enumerate(students):
            amount=60000
            paid=(0,30000,60000)[n%3]
            inv=put(s,D.FeeInvoice,'demo_invoice_'+student.id,student_id=student.id,term=TERM,
                amount=amount,gross_amount=amount,net_amount=amount,paid=paid,status='paid' if paid==amount else 'partial' if paid else 'due',
                due_date=date(2026,12,15),invoice_number=f'DEMO-FEE-{n+1:05}')
            if paid:
                put(s,D.Payment,'demo_payment_'+student.id,invoice_id=inv.id,student_id=student.id,
                    amount=paid,method='demo',reference=f'DEMO-NO-MONEY-{n+1:05}',status='success',
                    recorded_by_user_id=accounts.user_id,verified_by_user_id=accounts.user_id,verified_at=datetime(2026,11,1),remarks='Synthetic ledger only; no money collected')
        for n in range(200):
            put(s,D.Book,f'demo_book_{n}',isbn=f'DEMO-{n:05}',title=f'Demo Academic Reference Volume {n+1}',
                author='ICMS Demo Author',category=DEPTS[n%8][0],copies_total=10,copies_available=9 if n<100 else 10)
            if n<100:
                student=students[n]
                put(s,D.BookLoan,f'demo_loan_{n}',book_id=f'demo_book_{n}',borrower=student.roll_no,
                    student_id=student.id,borrower_name=student.name,issued_on=TODAY-timedelta(days=10),
                    due_on=TODAY+timedelta(days=4),returned=False)
            put(s,D.Asset,f'demo_asset_{n}',campus_scope_id='scope_institute',tag=f'DEMO-ASSET-{n:04}',
                name=f'Demo {("Computer","Projector","Lab Instrument","Furniture")[n%4]} {n+1}',
                category=('IT','AV','Lab','Furniture')[n%4],location=DEPTS[n%8][0]+' Block',status='active',value=15000+n*100)
        for n in range(100):
            room=put(s,D.HostelRoom,f'demo_hostel_{n}',block='Demo Block '+('A' if n<50 else 'B'),room_no=str(n+101),capacity=4,occupied=4)
            for i in range(4):
                student=students[n*4+i]
                student.hosteller=True
                put(s,D.HostelAllocation,f'demo_hostel_alloc_{n}_{i}',room_id=room.id,student_id=student.id,student_name=student.name,status='active')
        for n in range(10):
            route=put(s,D.TransportRoute,f'demo_route_{n}',name=f'Demo Route {n+1}',route_code=f'DEMO-R{n+1:02}',
                vehicle_no=f'DEMO-BUS-{n+1}',seats=60,seats_taken=40,status='active',stops='Campus, Central Stop, North Stop')
            stop=put(s,D.TransportStop,f'demo_stop_{n}',route_id=route.id,name='Central Stop',sequence=1,pickup_time='08:00',drop_time='17:30')
            for i in range(40):
                student=students[400+n*40+i]
                put(s,D.TransportAllocation,f'demo_trans_alloc_{n}_{i}',student_id=student.id,route_id=route.id,stop_id=stop.id,status='active')
        for n,(code,_) in enumerate(DEPTS):
            put(s,D.JobPosting,f'demo_job_{code}',title=f'{code} Faculty Recruitment',dept=code,kind='Faculty',openings=3,status='open')
            put(s,D.ResearchProject,f'demo_research_{code}',title=f'{code} Applied Research Initiative',pi_name='Demo Principal Investigator',
                dept=code,agency='Demo Research Council',grant_amount=500000,status='active',owner_id=roles[('faculty',code,0)],
                category='Research',summary='Synthetic research project',start_date=date(2026,8,1),expected_end_date=date(2027,7,31))
            for j,status in enumerate(('draft','submitted','approved','rejected')):
                faculty=s.get(D.StaffMember,roles[('faculty',code,j)])
                wf=None
                if status=='submitted':
                    wf=put(s,WorkflowInstance,f'demo_leave_workflow_{code}',process_key='faculty_leave',label='Faculty leave',office_n=25,
                        title=f'Demo {code} faculty leave review',state='submitted',initiator_id=faculty.user_id,
                        initiator_name=faculty.name,current_stage=1,scope_level='department',scope_ref=faculty.dept_id)
                put(s,D.LeaveRequest,f'demo_leave_{code}_{j}',staff_id=faculty.id,staff_name=faculty.name,kind='Unpaid' if j==2 else 'Casual',
                    from_date=date(2026,11,9+j*3),to_date=date(2026,11,10+j*3),days=2,
                    reason='Synthetic demo leave request',status=status,requested_by=faculty.user_id,
                    workflow_instance_id=wf.id if wf else None,submitted_at=datetime(2026,11,1))
        for n in range(12):
            put(s,D.Partner,f'demo_partner_{n}',name=f'Demo Industry Partner {n+1}',kind='Industry',scope='Placements',status='active',started_on=date(2026,1,1))
            put(s,D.PlacementDrive,f'demo_drive_{n}',campus_scope_id='scope_institute',company=f'Demo Industry Partner {n+1}',
                role='Graduate Engineer',ctc=500000+n*50000,date=TODAY+timedelta(days=n+1),eligible_cgpa=6,status='upcoming',offers=0)
        for n,category in enumerate(('Salaries','Infrastructure','Labs','Library','Transport','Research')):
            put(s,D.BudgetLine,'demo_budget_'+str(n),campus=row.name,campus_scope_id='scope_institute',category=category,
                allocated=10000000,spent=3500000+n*200000,fiscal_year=YEAR)
        for n in range(20):
            put(s,D.Announcement,f'demo_announcement_{n}',title=f'Demo campus announcement {n+1}',
                body='Demonstration of institute announcements, academic deadlines and student services.',
                audience='all_students',campus=row.name,status='published',published_at=datetime(2026,11,20),created_by=accounts.user_id)
        cycle=put(s,D.AdmissionCycle,'demo_cycle',code='DEMO-2026',name='Demo Admissions 2026',academic_year=YEAR,
            campus=row.name,opens_at=datetime(2026,1,1),closes_at=datetime(2026,12,31),status='active')
        for n in range(240):
            program=s.get(D.Program,'demo_program_'+DEPTS[n%8][0])
            put(s,D.Application,f'demo_application_{n}',applicant_name=f'Demo Applicant {n+1:03}',email=f'applicant{n+1}@example.test',
                program_id=program.id,program_name=program.name,score=50+n%50,status='submitted',current_status='SUBMITTED',
                cycle_id=cycle.id,application_no=f'DEMO-APP-{n+1:04}',campus=row.name,submitted_at=datetime(2026,11,1))
        s.commit()
        hr=s.get(D.StaffMember,roles[24])
        create_payroll_run({'payroll_month':'2026-11','run_name':'November 2026 Demo Payroll'}, {'office_n':24,'sub':hr.user_id},s)
        put(s,Notification,'demo_operations_complete',user_id=hr.user_id,title='Demo operational data ready',
            body='Demo payroll is generated with approved unpaid-leave deductions. Demo invoices and payments are synthetic; no real transactions were made.')
        s.commit()


def teaching_sessions(row):
    """Attach the legacy attendance fixtures to actual published class sessions."""
    from teaching import class_session_for_timetable
    with institute_context(row),SessionLocal() as s:
        if s.get(Notification,'demo_sessions_complete'): return
        sections=s.query(D.Section).filter(D.Section.id.like('demo_section_%')).all()
        for section in sections:
            entries=s.query(D.TimetableEntry).filter_by(section_id=section.id).all()
            by_day={entry.day_of_week:entry for entry in entries}
            dates=[TODAY-timedelta(days=n+1) for n in range(70) if (TODAY-timedelta(days=n+1)).weekday() in by_day][:20]
            allocation=s.query(D.TeachingAllocation).filter_by(section_id=section.id,status='active').one()
            sessions=[]
            for on_date in dates:
                session=class_session_for_timetable(s,by_day[on_date.weekday()],on_date,allocation)
                session.status='completed'
                sessions.append(session)
            s.commit()
            updates=[]
            for attendance in s.query(D.AttendanceRecord).filter_by(section_id=section.id).all():
                index=int(attendance.id.rsplit('_',1)[-1])
                session=sessions[index%len(sessions)]
                updates.append(dict(id=attendance.id,on_date=session.session_date,session_id=session.id,
                    class_session_id=session.id,finalized_at=session.scheduled_end))
            if updates:s.bulk_update_mappings(D.AttendanceRecord,updates)
            s.commit()
        put(s,Notification,'demo_sessions_complete',user_id='',title='Demo class sessions ready',body='Attendance is linked to published timetable sessions.')
        s.commit()


def parent_account(row):
    with institute_context(row),SessionLocal() as s:
        person=put(s,Person,'demo_parent_person',name='Demo Parent',email='parent@example.test')
        user=put(s,User,'demo_parent_user',person_id=person.id,username='demo-parent',password_hash=secure_pwhash(PASSWORD),
            office_n=37,role='Parent',scope_level='individual',scope_ref='demo_student_0001',status='active',mfa_enabled=False)
        put(s,UserRole,'demo_parent_role',user_id=user.id,role_id='role_37_0',org_scope_id='scope_institute')
        s.commit()
    account_alias(row,'demo_parent_user','demo-parent')


def review_queues(row,roles):
    from portal_api import create_payroll_run
    with institute_context(row),SessionLocal() as s:
        if s.get(Notification,'demo_reviews_complete'): return
        for n,(code,_) in enumerate(DEPTS):
            coordinator=s.get(D.StaffMember,roles[('coordinator',code)])
            hod=s.get(D.StaffMember,roles[('hod',code)])
            for stage,office in ((2,5),(3,4)):
                faculty=s.get(D.StaffMember,roles[('faculty',code,stage+2)])
                reviewer=s.get(D.StaffMember,roles[office])
                wf=put(s,WorkflowInstance,f'demo_review_leave_{code}_{stage}',process_key='faculty_leave',label='Faculty leave',
                    office_n=25,title=f'Demo {code} leave awaiting {reviewer.designation}',state='under_review',
                    initiator_id=faculty.user_id,initiator_name=faculty.name,current_stage=stage,scope_level='department',scope_ref=hod.dept_id)
                put(s,D.LeaveRequest,f'demo_stage_leave_{code}_{stage}',staff_id=faculty.id,staff_name=faculty.name,
                    kind='Casual',from_date=date(2026,12,stage),to_date=date(2026,12,stage),days=1,
                    reason='Synthetic approval queue example',status='under_review',requested_by=faculty.user_id,workflow_instance_id=wf.id,
                    submitted_at=datetime(2026,11,25))
                for previous in range(1,stage):
                    actor=hod if previous==1 else s.get(D.StaffMember,roles[5])
                    put(s,Approval,f'demo_leave_approval_{code}_{stage}_{previous}',workflow_id=wf.id,
                        actor_id=actor.user_id,actor_name=actor.name,stage=previous,
                        stage_label='HOD' if previous==1 else 'Vice Principal',decision='APPROVE',authority='FULL',
                        reason='Seeded demo approval history')
                put(s,Notification,f'demo_leave_notice_{code}_{stage}',user_id=reviewer.user_id,severity='action',
                    title='Faculty leave review',body=f'{faculty.name}: a demo leave request is waiting for your decision.')
            for state,office in (('Dean Review',6),('VP Review',5)):
                reviewer=s.get(D.StaffMember,roles[office])
                put(s,D.AcademicCalendarEntry,f'demo_review_calendar_{code}_{office}',term=TERM,academic_year=YEAR,
                    program_id='demo_program_'+code,department_id=hod.dept_id,student_year=1,
                    title=f'{code}: demo calendar awaiting {reviewer.designation}',category='Teaching',campus=row.name,
                    start_date=date(2026,12,7),end_date=date(2026,12,11),status=state,requires_vp=True,
                    created_by=coordinator.user_id,owner_office_n=17,
                    dean_approved_by=s.get(D.StaffMember,roles[6]).user_id if office==5 else '')
            section=s.get(D.Section,'demo_section_'+code+'_1_1')
            timetable=put(s,D.TimetableEntry,'demo_review_timetable_'+code,section_id=section.id,day_of_week=4,
                start_time='17:00',end_time='18:00',room=code+'-Review',building=code+' Academic Block',
                effective_from=date(2026,12,1),effective_to=date(2026,12,31),status='active',created_by=coordinator.user_id)
            put(s,D.TimetablePlanWorkflow,'demo_review_plan_'+code,offering_id=section.offering_id,
                section_id=section.id,timetable_entry_id=timetable.id,status=('HOD Review','Dean Review','VP Review')[n%3],
                submitted_by=coordinator.user_id,updated_by=coordinator.user_id,last_action='submit',reason='Demo review queue')
        s.commit()
        create_payroll_run({'payroll_month':'2026-11','run_name':'November 2026 Demo Payroll'},
            {'office_n':24,'sub':s.get(D.StaffMember,roles[24]).user_id},s)
        put(s,Notification,'demo_reviews_complete',user_id=s.get(D.StaffMember,roles[6]).user_id,
            title='Demo approval queues ready',body='Calendars, timetables and faculty leave include staged pending reviews for HOD, Dean, VP and Principal.')
        s.commit()


def service_queues(row,roles):
    from frontdesk_models import FrontDeskVisitor, FrontDeskAppointment, FrontDeskTicket, FrontDeskCall
    with institute_context(row),SessionLocal() as s:
        if s.get(Notification,'demo_services_complete'):return
        front=s.get(D.StaffMember,roles[35])
        purchase=s.get(D.StaffMember,roles[32])
        principal=s.get(D.StaffMember,roles[4])
        for n in range(80):
            student=s.get(D.Student,f'demo_student_{n+1:04}')
            put(s,D.Complaint,f'demo_complaint_{n}',kind='Discipline' if n%3==0 else 'Grievance',
                raised_by=student.name,student_id=student.id,subject=f'Demo student service case {n+1}',
                detail='Synthetic case for student-affairs review.',status=('open','investigating','resolved')[n%3],severity='normal')
            put(s,WorkflowInstance,f'demo_purchase_{n}',process_key='purchase_request',label='Purchase request',
                office_n=32,title=f'Demo lab and classroom requisition {n+1}',state=('draft','submitted','approved')[n%3],
                amount=5000+n*1500,initiator_id=purchase.user_id,initiator_name=purchase.name,current_stage=1,
                scope_level='campus',scope_ref=row.name)
        for n in range(60):
            when=datetime(2026,11,27,9)+timedelta(minutes=n*5)
            visitor=put(s,FrontDeskVisitor,f'demo_visitor_{n}',name=f'Demo Visitor {n+1}',category='General Visitor',
                purpose='Demo campus appointment',host_name=principal.name,host_user_id=principal.user_id,
                reference=f'DEMO-VIS-{n+1:04}',status=('ARRIVED','CHECKED_IN','CHECKED_OUT')[n%3],
                arrived_at=when,created_by=front.user_id)
            put(s,FrontDeskAppointment,f'demo_appointment_{n}',reference=f'DEMO-APT-{n+1:04}',visitor_id=visitor.id,
                visitor_name=visitor.name,host_name=principal.name,host_user_id=principal.user_id,
                purpose='Demo appointment',location='Demo Reception',starts_at=when+timedelta(days=1),status='SCHEDULED',created_by=front.user_id)
            put(s,FrontDeskTicket,f'demo_ticket_{n}',number=f'DEMO-TKT-{n+1:04}',requester=f'Demo Requester {n+1}',
                subject='Demo helpdesk service request',description='Synthetic support request',
                category='General',assigned_office='Admin Manager',status=('NEW','IN_PROGRESS','RESOLVED')[n%3],created_by=front.user_id)
            put(s,FrontDeskCall,f'demo_call_{n}',caller=f'Demo Caller {n+1}',purpose='Demo admission enquiry',
                recipient='Admission Officer',operator=front.name,outcome='MESSAGE_TAKEN',message='Synthetic call record',started_at=when,status='CLOSED')
        put(s,Notification,'demo_services_complete',user_id=front.user_id,title='Demo service queues ready',body='Visitors, appointments, calls, helpdesk, grievances and purchase requisitions are synthetic.')
        s.commit()


def export(row, destination):
    with institute_context(row),SessionLocal() as s:
        users=s.query(User).filter(User.username.like('demo-%')).order_by(User.office_n,User.username).all()
        records=[dict(institute=NAME,institute_code=row.code,role=u.role,office=u.office_n,username=u.username,password=PASSWORD) for u in users]
        counts={name:s.query(getattr(D,name)).count() for name in ('Department','Program','Course','CourseOffering','Section',
            'StaffMember','Student','TeachingAllocation','TimetableEntry','Enrollment','AttendanceRecord','Assessment','Mark',
            'ClassSession','FeeInvoice','Payment','LeaveRequest','PayrollEmployee','PayrollEntry','Book','BookLoan','Asset','Application',
            'HostelRoom','HostelAllocation','TransportRoute','TransportAllocation','Complaint','Partner','PlacementDrive')}
    Path(destination).parent.mkdir(parents=True,exist_ok=True)
    with open(destination,'w',newline='',encoding='utf-8') as file:
        writer=csv.DictWriter(file,fieldnames=list(records[0]));writer.writeheader();writer.writerows(records)
    manifest=dict(institute_id=row.id,institute_code=row.code,institute=NAME,counts=counts,logins=len(records),password=PASSWORD)
    Path(destination).with_suffix('.json').write_text(json.dumps(manifest,indent=2),encoding='utf-8')
    print(json.dumps(manifest),flush=True)


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--apply',action='store_true')
    parser.add_argument('--students',type=int,default=1600);parser.add_argument('--output',default='/tmp/icms-workflow-demo-logins.csv')
    args=parser.parse_args()
    if not args.apply: raise SystemExit('Pass --apply to create the isolated demo institute.')
    if os.getenv('ICMS_ENVIRONMENT','development').lower() in {'production','prod'}: raise SystemExit('Demo provisioning is disabled in production.')
    if args.students<32 or args.students%32: raise SystemExit('Student count must be a positive multiple of 32.')
    with ControlSession() as s:
        admin=s.query(User).filter_by(office_n=28,role='Super Admin',status='active').first()
        if not admin: raise RuntimeError('An existing Super Admin is required')
        ctx={'sub':admin.id,'tenant_id':admin.tenant_id,'office_n':28,'role':'Super Admin','auth_level':'mfa'}
        row=s.query(Institute).filter_by(name=NAME,owner_tenant_id=admin.tenant_id).first()
    if not row:
        result=create_institute(InstituteIn(name=NAME,location='Hyderabad — demo campus'),ctx)
        with ControlSession() as s: row=s.get(Institute,result['institute']['id'])
    if row.status!='active': raise RuntimeError('Demo institute provisioning did not complete')
    print('Demo institute ready; preparing departments and employee accounts',flush=True)
    with institute_context(row),SessionLocal() as s:
        for code,name in DEPTS:
            put(s,D.Department,'demo_dept_'+code,code=code,name=name,campus=row.name,school_id='school_institute',status='active')
            put(s,OrgScope,'scope_demo_dept_'+code,level='department',name=name,parent_id='scope_institute')
        s.commit()
    roles=make_people(row,ctx)
    print('Role accounts ready; preparing linked academic records',flush=True)
    academics(row,roles,args.students)
    parent_account(row)
    teaching_sessions(row)
    print('Academic records ready; preparing operational workflows',flush=True)
    operations(row,roles)
    review_queues(row,roles)
    service_queues(row,roles)
    export(row,args.output)


if __name__=='__main__': main()
