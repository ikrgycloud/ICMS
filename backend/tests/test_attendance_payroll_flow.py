"""Isolated teacher-attendance/payroll and student-percentage data-flow checks."""
import sys
import unittest
from pathlib import Path
from datetime import date, datetime
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from isolated_test_environment import prepare
prepare(demo=True)
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from fastapi import HTTPException
from models import Base
import domain_models as D
from staff_attendance import attendance_month
from payroll_service import unpaid_leave, check_leave_current, leave_snapshot
from portal_api import _ensure_payroll_run_entries, _student_attendance_pct, student_attendance
from tenancy_context import database_id


class AttendancePayrollTests(unittest.TestCase):
    def setUp(self):
        self.engine=create_engine('sqlite://')
        Base.metadata.create_all(self.engine)
        self.s=Session(self.engine)
        self.token=database_id.set('isolated-attendance-institute')
        self.clock=patch('staff_attendance.local_today',return_value=date(2026,12,2));self.clock.start()
        self.s.add_all([D.StaffMember(id='teacher',tenant_id='t_main',name='Teacher',emp_id='T1',user_id='teacher-login',office_n=13,status='active',date_joined=date(2026,1,1),dept_id='dept',campus='Main Campus'),
            D.Department(id='dept',tenant_id='t_main',name='CSE',code='CSE',status='active'),
            D.Course(id='course',tenant_id='t_main',dept_id='dept',code='C1',title='Course',semester=1),
            D.Section(id='section',tenant_id='t_main',dept_id='dept',course_id='course',section_code='A'),
            D.TeachingAllocation(id='allocation',tenant_id='t_main',faculty_id='teacher',section_id='section',status='active',effective_from=date(2026,11,1),effective_to=date(2026,11,30)),
            D.TimetableEntry(id='entry',tenant_id='t_main',section_id='section',day_of_week=0,effective_from=date(2026,11,1),effective_to=date(2026,11,30),status='active'),
            D.TimetablePlanWorkflow(id='plan',tenant_id='t_main',section_id='section',timetable_entry_id='entry',status='Published'),
            D.PayrollEmployee(id='employee',tenant_id='t_main',staff_member_id='teacher',employee_code='T1',status='active'),
            D.PayrollSalaryStructure(id='salary',tenant_id='t_main',employee_id='employee',basic_pay=30000,effective_from=datetime(2026,1,1)),
            D.PayrollRun(id='run',tenant_id='t_main',payroll_month='2026-11',run_name='November payroll',status='generated')])
        self.s.commit()

    def tearDown(self):
        self.clock.stop();self.s.close();self.engine.dispose();database_id.reset(self.token)

    def leave(self,identifier,day,kind='Casual',half=False,status='approved'):
        self.s.add(D.LeaveRequest(id=identifier,tenant_id='t_main',staff_id='teacher',from_date=day,to_date=day,kind=kind,half_day=half,status=status));self.s.flush()

    def test_published_schedule_checkins_paid_leave_unpaid_leave_and_holidays(self):
        self.s.add(D.StaffCheckIn(id='present',tenant_id='t_main',staff_id='teacher',on_date=date(2026,11,2)))
        self.s.add(D.AcademicCalendarEntry(id='holiday',tenant_id='t_main',title='Holiday',category='Holiday',campus='Main Campus',status='Published',start_date=date(2026,11,9)))
        self.s.add(D.ClassSession(id='cancelled',tenant_id='t_main',faculty_id='teacher',section_id='section',timetable_entry_id='entry',session_date=date(2026,11,16),status='cancelled'))
        self.leave('paid',date(2026,11,23));self.leave('unpaid',date(2026,11,30),'Unpaid')
        self.s.add(D.ClassSession(id='extra',tenant_id='t_main',faculty_id='teacher',section_id='section',session_date=date(2026,11,3),status='scheduled'))
        self.s.commit()
        result=unpaid_leave(self.s,self.s.get(D.PayrollEmployee,'employee'),self.s.get(D.PayrollRun,'run'),30000)
        self.assertEqual(result['absence_days'],1)
        self.assertEqual(result['unpaid_leave_days'],1)
        self.assertEqual(result['leave_deduction'],2000)
        self.assertEqual(result['paid_days'],28)
        _ensure_payroll_run_entries(self.s,self.s.get(D.PayrollRun,'run'));self.s.flush()
        entry=self.s.query(D.PayrollEntry).one()
        self.assertEqual(entry.net_salary,28000)
        self.assertEqual(leave_snapshot(entry)['absence_days'],1)
        check_leave_current(self.s,entry)
        self.s.add(D.StaffCheckIn(id='later',tenant_id='t_main',staff_id='teacher',on_date=date(2026,11,3)));self.s.flush()
        with self.assertRaises(HTTPException) as err:check_leave_current(self.s,entry)
        self.assertEqual(err.exception.status_code,409)
        _ensure_payroll_run_entries(self.s,self.s.get(D.PayrollRun,'run'));self.s.flush()
        self.assertEqual(entry.net_salary,29000)
        entry.payment_status='paid';self.s.flush()
        self.leave('later-leave',date(2026,11,4),'Unpaid')
        _ensure_payroll_run_entries(self.s,self.s.get(D.PayrollRun,'run'));self.s.flush()
        self.assertEqual(entry.net_salary,29000)

    def test_half_days_overlap_pending_leave_and_no_future_absence(self):
        self.leave('half-paid',date(2026,11,2),half=True)
        self.leave('half-unpaid',date(2026,11,9),'Unpaid',half=True)
        self.leave('overlap-unpaid',date(2026,11,9),'LOP',half=True)
        self.leave('pending',date(2026,11,16),status='pending')
        result=attendance_month(self.s,'t_main','teacher','2026-11',today=date(2026,11,10))
        self.assertEqual(result['absence_days'],1)
        self.assertEqual(result['unpaid_leave_days'],.5)
        self.assertEqual(result['pending_work_days'],3)
        self.s.get(D.TimetablePlanWorkflow,'plan').status='Draft';self.s.flush()
        result=attendance_month(self.s,'t_main','teacher','2026-11')
        self.assertEqual(result['absence_days'],0)

    def test_class_checkin_counts_presence_and_other_tenant_does_not(self):
        self.s.add(D.ClassSession(id='class',tenant_id='t_main',faculty_id='teacher',section_id='section',session_date=date(2026,11,2),checked_in_at=datetime(2026,11,2,9),status='checked_in'))
        self.s.add(D.StaffCheckIn(id='foreign',tenant_id='other',staff_id='teacher',on_date=date(2026,11,9)))
        self.s.flush()
        result=attendance_month(self.s,'t_main','teacher','2026-11')
        self.assertEqual(result['present_work_days'],1)
        self.assertEqual(result['absence_days'],4)

    def test_monthly_timetable_scope_dates_and_materialized_override(self):
        from monthly_timetable_api import monthly_timetable
        admin={'office_n':28,'role':'Super Admin','tenant_id':'t_main','sub':'admin'}
        result=monthly_timetable('2026-11',admin,self.s)
        self.assertEqual(len(result['rows']),5)
        self.assertTrue(all(row['faculty']=='Teacher' for row in result['rows']))
        self.assertEqual(result['rows'][0]['date'],'2026-11-02')
        self.assertEqual(monthly_timetable('2026-12',admin,self.s)['rows'],[])
        self.s.add(D.ClassSession(id='monthly-session',tenant_id='t_main',section_id='section',faculty_id='teacher',timetable_entry_id='entry',session_date=date(2026,11,2),scheduled_start=datetime(2026,11,2,10),scheduled_end=datetime(2026,11,2,11),room='NEW-101',status='cancelled'))
        self.s.flush()
        result=monthly_timetable('2026-11',admin,self.s)
        self.assertEqual(len(result['rows']),5)
        self.assertEqual(result['rows'][0]['room'],'NEW-101')
        self.assertEqual(result['rows'][0]['status'],'cancelled')
        hod={'office_n':10,'tenant_id':'t_main','sub':'hod','scope_ref':'dept','scope_level':'department'}
        with patch('monthly_timetable_api.actor_department_id',return_value='dept'):
            self.assertEqual(len(monthly_timetable('2026-11',hod,self.s)['rows']),5)
        with patch('monthly_timetable_api.actor_department_id',return_value='other'):
            self.assertEqual(monthly_timetable('2026-11',hod,self.s)['rows'],[])
        with self.assertRaises(HTTPException):monthly_timetable('2026-11',dict(admin,office_n=13),self.s)
        self.assertEqual(monthly_timetable('2026-11',dict(admin,tenant_id='other'),self.s)['rows'],[])

    def test_monthly_timetable_pdf_filters_and_permissions(self):
        from monthly_timetable_api import monthly_timetable_pdf
        from pypdf import PdfReader
        from io import BytesIO
        admin={'office_n':28,'role':'Super Admin','tenant_id':'t_main','sub':'admin'}
        response=monthly_timetable_pdf(month='2026-11',ctx=admin,s=self.s)
        self.assertEqual(response.media_type,'application/pdf')
        self.assertTrue(response.body.startswith(b'%PDF-'))
        text=' '.join(page.extract_text() for page in PdfReader(BytesIO(response.body)).pages)
        self.assertIn('Teacher',text)
        self.assertIn('2026-11-02',text)
        self.assertIn('5 classes',text)
        response=monthly_timetable_pdf(month='2026-11',on_date='2026-11-02',faculty_id='teacher',ctx=admin,s=self.s)
        text=' '.join(page.extract_text() for page in PdfReader(BytesIO(response.body)).pages)
        self.assertIn('1 classes',text)
        self.assertNotIn('2026-11-09',text)
        response=monthly_timetable_pdf(month='2026-11',search='no match',ctx=admin,s=self.s)
        self.assertIn('No classes match',PdfReader(BytesIO(response.body)).pages[0].extract_text())
        with self.assertRaises(HTTPException):monthly_timetable_pdf(month='2026-11',on_date='2026-12-01',ctx=admin,s=self.s)
        with self.assertRaises(HTTPException):monthly_timetable_pdf(month='2026-11',ctx=dict(admin,office_n=13),s=self.s)

    def test_admin_marks_entry_scope_persistence_and_review_lock(self):
        from admin_marks_api import options, roster
        from domain_api import enter_marks, EnterMarksIn, exam_assessments
        admin={'office_n':28,'role':'Super Admin','tenant_id':'t_main','sub':'admin'}
        self.s.add(D.Assessment(id='admin-assessment',tenant_id='t_main',section_id='section',name='Midterm',max_marks=20,marks_state='draft',locked=False))
        self.s.add(D.Student(id='admin-student',tenant_id='t_main',name='Student',roll_no='S1',dept_id='dept',status='active'))
        self.s.add(D.Enrollment(id='admin-enrollment',tenant_id='t_main',section_id='section',student_id='admin-student',status='enrolled'))
        self.s.commit()
        self.assertEqual(options(admin,self.s)['sections'][0]['department'],'CSE')
        self.assertEqual(len(exam_assessments('section',admin,self.s)['assessments']),1)
        enter_marks(EnterMarksIn(assessment_id='admin-assessment',marks={'admin-student':17}),admin,self.s)
        self.assertEqual(roster('admin-assessment',admin,self.s)['roster'][0]['score'],17)
        self.s.get(D.Assessment,'admin-assessment').marks_state='submitted';self.s.commit()
        with self.assertRaises(HTTPException) as err:enter_marks(EnterMarksIn(assessment_id='admin-assessment',marks={'admin-student':18}),admin,self.s)
        self.assertEqual(err.exception.status_code,409)
        with self.assertRaises(HTTPException):roster('admin-assessment',dict(admin,tenant_id='other'),self.s)
        with self.assertRaises(HTTPException):options(dict(admin,office_n=13),self.s)

    def test_hr_register_and_daily_self_checkin_are_scoped_and_idempotent(self):
        from staff_attendance_api import register, own_attendance
        from faculty_portal_api import faculty_self_check_in, FacultySelfCheckInIn
        hr={'tenant_id':'t_main','office_n':24,'sub':'hr'}
        self.assertEqual(len(register('2026-11',hr,self.s)['teachers']),1)
        self.assertEqual(register('2026-11',dict(hr,tenant_id='other'),self.s)['teachers'],[])
        with self.assertRaises(HTTPException):register('2026-11',dict(hr,office_n=36),self.s)
        teacher={'tenant_id':'t_main','office_n':13,'sub':'teacher-login'}
        first=faculty_self_check_in(FacultySelfCheckInIn(),teacher,self.s)
        second=faculty_self_check_in(FacultySelfCheckInIn(),teacher,self.s)
        self.assertEqual(first,second)
        self.assertEqual(self.s.query(D.StaffCheckIn).count(),1)
        self.assertEqual(own_attendance('2026-11',teacher,self.s)['name'],'Teacher')
        with self.assertRaises(HTTPException):own_attendance('2026-11',dict(teacher,tenant_id='other'),self.s)

    def test_student_portal_only_counts_finalized_marks_and_weights_sessions(self):
        self.s.add_all([D.Student(id='student',tenant_id='t_main',name='Student',roll_no='S1',user_id='student-login',dept_id='dept',semester=1,status='active'),
            D.Course(id='other-course',tenant_id='t_main',dept_id='dept',title='Other',code='C2',semester=1),
            D.Section(id='other-section',tenant_id='t_main',dept_id='dept',course_id='other-course',section_code='A'),
            D.Enrollment(id='enroll1',tenant_id='t_main',student_id='student',section_id='section',status='enrolled'),
            D.Enrollment(id='enroll2',tenant_id='t_main',student_id='student',section_id='other-section',status='enrolled')])
        for index,present in enumerate([True,True,False,True]):
            section='section' if index<3 else 'other-section'
            self.s.add(D.ClassSession(id=f'session{index}',tenant_id='t_main',section_id=section,faculty_id='teacher',session_date=date(2026,11,index+1),status='attendance_finalized',finalized_at=datetime(2026,11,index+1,10)))
            self.s.add(D.AttendanceRecord(id=f'mark{index}',tenant_id='t_main',student_id='student',section_id=section,class_session_id=f'session{index}',on_date=date(2026,11,index+1),present=present,status='present' if present else 'absent',finalized_at=datetime(2026,11,index+1,10)))
        self.s.add(D.ClassSession(id='draft',tenant_id='t_main',faculty_id='teacher',section_id='section',session_date=date(2026,11,5),status='checked_in'))
        self.s.add(D.AttendanceRecord(id='draft-mark',tenant_id='t_main',student_id='student',section_id='section',class_session_id='draft',on_date=date(2026,11,5),present=True,status='present'))
        self.s.commit()
        student=self.s.get(D.Student,'student')
        self.assertEqual(_student_attendance_pct(self.s,student),75)
        self.assertEqual(_student_attendance_pct(self.s,student,'section'),67)
        payload=student_attendance({'sub':'student-login','tenant_id':'t_main','office_n':36},self.s)
        self.assertEqual(sum(course['total'] for course in payload['courses']),4)
        self.assertEqual(len(payload['records']),4)
        self.s.get(D.ClassSession,'draft').status='attendance_finalized'
        self.s.get(D.AttendanceRecord,'draft-mark').finalized_at=datetime(2026,11,5,10);self.s.flush()
        self.assertEqual(_student_attendance_pct(self.s,student),80)
        self.s.get(D.AttendanceRecord,'mark2').present=True;self.s.flush()
        self.assertEqual(_student_attendance_pct(self.s,student),100)


if __name__=='__main__':unittest.main()
