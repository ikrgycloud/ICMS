"""Institute-scoped Super Admin marks navigation and roster."""
from fastapi import APIRouter, Depends, HTTPException
from core import auth, db
from domain_api import is_operational_superadmin
import domain_models as D
router=APIRouter(prefix='/api/exams/admin-marks',tags=['Super Admin marks'])


def require_admin(ctx):
    if not is_operational_superadmin(ctx):
        raise HTTPException(403,'Open an institute as Super Admin to manage marks')


@router.get('')
def options(ctx=Depends(auth),s=Depends(db)):
    require_admin(ctx)
    tenant=ctx['tenant_id']
    courses={row.id:row for row in s.query(D.Course).filter_by(tenant_id=tenant).all()}
    offerings={row.id:row for row in s.query(D.CourseOffering).filter_by(tenant_id=tenant).all()}
    departments={row.id:row for row in s.query(D.Department).filter_by(tenant_id=tenant).all()}
    rows=[]
    for section in s.query(D.Section).filter_by(tenant_id=tenant).all():
        course=courses.get(section.course_id);offering=offerings.get(section.offering_id);department=departments.get(section.dept_id)
        rows.append({'id':section.id,'course_code':course.code if course else '', 'title':course.title if course else '', 'course_semester':offering.semester if offering else course.semester if course else None,
            'academic_year':offering.academic_year if offering else '', 'term':section.term or (offering.term if offering else ''),'section':section.section_code,
            'department_id':section.dept_id,'department':department.name if department else '',
            'enrolled':s.query(D.Enrollment).filter_by(tenant_id=tenant,section_id=section.id,status='enrolled').count()})
    return {'sections':rows}


@router.get('/{assessment_id}')
def roster(assessment_id:str,ctx=Depends(auth),s=Depends(db)):
    require_admin(ctx)
    tenant=ctx['tenant_id']
    assessment=s.query(D.Assessment).filter_by(id=assessment_id,tenant_id=tenant).first()
    if not assessment:raise HTTPException(404,'Assessment not found in this institute')
    section=s.query(D.Section).filter_by(id=assessment.section_id,tenant_id=tenant).first()
    if not section:raise HTTPException(404,'Section not found')
    marks={row.student_id:row.score for row in s.query(D.Mark).filter_by(tenant_id=tenant,assessment_id=assessment.id).all()}
    students=s.query(D.Student).join(D.Enrollment,D.Enrollment.student_id==D.Student.id).filter(D.Student.tenant_id==tenant,D.Enrollment.tenant_id==tenant,D.Enrollment.section_id==section.id,D.Enrollment.status=='enrolled').order_by(D.Student.roll_no).all()
    return {'assessment_id':assessment.id,'max_marks':assessment.max_marks,'marks_state':assessment.marks_state or 'draft','locked':assessment.locked,
        'roster':[{'student_id':row.id,'roll_no':row.roll_no,'name':row.name,'score':marks.get(row.id)} for row in students]}
