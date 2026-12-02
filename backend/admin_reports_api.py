"""Institute Super Admin downloadable report catalogue."""
import csv
from io import BytesIO, StringIO
from datetime import date, datetime
from decimal import Decimal
from xml.sax.saxutils import escape
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from core import auth, db
from domain_api import is_operational_superadmin
from excel_workbook import workbook
import domain_models as D
router=APIRouter(prefix='/api/admin-reports',tags=['Super Admin reports'])
REPORTS={
 'students':('Student report',D.Student,['roll_no','name','email','dept_id','program_id','batch','semester','section','status','cgpa']),
 'employees':('Employee report',D.StaffMember,['emp_id','name','email','phone','designation','office_n','dept_id','campus','status','date_joined']),
 'invoices':('Financial - fee invoices',D.FeeInvoice,['id','invoice_number','student_id','term','amount','paid','status','issued_at']),
 'payments':('Financial - fee payments',D.Payment,['id','invoice_id','student_id','amount','method','status','at','reference']),
 'payroll':('Financial - employee payroll',D.PayrollEntry,['id','run_id','employee_id','gross_salary','total_deductions','net_salary','payment_status','paid_days','leave_days']),
 'vendors':('Financial - vendor payments',D.VendorPayment,['id','vendor_name','invoice_ref','amount','status','created_at','paid_at']),
 'budgets':('Economic - budget allocation and utilisation',D.BudgetLine,['id','campus','category','allocated','spent','reserved','committed','fiscal_year']),
 'attendance':('Student attendance report',D.AttendanceRecord,['student_id','section_id','on_date','status','present','marked_by','finalized_at']),
 'marks':('Student marks report',D.Mark,['assessment_id','student_id','score','status']),
 'leave':('Employee leave report',D.LeaveRequest,['staff_id','staff_name','kind','from_date','to_date','half_day','status']),
 'buildings':('Campus buildings report',D.CampusBuilding,['id','campus_id','code','name','floors']),
 'rooms':('Campus room allocation report',D.CampusBuildingRoom,['id','building_id','number','floor','kind','capacity','department_id']),
}


def require_admin(ctx):
 if not is_operational_superadmin(ctx):raise HTTPException(403,'Open an institute as Super Admin to download reports')


def report_data(key,ctx,s):
 require_admin(ctx)
 tenant=ctx['tenant_id']
 if key=='economic':
  invoices=s.query(D.FeeInvoice).filter_by(tenant_id=tenant).all()
  payroll=s.query(D.PayrollEntry).filter_by(tenant_id=tenant).all()
  vendors=s.query(D.VendorPayment).filter_by(tenant_id=tenant).all()
  budgets=s.query(D.BudgetLine).filter_by(tenant_id=tenant).all()
  billed=sum(float(r.amount or 0) for r in invoices);collected=sum(float(r.paid or 0) for r in invoices)
  wages=sum(float(r.net_salary or 0) for r in payroll if r.payment_status=='paid');vendor_paid=sum(float(r.amount or 0) for r in vendors if r.status=='paid')
  return 'Economic summary',['Metric','Amount (INR)'],[['Fee invoices billed',billed],['Fees collected (invoice ledger)',collected],['Outstanding fees',sum(max(0,float(r.amount or 0)-float(r.paid or 0)) for r in invoices)],['Payroll payable (all saved runs)',sum(float(r.net_salary or 0) for r in payroll)],['Payroll paid',wages],['Vendor payments paid',vendor_paid],['Recorded collections less payroll/vendor payments',collected-wages-vendor_paid],['Budget allocated',sum(float(r.allocated or 0) for r in budgets)],['Budget spent',sum(float(r.spent or 0) for r in budgets)]]
 if key not in REPORTS:raise HTTPException(404,'Report not found')
 title,model,fields=REPORTS[key]
 fields=[name for name in fields if hasattr(model,name)]
 records=s.query(model).filter_by(tenant_id=tenant).order_by(model.id).all()
 return title,[name.replace('_',' ').title() for name in fields],[[getattr(row,name) for name in fields] for row in records]


@router.get('')
def catalog(ctx=Depends(auth),s=Depends(db)):
 require_admin(ctx)
 return {'reports':[{'key':key,'title':value[0],'rows':s.query(value[1]).filter_by(tenant_id=ctx['tenant_id']).count()} for key,value in REPORTS.items()]+[{'key':'economic','title':'Economic summary','rows':9}],
  'note':'Reports cover saved records in the selected institute. Economic summary is a management summary of recorded fees, payroll, vendor payments and budgets; it is not an audited profit-and-loss statement.'}


def value(item):
 if item is None:return ''
 if isinstance(item,(datetime,date)):return item.isoformat()
 if isinstance(item,Decimal):return float(item)
 return item


@router.get('/unpaid-fees')
def unpaid_fees(academic_year: str = '', department_id: str = '', program_id: str = '', section: str = '', ctx=Depends(auth), s=Depends(db)):
 require_admin(ctx)
 tenant=ctx['tenant_id']
 students={row.id:row for row in s.query(D.Student).filter_by(tenant_id=tenant).all()}
 departments={row.id:row.name for row in s.query(D.Department).filter_by(tenant_id=tenant).all()}
 programs={row.id:row for row in s.query(D.Program).filter_by(tenant_id=tenant).all()}
 years={row.id:row.name for row in s.query(D.AcademicYear).filter_by(tenant_id=tenant).all()}
 structures={row.id:row for row in s.query(D.FeeStructure).filter_by(tenant_id=tenant).all()}
 memberships={}
 for member,group in s.query(D.StudentSectionMember,D.StudentSection).join(D.StudentSection,D.StudentSection.id==D.StudentSectionMember.student_section_id).filter(D.StudentSectionMember.tenant_id==tenant,D.StudentSection.tenant_id==tenant).all():
  memberships.setdefault(member.student_id,[]).append(group)
 rows=[];available_years=set(years.values())
 for invoice in s.query(D.FeeInvoice).filter_by(tenant_id=tenant).all():
  student=students.get(invoice.student_id)
  if not student:continue
  structure=structures.get(invoice.fee_structure_id)
  year=years.get(invoice.academic_year_id,invoice.academic_year_id or '') or (years.get(structure.academic_year_id,structure.academic_year or '') if structure else '')
  if not year:
   import re
   match=re.search(r'[0-9]{4}-[0-9]{2}',invoice.term or '')
   year=match.group() if match else 'Unspecified'
  available_years.add(year)
  if academic_year and year!=academic_year:continue
  if department_id and student.dept_id!=department_id:continue
  pid=structure.program_id if structure and structure.program_id else student.program_id
  if program_id and pid!=program_id:continue
  groups=[g for g in memberships.get(student.id,[]) if g.academic_year==year and (not pid or g.program_id==pid)]
  sections=sorted({g.code for g in groups}) or ([student.section] if student.section else [])
  if section and section not in sections:continue
  billed=float(invoice.amount or 0);paid=float(invoice.paid or 0);balance=round(max(0,billed-paid),2)
  if balance<=0 or (invoice.status or '').lower() in {'waived','cancelled','canceled','void'}:continue
  program=programs.get(pid)
  rows.append({'student_id':student.id,'roll_no':student.roll_no,'name':student.name,'academic_year':year,'department':departments.get(student.dept_id,''),'program':program.name if program else '', 'section':', '.join(sections),'invoice':invoice.invoice_number or invoice.id,'due_date':invoice.due_date.isoformat() if invoice.due_date else '', 'billed':billed,'paid':paid,'balance':balance,'status':'Not paid' if paid<=0 else 'Partially paid'})
 rows.sort(key=lambda row:(row['academic_year'],row['department'],row['program'],row['section'],row['roll_no'] or ''))
 return {'rows':rows,'summary':{'students':len({r['student_id'] for r in rows}),'invoices':len(rows),'balance':round(sum(r['balance'] for r in rows),2)},
  'filters':{'academic_years':sorted(available_years,reverse=True),'departments':[{'id':key,'name':name} for key,name in sorted(departments.items())], 'programs':[{'id':key,'name':row.name,'department_id':row.dept_id} for key,row in programs.items()], 'sections':sorted({g.code for groups in memberships.values() for g in groups if (not academic_year or g.academic_year==academic_year) and (not department_id or g.dept_id==department_id) and (not program_id or g.program_id==program_id)} | {row.section for row in students.values() if row.section and (not department_id or row.dept_id==department_id) and (not program_id or row.program_id==program_id)})},
  'note':'Balances use saved fee invoices and their payment ledger. Includes unpaid and partially paid invoices. Students with no invoice are not classified as fee defaulters. Section uses matching academic-year cohort membership when available, otherwise the current student section.'}


@router.get('/{key}/download')
def download_report(key:str,format:str='pdf',ctx=Depends(auth),s=Depends(db),academic_year: str = '',department_id: str = '',program_id: str = '',section: str = ''):
 if key=='unpaid-fees':
  payload=unpaid_fees(academic_year,department_id,program_id,section,ctx,s)
  title='Unpaid student fees - '+(' / '.join(v for v in [academic_year,department_id,program_id,section] if v) or 'All academic groups')
  keys=['roll_no','name','academic_year','department','program','section','invoice','due_date','billed','paid','balance','status']
  headers=[k.replace('_',' ').title() for k in keys];rows=[[r[k] for k in keys] for r in payload['rows']]
 else:
  title,headers,rows=report_data(key,ctx,s)
 rows=[[value(item) for item in row] for row in rows]
 filename='ICMS-'+key+'-report'
 if format=='xlsx':return Response(workbook({'Report':[headers]+rows,'Report info':[['Report',title],['Scope','Selected institute; all saved records'],['Note','Economic totals reflect recorded activity and are not audited accounts.']]}),media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',headers={'Content-Disposition':f'attachment; filename="{filename}.xlsx"'})
 if format=='csv':
  output=StringIO();writer=csv.writer(output);writer.writerow(headers)
  for row in rows:writer.writerow([("'"+item if isinstance(item,str) and item.startswith(('=','+','-','@')) else item) for item in row])
  return Response('\ufeff'+output.getvalue(),media_type='text/csv',headers={'Content-Disposition':f'attachment; filename="{filename}.csv"'})
 if format!='pdf':raise HTTPException(422,'Choose PDF, XLSX or CSV')
 from reportlab.lib.pagesizes import A4,landscape
 from reportlab.lib import colors
 from reportlab.lib.styles import getSampleStyleSheet
 from reportlab.platypus import SimpleDocTemplate,Paragraph,Spacer,LongTable,TableStyle
 output=BytesIO();styles=getSampleStyleSheet();style=styles['Normal'].clone('ReportCell');style.fontSize=7;style.leading=9
 cell=lambda item:Paragraph(escape(str(item)),style)
 content=[Paragraph(escape(title),styles['Title']),Paragraph('Selected institute · all saved records · '+str(len(rows))+' rows',styles['Normal']),Spacer(1,12)]
 if rows:
  table=LongTable([[cell(item) for item in headers]]+[[cell(item) for item in row] for row in rows],repeatRows=1,colWidths=[790/len(headers)]*len(headers))
  table.setStyle(TableStyle([('BACKGROUND',(0,0),(-1,0),colors.HexColor('#e8eef5')),('GRID',(0,0),(-1,-1),.3,colors.lightgrey),('VALIGN',(0,0),(-1,-1),'TOP')]))
  content.append(table)
 else:content.append(Paragraph('No records available.',styles['Normal']))
 if key=='economic':content.append(Paragraph('Management summary only. These recorded balances are not an audited profit-and-loss statement.',styles['Normal']))
 def footer(canvas,doc):
  canvas.saveState();canvas.setFont('Helvetica',8);canvas.drawRightString(817,15,f'ICMS · Page {doc.page}');canvas.restoreState()
 SimpleDocTemplate(output,pagesize=landscape(A4),leftMargin=24,rightMargin=24,topMargin=25,bottomMargin=30).build(content,onFirstPage=footer,onLaterPages=footer)
 return Response(output.getvalue(),media_type='application/pdf',headers={'Content-Disposition':f'attachment; filename="{filename}.pdf"'})
