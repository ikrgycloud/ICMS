"""Phase 1 admissions API: compatibility read/decision endpoints plus actions."""
import base64
import binascii
import json
import os
from email_notifications import send_message
import io
from pathlib import Path
from email.message import EmailMessage
from datetime import date, datetime

from fastapi import APIRouter, Depends, HTTPException, Header, Query
from fastapi.responses import Response, StreamingResponse
from sqlalchemy import desc
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from admissions_schemas import (AdmissionActionIn, LegacyAdmissionDecisionIn, CycleIn, CycleProgramIn,
                                ApplicantStartIn, ApplicantLookupIn, ApplicantProfileIn, JoiningPreferencesIn, PreferenceIn, PreferenceOrderIn,
                                DocumentIn, ApplicantSubmitIn, FinalClassAllocationIn)
from admissions_schemas import (EligibilityRuleIn, QuotaIn, EligibilityEvaluateIn, AssessmentIn,
    CounsellingSessionIn, CounsellingIn, SeatPoolIn, AllocationIn, OfferActionIn, FeeResolutionIn,
    ApplicantInvoiceIn, ApplicantPaymentIn, PaymentVerificationIn, FinalAdmissionIn, ConvertApplicantIn)
from admissions_eligibility_service import evaluate_application, SUPPORTED_RULE_TYPES, SUPPORTED_OPERATORS
from admissions_service import legacy_decision, transition_application
from admissions_phase4_service import advance_eligible, record_assessment, calculate_merit, allocate, recommend_offer, issue_offer, release_allocation, expire_offers
from admissions_phase5_service import (resolve_fees, issue_applicant_invoice, record_applicant_payment,
    verify_payment, clear_finance, request_final_approval, complete_final_approval, checklist, convert_to_student,
    provision_student_after_offer_acceptance, sync_admission_service_requests)
from admissions_phase2_service import (application_for_token, application_payload, assert_editable,
    assert_version, create_access_token, cycle_program_or_404, now_utc, parse_datetime,
    save_application, submit_application, cycle_is_open, document_completeness)
from admission_storage import document_storage
from domain_api import gate, require, is_operational_superadmin
from capabilities import MODULE_ACTIONS, action_allowed_for_office
from core import auth, db, uid, write_audit
from database import office, TENANT
from matrices import rbac_for
from models import WorkflowInstance, User, Approval, Person
import domain_models as D

router = APIRouter(prefix="/api", tags=["admissions"])


def _send_application_receipt(email, name, application_no):
    """Send a best-effort acknowledgement without blocking application creation."""
    host = os.getenv("SMTP_HOST", "").strip()
    if not host or not email:
        return False
    message = EmailMessage()
    message["From"] = os.getenv("SMTP_FROM", "admissions@example.edu")
    message["To"] = email
    message["Subject"] = f"ICMS application created - {application_no}"
    message.set_content(
        f"Hello {name},\n\nYour ICMS admission application has been created.\n\n"
        f"Application number: {application_no}\nPersonal email: {email}\n\n"
        "Save these details. You can use the application number and this email to check your application status."
    )
    return send_message(message)


def _send_offer_acceptance_receipt(email, name, offer_no, programme, campus):
    """Confirm a seat reservation after an applicant accepts an issued offer."""
    host = os.getenv("SMTP_HOST", "").strip()
    if not host or not email:
        return False
    message = EmailMessage()
    message["From"] = os.getenv("SMTP_FROM", "admissions@example.edu")
    message["To"] = email
    message["Subject"] = f"ICMS offer accepted - seat reserved ({offer_no})"
    message.set_content(
        f"Hello {name},\n\nYou accepted admission offer {offer_no}.\n\n"
        f"Programme: {programme}\nCampus: {campus}\n\n"
        "Your seat is reserved. Your student account, roll number, and admission-fee invoice are being created now. "
        "Submit hostel and transport preferences in the Applicant Portal if needed."
    )
    return send_message(message)


def _send_offer_issued_receipt(email, name, offer_no, programme, campus, expires_at):
    host = os.getenv("SMTP_HOST", "").strip()
    if not host or not email:
        return False
    message = EmailMessage()
    message["From"] = os.getenv("SMTP_FROM", "admissions@example.edu")
    message["To"] = email
    message["Subject"] = f"ICMS admission offer - {offer_no}"
    message.set_content(
        f"Hello {name},\n\nAn ICMS admission offer has been issued for you.\n\n"
        f"Offer number: {offer_no}\nProgramme: {programme}\nCampus: {campus}\n"
        f"Accept or decline by: {expires_at.strftime('%d %b %Y, %I:%M %p')}\n\n"
        f"Open the Applicant Portal to respond: {os.getenv('APPLICANT_PORTAL_URL', 'http://localhost:8080/?portal=applicant')}\n\n"
        "Sign in with your application number and personal email."
    )
    return send_message(message)


def _can(ctx, action):
    if is_operational_superadmin(ctx):
        return True
    if not action_allowed_for_office("admissions", action, ctx["office_n"]):
        return False
    verb = MODULE_ACTIONS["admissions"].get(action)
    if not verb:
        return False
    return rbac_for(ctx["office_n"], office(ctx["office_n"])["level"], verb) != "Not Allowed"


def _application_payload(application):
    return {
        "id": application.id, "name": application.applicant_name, "email": application.email,
        "program": application.program_name, "program_id": application.selected_program_id, "score": application.score,
        "cycle_id": application.cycle_id, "campus": application.campus,
        "status": application.status,  # original frontend/API contract
        "current_status": application.current_status, "status_version": application.status_version,
    }


def _staff(s, ctx, action):
    if not _can(ctx, action):
        raise HTTPException(403, "Not authorized for this admissions action")
    require(gate(s, ctx, "admissions", action)[0])


def _token_application(s, application_id, token):
    return application_for_token(s, token, application_id)


def _assert_application_scope(application, ctx):
    actor_campus = ctx.get("scope_ref", "")
    if (ctx.get("scope_level") == "campus" and actor_campus
            and not actor_campus.startswith("scope_") and application.campus != actor_campus):
        raise HTTPException(403, "Application is outside your authorized campus")


def _validate_rule_body(s, body, tenant_id):
    cycle = s.get(D.AdmissionCycle, body.cycle_id)
    if not cycle or cycle.tenant_id != tenant_id:
        raise HTTPException(404, "Cycle not found")
    if body.program_id:
        program = s.get(D.Program, body.program_id)
        if not program or program.tenant_id != tenant_id:
            raise HTTPException(422, "Programme is outside this tenant")
        if not s.query(D.AdmissionCycleProgram).filter_by(tenant_id=tenant_id, cycle_id=cycle.id,
                                                           program_id=program.id, active=True).first():
            raise HTTPException(422, "Programme is not active for this cycle")
    criteria = body.criteria or {}
    rule_type = str(criteria.get("rule_type") or body.rule_key or "").upper()
    if rule_type not in SUPPORTED_RULE_TYPES:
        raise HTTPException(422, "Unsupported eligibility rule type")
    if rule_type == "REQUIRED_DOCUMENT":
        if not (criteria.get("document_type") or criteria.get("value")):
            raise HTTPException(422, "A required document type is needed")
    else:
        if not criteria.get("field") or "value" not in criteria:
            raise HTTPException(422, "A field and configured value are required")
        if criteria.get("operator", "==") not in SUPPORTED_OPERATORS:
            raise HTTPException(422, "Unsupported eligibility operator")
    if body.quota_code and not s.query(D.AdmissionQuota).filter_by(tenant_id=tenant_id,
            cycle_id=body.cycle_id, code=body.quota_code).first():
        raise HTTPException(422, "Quota is not configured for this cycle")
    return cycle


def _validate_quota_body(s, body, tenant_id):
    cycle = s.get(D.AdmissionCycle, body.cycle_id)
    if not cycle or cycle.tenant_id != tenant_id:
        raise HTTPException(404, "Cycle not found")
    if body.program_id:
        program = s.get(D.Program, body.program_id)
        if not program or program.tenant_id != tenant_id:
            raise HTTPException(422, "Programme is outside this tenant")
        if not s.query(D.AdmissionCycleProgram).filter_by(tenant_id=tenant_id, cycle_id=cycle.id,
                                                           program_id=program.id, active=True).first():
            raise HTTPException(422, "Programme is not active for this cycle")
    if not body.code.strip() or not body.name.strip():
        raise HTTPException(422, "Quota code and name are required")
    return cycle


def _sync_required_document_requirement(s, tenant_id, cycle_id, program_id, quota_code, rule_key, criteria, active):
    """Make document eligibility rules visible to applicants as upload requirements."""
    rule_type = str((criteria or {}).get("rule_type") or rule_key or "").upper()
    document_type = str((criteria or {}).get("document_type") or (criteria or {}).get("value") or "").strip()
    if rule_type != "REQUIRED_DOCUMENT" or not document_type or not active:
        return False
    query = s.query(D.AdmissionDocumentRequirement).filter_by(
        tenant_id=tenant_id, cycle_id=cycle_id, document_type=document_type, active=True,
    )
    # A cycle-wide requirement already covers every programme in that cycle.
    existing = query.all()
    if any(row.program_id in (None, "", program_id) for row in existing):
        return False
    s.add(D.AdmissionDocumentRequirement(
        id=uid(), tenant_id=tenant_id, cycle_id=cycle_id, program_id=program_id or None,
        document_type=document_type, mandatory=not bool(quota_code),
        allowed_mime_types="application/pdf,image/jpeg,image/png", max_size_bytes=10 * 1024 * 1024,
        active=True,
    ))
    return True


@router.get("/admissions/cycles")
def list_cycles(ctx=Depends(auth), s=Depends(db)):
    _staff(s, ctx, "view_cycle")
    rows = s.query(D.AdmissionCycle).filter(D.AdmissionCycle.tenant_id == ctx["tenant_id"]).all()
    return {"cycles": [{"id": row.id, "code": row.code, "name": row.name,
            "academic_year": row.academic_year, "campus": row.campus, "status": row.status,
            "application_open_date": row.opens_at.isoformat() if row.opens_at else None,
            "application_close_date": row.closes_at.isoformat() if row.closes_at else None,
            "configuration": json.loads(row.configuration_json or "{}") } for row in rows]}


@router.get("/admissions/programmes")
def list_admission_programmes(ctx=Depends(auth), s=Depends(db)):
    """Existing programme master records for authorised cycle configuration."""
    _staff(s, ctx, "view_cycle")
    rows = s.query(D.Program).filter(D.Program.tenant_id == ctx["tenant_id"]).order_by(D.Program.name).all()
    return {"programmes": [{"id": row.id, "code": row.code, "name": row.name,
                               "level": row.level, "department_id": row.dept_id} for row in rows]}


@router.get("/admissions/program-intake")
def admission_program_intake(ctx=Depends(auth), s=Depends(db)):
    _staff(s, ctx, "view_cycle")
    rows = (s.query(D.AdmissionCycleProgram)
            .filter_by(tenant_id=ctx["tenant_id"])
            .order_by(D.AdmissionCycleProgram.cycle_id, D.AdmissionCycleProgram.program_id,
                      D.AdmissionCycleProgram.campus)
            .all())
    out = []
    for row in rows:
        cycle = s.get(D.AdmissionCycle, row.cycle_id)
        program = s.get(D.Program, row.program_id)
        dept = s.get(D.Department, program.dept_id) if program else None
        # IDs are supplied with display labels so UI consumers can match a
        # binding to its cycle without relying on a potentially reused name.
        out.append({"id": row.id, "cycle_id": row.cycle_id, "program_id": row.program_id,
                    "cycle": cycle.name if cycle else "", "academic_year": cycle.academic_year if cycle else "",
                    "program": program.name if program else "", "department": dept.name if dept else "",
                    "campus": row.campus, "intake": row.intake, "active": row.active,
                    "application_fee": row.application_fee, "admission_fee": row.admission_fee,
                    "assessment_mode": row.assessment_mode,
                    "settings": json.loads(row.settings_json or "{}")})
    return {"program_intake":out}


@router.get("/admissions/document-status")
def admission_document_status(ctx=Depends(auth), s=Depends(db)):
    _staff(s,ctx,"view_application");out=[]
    for app in s.query(D.Application).filter_by(tenant_id=ctx["tenant_id"]).all():
        _assert_application_scope(app,ctx);docs=s.query(D.ApplicationDocument).filter_by(application_id=app.id).all();complete=document_completeness(s,app);verified=sum(1 for doc in docs if doc.verification_status=="verified");pending=sum(1 for doc in docs if doc.verification_status in {"pending","uploaded"});officers=[]
        for doc in docs:
            user=s.get(User,doc.verified_by_user_id) if doc.verified_by_user_id else None
            if user: officers.append(user.username)
        out.append({"id":app.id,"application_no":app.application_no,"applicant_name":app.applicant_name,"status":app.current_status,"required":complete.get("required",0),"verified":verified,"pending":pending,"correction_required":app.current_status=="CORRECTION_REQUIRED","verification_status":"verified" if complete.get("required",0) and verified>=complete.get("required",0) else "pending","officers":sorted(set(officers))})
    return {"documents":out}


@router.get("/admissions/phase5-status")
def admission_phase5_status(ctx=Depends(auth), s=Depends(db)):
    _staff(s,ctx,"view_assessment");out=[]
    states={"OFFER_ACCEPTED","FEE_RESOLUTION_PENDING","INVOICE_ISSUED","PAYMENT_PENDING","PAYMENT_RECORDED","ACCOUNTS_VERIFIED","FINANCE_CLEARED","FINAL_APPROVAL_PENDING","FINAL_APPROVED","READY_TO_ADMIT","ENROLLED"}
    for app in s.query(D.Application).filter(D.Application.tenant_id==ctx["tenant_id"],D.Application.current_status.in_(states)).all():
        _assert_application_scope(app,ctx);invoice=s.query(D.FeeInvoice).filter_by(application_id=app.id,invoice_type="admission_fee").first();challan=s.query(D.AdmissionChallan).filter_by(invoice_id=invoice.id).first() if invoice else None;clearance=s.query(D.AdmissionFinanceClearance).filter_by(application_id=app.id).first();conversion=s.query(D.AdmissionConversion).filter_by(application_id=app.id).first();program=s.get(D.Program,app.selected_program_id);checks=checklist(s,ctx,app.id)
        payment=s.query(D.Payment).filter_by(invoice_id=invoice.id).order_by(D.Payment.at.desc()).first() if invoice else None
        out.append({"id":app.id,"application_no":app.application_no,"applicant_name":app.applicant_name,"program":program.name if program else app.program_name,"campus":app.campus,"status":app.current_status,"status_version":app.status_version,"invoice_id":invoice.id if invoice else None,"invoice_amount":invoice.amount if invoice else 0,"paid":invoice.paid if invoice else 0,"balance":(invoice.amount-invoice.paid) if invoice else 0,"invoice_status":invoice.status if invoice else "","challan_id":challan.id if challan else None,"challan_no":challan.challan_no if challan else "","challan_status":challan.status if challan else "","payment_id":payment.id if payment else None,"payment_reference":payment.reference if payment else "","payment_status":payment.status if payment else "","accounts_status":clearance.accounts_status if clearance else "PENDING","finance_status":clearance.finance_status if clearance else "PENDING","total_payable":clearance.total_payable if clearance else 0,"total_paid":clearance.total_paid if clearance else 0,"total_waived":clearance.total_waived if clearance else 0,"cleared_at":clearance.cleared_at.isoformat() if clearance and clearance.cleared_at else None,"checklist":checks,"conversion_status":conversion.status if conversion else "PENDING","student_identifier":conversion.student_identifier if conversion else "","converted_at":conversion.converted_at.isoformat() if conversion and conversion.converted_at else None})
    return {"applications":out}


@router.get("/admissions/final-approvals")
def admission_final_approvals(ctx=Depends(auth), s=Depends(db)):
    """Read-only final-admission queue backed by the shared workflow engine."""
    _staff(s, ctx, "view_assessment")
    rows = (s.query(D.AdmissionWorkflowLink)
            .filter_by(tenant_id=ctx["tenant_id"], purpose="final_admission")
            .all())
    out = []
    for link in rows:
        app = s.get(D.Application, link.application_id)
        workflow = s.get(WorkflowInstance, link.workflow_id)
        if not app or not workflow:
            continue
        _assert_application_scope(app, ctx)
        approvals = (s.query(Approval).filter_by(workflow_id=workflow.id)
                     .order_by(Approval.created_at).all())
        out.append({
            "application_id": app.id, "application_no": app.application_no,
            "applicant_name": app.applicant_name, "program": app.program_name,
            "application_status": app.current_status, "workflow_id": workflow.id,
            "workflow_state": workflow.state, "workflow_title": workflow.title,
            "link_status": link.status,
            "approval_count": len(approvals),
            "latest_decision": approvals[-1].decision if approvals else None,
        })
    return {"final_approvals": out}


@router.get("/admissions/director-monitoring")
def admission_director_monitoring(ctx=Depends(auth), s=Depends(db)):
    """Read-only aggregates for the Director's admissions monitoring views."""
    _staff(s, ctx, "view_assessment")
    applications = []
    for app in s.query(D.Application).filter_by(tenant_id=ctx["tenant_id"]).all():
        _assert_application_scope(app, ctx)
        applications.append(app)
    application_ids = [app.id for app in applications]
    counselling = s.query(D.ApplicationCounselling).filter(D.ApplicationCounselling.tenant_id == ctx["tenant_id"]).all()
    pools = []
    for pool in s.query(D.AdmissionSeatPool).filter_by(tenant_id=ctx["tenant_id"]).all():
        active = s.query(D.AdmissionSeatAllocation).filter(D.AdmissionSeatAllocation.seat_pool_id == pool.id, D.AdmissionSeatAllocation.status.in_(["RESERVED", "ALLOCATED"])).count()
        waiting = s.query(D.AdmissionSeatAllocation).filter_by(seat_pool_id=pool.id, status="WAITLISTED").count()
        program = s.get(D.Program, pool.program_id); quota = s.get(D.AdmissionQuota, pool.quota_id) if pool.quota_id else None
        pools.append({"id": pool.id, "program": program.name if program else pool.program_id, "campus": pool.campus, "quota": quota.name if quota else "General", "capacity": pool.capacity, "active": active, "available": max(0, pool.capacity - active), "waitlisted": waiting})
    offers = s.query(D.AdmissionOffer).filter(D.AdmissionOffer.tenant_id == ctx["tenant_id"], D.AdmissionOffer.application_id.in_(application_ids)).all() if application_ids else []
    return {"counselling": [{"application_id": row.application_id, "attendance_status": row.attendance_status, "outcome": row.outcome, "recommended_program_id": row.recommended_program_id} for row in counselling if row.application_id in application_ids], "seat_pools": pools, "offers": [{"application_id": row.application_id, "status": row.status} for row in offers]}


@router.post("/admissions/cycles")
def create_cycle(body: CycleIn, ctx=Depends(auth), s=Depends(db)):
    _staff(s, ctx, "manage_cycle")
    state = body.status.upper()
    if state not in {"DRAFT", "PENDING_APPROVAL", "APPROVED", "PUBLISHED", "CLOSED"}:
        raise HTTPException(422, "Invalid admission cycle status")
    row = D.AdmissionCycle(id=uid(), tenant_id=ctx["tenant_id"], code=f"ADM-{uid().upper()}",
        name=body.name.strip(), academic_year=body.academic_year.strip(), campus=body.campus.strip(),
        opens_at=parse_datetime(body.application_open_date), closes_at=parse_datetime(body.application_close_date),
        status=state, configuration_json=json.dumps(body.configuration))
    s.add(row); s.commit()
    write_audit(s, ctx["sub"], ctx["sub"], ctx["office_n"], "admission.cycle.create", f"admission_cycle:{row.id}", "", state, row.name)
    return {"id": row.id, "code": row.code, "status": row.status}


@router.put("/admissions/cycles/{cycle_id}")
def update_cycle(cycle_id: str, body: CycleIn, ctx=Depends(auth), s=Depends(db)):
    _staff(s, ctx, "manage_cycle")
    row = s.get(D.AdmissionCycle, cycle_id)
    if not row or row.tenant_id != ctx["tenant_id"]: raise HTTPException(404, "Admission cycle not found")
    previous = row.status
    row.name, row.academic_year, row.campus = body.name.strip(), body.academic_year.strip(), body.campus.strip()
    row.opens_at, row.closes_at, row.status = parse_datetime(body.application_open_date), parse_datetime(body.application_close_date), body.status.upper()
    row.configuration_json, row.updated_at = json.dumps(body.configuration), now_utc()
    s.commit(); write_audit(s, ctx["sub"], ctx["sub"], ctx["office_n"], "admission.cycle.update", f"admission_cycle:{row.id}", previous, row.status, row.name)
    return {"id": row.id, "status": row.status}


@router.post("/admissions/cycles/{cycle_id}/publish")
def publish_cycle(cycle_id: str, ctx=Depends(auth), s=Depends(db)):
    _staff(s, ctx, "manage_cycle")
    row = s.get(D.AdmissionCycle, cycle_id)
    if not row or row.tenant_id != ctx["tenant_id"]: raise HTTPException(404, "Admission cycle not found")
    if not row.opens_at or not row.closes_at or row.closes_at < row.opens_at:
        raise HTTPException(422, "A valid application window is required before publishing")
    if not (s.query(D.AdmissionCycleProgram.id)
            .filter_by(tenant_id=ctx["tenant_id"], cycle_id=row.id, active=True)
            .first()):
        raise HTTPException(422, "Add at least one active programme intake before publishing")
    previous, row.status, row.updated_at = row.status, "PUBLISHED", now_utc()
    s.commit(); write_audit(s, ctx["sub"], ctx["sub"], ctx["office_n"], "admission.cycle.publish", f"admission_cycle:{row.id}", previous, row.status, row.name)
    return {"id": row.id, "status": row.status}


@router.post("/admissions/cycles/{cycle_id}/close")
def close_cycle(cycle_id: str, ctx=Depends(auth), s=Depends(db)):
    _staff(s, ctx, "manage_cycle")
    row = s.get(D.AdmissionCycle, cycle_id)
    if not row or row.tenant_id != ctx["tenant_id"]: raise HTTPException(404, "Admission cycle not found")
    previous, row.status, row.updated_at = row.status, "CLOSED", now_utc()
    s.commit(); write_audit(s, ctx["sub"], ctx["sub"], ctx["office_n"], "admission.cycle.close", f"admission_cycle:{row.id}", previous, row.status, row.name)
    return {"id": row.id, "status": row.status}


@router.post("/admissions/cycles/{cycle_id}/programs")
def configure_cycle_program(cycle_id: str, body: CycleProgramIn, ctx=Depends(auth), s=Depends(db)):
    _staff(s, ctx, "manage_cycle")
    cycle = s.get(D.AdmissionCycle, cycle_id)
    program = s.get(D.Program, body.program_id)
    if not cycle or cycle.tenant_id != ctx["tenant_id"] or not program or program.tenant_id != ctx["tenant_id"]:
        raise HTTPException(404, "Cycle or programme not found")
    if cycle.status.upper() in {"PUBLISHED", "CLOSED"}:
        raise HTTPException(409, "Programme intake cannot be changed after a cycle is published or closed")
    if body.intake < 1:
        raise HTTPException(422, "Approved intake must be at least one seat")
    if body.application_fee < 0 or body.admission_fee < 0:
        raise HTTPException(422, "Fee amounts cannot be negative")
    campus = (body.campus or cycle.campus).strip()
    if not campus:
        raise HTTPException(422, "Campus is required for programme intake")
    row = s.query(D.AdmissionCycleProgram).filter_by(tenant_id=ctx["tenant_id"], cycle_id=cycle.id,
        program_id=program.id, campus=campus).first()
    previous = ""
    if not row:
        row = D.AdmissionCycleProgram(id=uid(), tenant_id=ctx["tenant_id"], cycle_id=cycle.id, program_id=program.id, campus=campus)
        s.add(row)
    else:
        previous = "active" if row.active else "inactive"
    row.application_fee, row.admission_fee, row.intake = body.application_fee, body.admission_fee, body.intake
    row.assessment_mode, row.active = ("entrance" if body.entrance_required else "merit"), body.active
    row.settings_json = json.dumps({"entrance_required": body.entrance_required, "counselling_required": body.counselling_required})
    s.commit()
    write_audit(s, ctx["sub"], ctx["sub"], ctx["office_n"], "admission.cycle_program.configure", f"admission_cycle_program:{row.id}", previous, "active" if row.active else "inactive", program.name)
    return {"id": row.id}


@router.delete("/admissions/cycles/{cycle_id}/programs/{cycle_program_id}")
def remove_cycle_program(cycle_id: str, cycle_program_id: str, ctx=Depends(auth), s=Depends(db)):
    """Remove an unused programme intake from an editable admission cycle.

    Historic admissions and allocation records are never cascaded from this
    configuration action.  Once a programme intake has been used, it must be
    retained as an auditable record rather than deleted.
    """
    _staff(s, ctx, "manage_cycle")
    cycle = s.get(D.AdmissionCycle, cycle_id)
    if not cycle or cycle.tenant_id != ctx["tenant_id"]:
        raise HTTPException(404, "Admission cycle not found")
    # A closed cycle may contain unused setup entries that were created in
    # error. They can be safely removed only after the dependency checks
    # below. Published cycles remain immutable while applications are open.
    if cycle.status.upper() == "PUBLISHED":
        raise HTTPException(409, "Programme intake cannot be removed while a cycle is published")
    row = s.get(D.AdmissionCycleProgram, cycle_program_id)
    if not row or row.tenant_id != ctx["tenant_id"] or row.cycle_id != cycle.id:
        raise HTTPException(404, "Programme intake not found")
    applications = (s.query(D.Application.id)
                    .filter_by(tenant_id=ctx["tenant_id"], cycle_program_id=row.id)
                    .count())
    if applications:
        raise HTTPException(409, "Programme intake cannot be removed because applicant records already exist")
    pools = (s.query(D.AdmissionSeatPool.id)
             .filter_by(tenant_id=ctx["tenant_id"], cycle_id=cycle.id,
                        program_id=row.program_id, campus=row.campus)
             .count())
    if pools:
        raise HTTPException(409, "Remove the linked seat pool configuration before removing this programme intake")
    programme = s.get(D.Program, row.program_id)
    previous = "active" if row.active else "inactive"
    programme_label = programme.name if programme else row.program_id
    s.delete(row)
    s.commit()
    write_audit(s, ctx["sub"], ctx["sub"], ctx["office_n"], "admission.cycle_program.delete",
                f"admission_cycle_program:{cycle_program_id}", previous, "deleted", programme_label)
    return {"id": cycle_program_id, "decision": {"outcome": "ALLOW", "reason": "Programme intake removed"}}


@router.get("/admissions/open-programs")
def open_programs(s=Depends(db)):
    rows = s.query(D.AdmissionCycleProgram).filter(D.AdmissionCycleProgram.tenant_id == TENANT, D.AdmissionCycleProgram.active == True).all()
    out = []
    for row in rows:
        cycle = s.get(D.AdmissionCycle, row.cycle_id); program = s.get(D.Program, row.program_id)
        # Public applicants should be able to start an application for every
        # active programme intake configured by the institution.  The cycle
        # dates are still useful to the admissions team, but restricting this
        # list to the current date made the homepage appear empty (and made
        # applications fail outside the configured window).
        if cycle and program:
            department = s.get(D.Department, program.dept_id) if program.dept_id else None
            out.append({"id": row.id, "cycle_id": cycle.id, "cycle": cycle.name, "program_id": program.id,
                        "program": program.name, "department_id": program.dept_id, "department": department.name if department else "", "campus": row.campus, "application_fee": row.application_fee})
    return {"programmes": out}


@router.post("/admissions/applicant/start")
def start_applicant_application(body: ApplicantStartIn, s=Depends(db)):
    # The public application is an initial draft.  Admissions staff can
    # review/close it later; do not block account creation because a cycle's
    # open/close dates have passed.
    cycle, cycle_program = cycle_program_or_404(s, TENANT, body.cycle_program_id, False)
    program = s.get(D.Program, cycle_program.program_id)
    application = D.Application(id=uid(), tenant_id=TENANT, cycle_id=cycle.id, cycle_program_id=cycle_program.id,
        application_no=f"APP-{now_utc().year}-{uid().upper()}", applicant_name=body.applicant_name.strip(), phone=body.phone.strip(),
        email=body.email.strip().lower(), program_id=program.id if program else None, program_name=program.name if program else "",
        selected_program_id=program.id if program else None, campus=cycle_program.campus or cycle.campus,
        status="submitted", current_status="DRAFT", status_version=0)
    # Session autoflush is disabled globally. Persist the application first so
    # PostgreSQL can satisfy ApplicantAccessToken.application_id's foreign key.
    s.add(application)
    s.flush()
    token = create_access_token(s, application)
    s.commit()
    email_sent = False
    try:
        email_sent = _send_application_receipt(application.email, application.applicant_name, application.application_no)
    except Exception:
        pass
    write_audit(s, f"applicant:{application.id}", "Applicant", 0, "admission.application.create", f"application:{application.id}", "", "DRAFT", "Applicant draft created")
    return {"application_id": application.id, "application_no": application.application_no,
            "access_token": token, "email_sent": email_sent}


@router.post("/admissions/superadmin/start-application")
def superadmin_start_application(body: ApplicantStartIn, ctx=Depends(auth), s=Depends(db)):
    if not is_operational_superadmin(ctx):
        raise HTTPException(403, "Open an institute workspace as Super Admin to add an application")
    name, email = body.applicant_name.strip(), body.email.strip().lower()
    if not name or not email or "@" not in email:
        raise HTTPException(422, "Student name and a valid email are required")
    cycle, cycle_program = cycle_program_or_404(s, ctx["tenant_id"], body.cycle_program_id, True)
    program = s.get(D.Program, cycle_program.program_id)
    if not program or program.tenant_id != ctx["tenant_id"]:
        raise HTTPException(404, "Programme not found")
    application = D.Application(id=uid(), tenant_id=ctx["tenant_id"], cycle_id=cycle.id,
        cycle_program_id=cycle_program.id, application_no=f"APP-{now_utc().year}-{uid().upper()}",
        applicant_name=name, phone=body.phone.strip(), email=email, program_id=program.id,
        program_name=program.name, selected_program_id=program.id, campus=cycle_program.campus or cycle.campus,
        status="submitted", current_status="DRAFT", status_version=0)
    s.add(application); s.flush()
    s.add(D.ApplicationPreference(id=uid(), tenant_id=application.tenant_id,
        application_id=application.id, program_id=program.id, preference_rank=1))
    token = create_access_token(s, application)
    write_audit(s, ctx["sub"], ctx.get("role", "Super Admin"), ctx["office_n"],
                "admission.application.create", f"application:{application.id}", "", "DRAFT",
                "Super Admin created a student admission application", commit=False)
    s.commit()
    return {"application_id": application.id, "application_no": application.application_no,
            "access_token": token, "email_sent": False}


@router.post("/admissions/applicant/access")
def recover_applicant_access(body: ApplicantLookupIn, s=Depends(db)):
    """Restore applicant portal access using the two identifiers shown on the receipt."""
    application = (s.query(D.Application)
                   .filter(D.Application.tenant_id == TENANT,
                           D.Application.application_no == body.application_no.strip().upper(),
                           D.Application.email == body.email.strip().lower())
                   .first())
    if not application:
        raise HTTPException(404, "No application matches that application number and personal email")
    token = create_access_token(s, application)
    s.commit()
    write_audit(s, f"applicant:{application.id}", "Applicant", 0, "admission.application.access_recovered",
                f"application:{application.id}", "", application.current_status, "Applicant portal access restored")
    return {"application_id": application.id, "application_no": application.application_no,
            "access_token": token}


@router.post("/admissions/applicant/session")
def applicant_session(ctx=Depends(auth), s=Depends(db)):
    """Exchange the dedicated Applicant login for its application-only token."""
    user = s.get(User, ctx["sub"])
    if not user or user.role != "Applicant":
        raise HTTPException(403, "Applicant portal access required")
    person = s.get(Person, user.person_id)
    application = (s.query(D.Application)
                   .filter(D.Application.tenant_id == ctx["tenant_id"],
                           D.Application.email == (person.email or "").lower())
                   .order_by(D.Application.created_at.desc()).first())
    if not application:
        raise HTTPException(404, "No admission application is linked to this applicant account")
    token = create_access_token(s, application)
    s.commit()
    return {"application_id": application.id, "application_no": application.application_no,
            "access_token": token}


@router.get("/admissions/applicant/{application_id}")
def applicant_detail(application_id: str, x_applicant_access_token: str = Header(default=""), s=Depends(db)):
    application, _ = _token_application(s, application_id, x_applicant_access_token)
    payload = application_payload(s, application)
    conversion = s.query(D.AdmissionConversion).filter_by(application_id=application.id, status="completed").first()
    if conversion:
        student = s.get(D.Student, conversion.student_id)
        enrollment = s.query(D.Enrollment).filter_by(student_id=conversion.student_id, status="enrolled").first()
        section = s.get(D.Section, enrollment.section_id) if enrollment else None
        hostel = s.query(D.HostelAllocation).filter_by(student_id=conversion.student_id).first()
        transport = s.query(D.TransportRequest).filter_by(student_id=conversion.student_id).first()
        payload["enrollment"] = {
            "student_id": conversion.student_identifier,
            "section": section.section_code if section else "Section assignment pending",
            "hostel_status": hostel.status.title() if hostel else "Not requested",
            "transport_status": transport.status.title() if transport else "Not requested",
        }
    return payload


@router.post("/admissions/applicant/{application_id}/access/revoke")
def revoke_applicant_access(application_id: str, ctx=Depends(auth), s=Depends(db)):
    _staff(s, ctx, "edit_application")
    application = s.get(D.Application, application_id)
    if not application or application.tenant_id != ctx["tenant_id"]: raise HTTPException(404, "Application not found")
    now = now_utc()
    (s.query(D.ApplicantAccessToken).filter(D.ApplicantAccessToken.application_id == application.id,
        D.ApplicantAccessToken.tenant_id == application.tenant_id, D.ApplicantAccessToken.revoked_at == None)
        .update({D.ApplicantAccessToken.revoked_at: now}, synchronize_session=False))
    s.commit(); write_audit(s, ctx["sub"], ctx["sub"], ctx["office_n"], "admission.applicant_access.revoke", f"application:{application.id}", "", application.current_status, "Applicant access revoked")
    return {"status": "revoked"}


@router.put("/admissions/applicant/{application_id}/profile")
def save_applicant_profile(application_id: str, body: ApplicantProfileIn,
                           x_applicant_access_token: str = Header(default=""), s=Depends(db)):
    application, token = _token_application(s, application_id, x_applicant_access_token)
    dob = date.fromisoformat(body.date_of_birth) if body.date_of_birth else None
    application = save_application(s, application, token, body.expected_status_version, {
        "applicant_name": body.applicant_name.strip(), "email": body.email.strip().lower(), "phone": body.phone.strip(),
        "date_of_birth": dob, "gender": body.gender.strip(), "profile_json": json.dumps(body.profile),
    }, "admission.application.update")
    return application_payload(s, application)


@router.put("/admissions/applicant/{application_id}/joining-preferences")
def save_joining_preferences(application_id: str, body: JoiningPreferencesIn,
                             x_applicant_access_token: str = Header(default=""), s=Depends(db)):
    application, _ = _token_application(s, application_id, x_applicant_access_token)
    if application.current_status not in {"OFFER_ACCEPTED", "FEE_RESOLUTION_PENDING", "INVOICE_ISSUED", "PAYMENT_PENDING", "PAYMENT_RECORDED", "ACCOUNTS_VERIFIED", "FINANCE_CLEARED", "FINAL_APPROVAL_PENDING", "READY_TO_ADMIT"}:
        raise HTTPException(409, "Joining preferences can be submitted after accepting an offer")
    assert_version(application, body.expected_status_version)
    profile = json.loads(application.profile_json or "{}")
    profile["joining_preferences"] = {"hostel_required": body.hostel_required, "transport_required": body.transport_required, "pickup_point": body.pickup_point.strip(), "submitted_at": now_utc().isoformat()}
    application.profile_json = json.dumps(profile)
    application.status_version += 1
    sync_admission_service_requests(s, application)
    s.commit()
    write_audit(s, f"applicant:{application.id}", "Applicant", 0, "admission.joining_preferences.save", f"application:{application.id}", "", application.current_status, "Hostel and transport preferences saved")
    return application_payload(s, application)


@router.post("/admissions/applicant/{application_id}/preferences")
def add_preference(application_id: str, body: PreferenceIn, x_applicant_access_token: str = Header(default=""), s=Depends(db)):
    application, token = _token_application(s, application_id, x_applicant_access_token)
    assert_editable(application); assert_version(application, body.expected_status_version)
    cycle, cycle_program = cycle_program_or_404(s, application.tenant_id, application.cycle_program_id, True)
    programme = s.get(D.Program, body.program_id)
    if not programme or programme.tenant_id != application.tenant_id: raise HTTPException(404, "Programme not found")
    if s.query(D.ApplicationPreference).filter_by(application_id=application.id, program_id=body.program_id).first():
        raise HTTPException(409, "Programme is already a preference")
    rank = s.query(D.ApplicationPreference).filter_by(application_id=application.id).count() + 1
    s.add(D.ApplicationPreference(id=uid(), tenant_id=application.tenant_id, application_id=application.id,
                                  program_id=body.program_id, preference_rank=rank))
    application.status_version += 1
    write_audit(s, f"applicant-token:{token.id}", "Applicant", 0, "admission.preference.add", f"application:{application.id}", "", "DRAFT", programme.name, "token", commit=False)
    s.commit(); return application_payload(s, application)


@router.put("/admissions/applicant/{application_id}/preferences/order")
def reorder_preferences(application_id: str, body: PreferenceOrderIn, x_applicant_access_token: str = Header(default=""), s=Depends(db)):
    application, token = _token_application(s, application_id, x_applicant_access_token)
    assert_editable(application); assert_version(application, body.expected_status_version)
    rows = s.query(D.ApplicationPreference).filter_by(application_id=application.id).all()
    if set(body.preference_ids) != {row.id for row in rows} or len(body.preference_ids) != len(rows):
        raise HTTPException(422, "Preference order must contain each application preference exactly once")
    mapping = {row.id: row for row in rows}
    for index, pref_id in enumerate(body.preference_ids, 1): mapping[pref_id].preference_rank = index
    application.status_version += 1
    write_audit(s, f"applicant-token:{token.id}", "Applicant", 0, "admission.preference.reorder", f"application:{application.id}", "", "DRAFT", "Preferences reordered", "token", commit=False)
    s.commit(); return application_payload(s, application)


@router.delete("/admissions/applicant/{application_id}/preferences/{preference_id}")
def remove_preference(application_id: str, preference_id: str, expected_status_version: int = Query(ge=0),
                      x_applicant_access_token: str = Header(default=""), s=Depends(db)):
    application, token = _token_application(s, application_id, x_applicant_access_token)
    assert_editable(application); assert_version(application, expected_status_version)
    row = s.query(D.ApplicationPreference).filter_by(id=preference_id, application_id=application.id).first()
    if not row: raise HTTPException(404, "Preference not found")
    s.delete(row); s.flush()
    for index, pref in enumerate(s.query(D.ApplicationPreference).filter_by(application_id=application.id).order_by(D.ApplicationPreference.preference_rank), 1): pref.preference_rank = index
    application.status_version += 1
    write_audit(s, f"applicant-token:{token.id}", "Applicant", 0, "admission.preference.remove", f"application:{application.id}", "", "DRAFT", "Preference removed", "token", commit=False)
    s.commit(); return application_payload(s, application)


@router.get("/admissions/applicant/{application_id}/document-requirements")
def document_requirements(application_id: str, x_applicant_access_token: str = Header(default=""), s=Depends(db)):
    application, _ = _token_application(s, application_id, x_applicant_access_token)
    _, cycle_program = cycle_program_or_404(s, application.tenant_id, application.cycle_program_id, False)
    # Backfill requirements for document rules created before automatic synchronisation.
    rules = s.query(D.AdmissionEligibilityRule).filter_by(
        tenant_id=application.tenant_id, cycle_id=application.cycle_id, active=True,
    ).all()
    changed = False
    for rule in rules:
        if rule.program_id not in (None, "", cycle_program.program_id):
            continue
        changed = _sync_required_document_requirement(
            s, application.tenant_id, rule.cycle_id, rule.program_id, rule.quota_code,
            rule.rule_key, json.loads(rule.criteria_json or "{}"), rule.active,
        ) or changed
    if changed:
        s.commit()
    rows = (s.query(D.AdmissionDocumentRequirement)
            .filter(D.AdmissionDocumentRequirement.tenant_id == application.tenant_id,
                    D.AdmissionDocumentRequirement.cycle_id == application.cycle_id,
                    D.AdmissionDocumentRequirement.active == True).all())
    return {"requirements": [{"id": row.id, "document_type": row.document_type, "mandatory": row.mandatory,
            "allowed_mime_types": row.allowed_mime_types, "max_size_bytes": row.max_size_bytes}
            for row in rows if row.program_id in (None, "", cycle_program.program_id)]}


@router.post("/admissions/applicant/{application_id}/documents")
def upload_document_metadata(application_id: str, body: DocumentIn, x_applicant_access_token: str = Header(default=""), s=Depends(db)):
    application, token = _token_application(s, application_id, x_applicant_access_token)
    assert_editable(application); assert_version(application, body.expected_status_version)
    if not body.storage_key.strip() or not body.file_name.strip(): raise HTTPException(422, "storage_key and file_name are required")
    storage_key = body.storage_key
    if body.content_base64:
        try:
            content = base64.b64decode(body.content_base64, validate=True)
        except (ValueError, binascii.Error):
            raise HTTPException(422, "Document content is not valid base64")
        if len(content) > 10 * 1024 * 1024:
            raise HTTPException(422, "Document must be 10 MB or smaller")
        try:
            storage_key = document_storage.put(application.id, body.file_name, content, body.mime_type, uid())
        except RuntimeError as exc:
            raise HTTPException(503, str(exc)) from exc
    requirement = s.get(D.AdmissionDocumentRequirement, body.requirement_id) if body.requirement_id else None
    if requirement and (requirement.tenant_id != application.tenant_id or requirement.cycle_id != application.cycle_id):
        raise HTTPException(403, "Document requirement is outside this application cycle")
    existing = (s.query(D.ApplicationDocument).filter_by(application_id=application.id, requirement_id=body.requirement_id).first()
                if body.requirement_id else None)
    if existing:
        existing.document_type, existing.storage_key, existing.file_name = body.document_type, storage_key, body.file_name
        existing.mime_type, existing.checksum, existing.verification_status = body.mime_type, body.checksum, "pending"
        event = "admission.document.replace"
    else:
        s.add(D.ApplicationDocument(id=uid(), tenant_id=application.tenant_id, application_id=application.id,
              requirement_id=body.requirement_id, document_type=body.document_type, storage_key=storage_key,
              file_name=body.file_name, mime_type=body.mime_type, checksum=body.checksum))
        event = "admission.document.upload"
    application.status_version += 1
    write_audit(s, f"applicant-token:{token.id}", "Applicant", 0, event, f"application:{application.id}", "", "DRAFT", body.document_type, "token", commit=False)
    s.commit(); return application_payload(s, application)


@router.post("/admissions/applicant/{application_id}/submit")
def applicant_submit(application_id: str, body: ApplicantSubmitIn, x_applicant_access_token: str = Header(default=""), s=Depends(db)):
    application, token = _token_application(s, application_id, x_applicant_access_token)
    return application_payload(s, submit_application(s, application, token, body.expected_status_version))


@router.get("/admissions/review-queue")
def review_queue(cycle_id: str = "", program_id: str = "", campus: str = "", status: str = "",
                 search: str = "", ctx=Depends(auth), s=Depends(db)):
    _staff(s, ctx, "review_application")
    query = s.query(D.Application).filter(D.Application.tenant_id == ctx["tenant_id"],
        D.Application.current_status.in_(["SUBMITTED", "RESUBMITTED", "REVIEW_IN_PROGRESS"]))
    if cycle_id: query = query.filter(D.Application.cycle_id == cycle_id)
    if program_id: query = query.filter(D.Application.selected_program_id == program_id)
    if campus: query = query.filter(D.Application.campus == campus)
    if status: query = query.filter(D.Application.current_status == status.upper())
    if search:
        like = f"%{search}%"
        query = query.filter((D.Application.application_no.ilike(like)) | (D.Application.applicant_name.ilike(like)))
    actor_campus = ctx.get("scope_ref", "")
    if ctx.get("scope_level") == "campus" and actor_campus and not actor_campus.startswith("scope_"):
        query = query.filter(D.Application.campus == actor_campus)
    rows = query.order_by(D.Application.submitted_at.desc()).all()
    payload = []
    for application in rows:
        cycle = s.get(D.AdmissionCycle, application.cycle_id) if application.cycle_id else None
        prefs = s.query(D.ApplicationPreference).filter_by(application_id=application.id).count()
        documents = document_completeness(s, application)
        payload.append({"id": application.id, "application_no": application.application_no, "applicant_name": application.applicant_name,
          "cycle": cycle.name if cycle else "", "campus": application.campus, "submitted_at": application.submitted_at.isoformat() if application.submitted_at else None,
          "current_status": application.current_status, "status_version": application.status_version,
          "preferences_count": prefs, "documents": documents,
          "permitted_actions": {"start_review": _can(ctx, "start_review"), "request_correction": _can(ctx, "request_correction"), "verify": _can(ctx, "complete_document_verification")}})
    return {"applications": payload}


@router.get("/admissions/corrections")
def corrections_queue(status: str = "", ctx=Depends(auth), s=Depends(db)):
    """Applications returned to applicants, including the reviewer's latest instruction."""
    _staff(s, ctx, "view_application")
    query = s.query(D.Application).filter(
        D.Application.tenant_id == ctx["tenant_id"],
        D.Application.current_status.in_(["CORRECTION_REQUIRED", "RESUBMITTED"]),
    )
    if status.upper() == "RESUBMITTED":
        query = query.filter(D.Application.current_status == "RESUBMITTED")
    actor_campus = ctx.get("scope_ref", "")
    if ctx.get("scope_level") == "campus" and actor_campus and not actor_campus.startswith("scope_"):
        query = query.filter(D.Application.campus == actor_campus)
    rows = []
    for application in query.order_by(D.Application.created_at.desc()).all():
        correction = (s.query(D.ApplicationStatusHistory)
                      .filter_by(application_id=application.id, action="request_correction")
                      .order_by(D.ApplicationStatusHistory.created_at.desc()).first())
        program = s.get(D.Program, application.selected_program_id) if application.selected_program_id else None
        rows.append({
            "id": application.id,
            "application_no": application.application_no,
            "applicant_name": application.applicant_name,
            "email": application.email,
            "program": program.name if program else application.program_name,
            "current_status": application.current_status,
            "status_version": application.status_version,
            "correction_reason": correction.reason if correction else "No correction instruction recorded.",
            "requested_at": correction.created_at.isoformat() if correction and correction.created_at else None,
        })
    return {"applications": rows}


@router.get("/admissions/reports.pdf")
def admissions_report_pdf(ctx=Depends(auth), s=Depends(db)):
    """Download a current, database-backed Admissions Office summary."""
    _staff(s, ctx, "view_application")
    applications = s.query(D.Application).filter_by(tenant_id=ctx["tenant_id"]).all()
    groups = [
        ("Applications received", {"SUBMITTED", "RESUBMITTED", "REVIEW_IN_PROGRESS"}),
        ("Document verified", {"DOCUMENT_VERIFIED"}),
        ("Eligible", {"ELIGIBLE"}),
        ("Allocated / waitlisted", {"ALLOCATION_PENDING", "ALLOCATED", "WAITLISTED"}),
        ("Offers issued", {"OFFERED"}),
        ("Offers accepted", {"OFFER_ACCEPTED"}),
        ("Enrolled", {"ENROLLED"}),
    ]
    output = io.BytesIO()
    document = SimpleDocTemplate(output, pagesize=A4, rightMargin=16 * mm, leftMargin=16 * mm, topMargin=16 * mm, bottomMargin=16 * mm)
    styles = getSampleStyleSheet()
    story = [Paragraph("ICMS Admissions Office Report", styles["Title"]), Spacer(1, 5 * mm),
             Paragraph(f"Generated on {datetime.utcnow().strftime('%d %b %Y, %H:%M UTC')}", styles["Normal"]), Spacer(1, 5 * mm)]
    data = [["Metric", "Count"], ["Total applications", str(len(applications))]] + [[label, str(sum(1 for app in applications if app.current_status in states))] for label, states in groups]
    table = Table(data, colWidths=[125 * mm, 35 * mm])
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#8a1f2b")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#d8dee8")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f9fafb")]),
        ("ALIGN", (1, 0), (1, -1), "RIGHT"),
        ("PADDING", (0, 0), (-1, -1), 7),
    ]))
    story.append(table)
    document.build(story)
    return Response(output.getvalue(), media_type="application/pdf", headers={"Content-Disposition": "attachment; filename=ICMS-admissions-report.pdf"})


@router.get("/admissions/{application_id}/detail")
def staff_application_detail(application_id: str, ctx=Depends(auth), s=Depends(db)):
    _staff(s, ctx, "view_application")
    application = s.get(D.Application, application_id)
    if not application or application.tenant_id != ctx["tenant_id"]: raise HTTPException(404, "Application not found")
    actor_campus = ctx.get("scope_ref", "")
    if ctx.get("scope_level") == "campus" and actor_campus and not actor_campus.startswith("scope_") and application.campus != actor_campus:
        raise HTTPException(403, "Application is outside your authorized campus")
    result = application_payload(s, application)
    result["permitted_actions"] = {action: _can(ctx, capability) for action, capability in {
        "start_review": "start_review", "request_correction": "request_correction",
        "complete_document_verification": "complete_document_verification", "evaluate_eligibility": "evaluate_eligibility"}.items()}
    return result


@router.get("/admissions/{application_id}/documents/{document_id}/content")
def view_application_document(application_id: str, document_id: str, ctx=Depends(auth), s=Depends(db)):
    """Stream a private uploaded document to an authorised reviewer."""
    _staff(s, ctx, "view_application")
    application = s.get(D.Application, application_id)
    if not application or application.tenant_id != ctx["tenant_id"]:
        raise HTTPException(404, "Application not found")
    _assert_application_scope(application, ctx)
    document = s.query(D.ApplicationDocument).filter_by(id=document_id, application_id=application_id).first()
    if not document:
        raise HTTPException(404, "Document not found")
    try:
        content, stored_mime_type = document_storage.read(document.storage_key)
    except FileNotFoundError as exc:
        raise HTTPException(404, "The uploaded document is not available") from exc
    filename = Path(document.file_name or "document").name.replace('"', "")
    return StreamingResponse(
        io.BytesIO(content),
        media_type=document.mime_type or stored_mime_type or "application/octet-stream",
        headers={"Content-Disposition": f'inline; filename="{filename}"'},
    )

@router.get("/admissions/eligibility/rules")
def eligibility_rules(cycle_id: str = "", ctx=Depends(auth), s=Depends(db)):
    _staff(s,ctx,"view_eligibility"); q=s.query(D.AdmissionEligibilityRule).filter_by(tenant_id=ctx["tenant_id"])
    if cycle_id: q=q.filter_by(cycle_id=cycle_id)
    return {"rules":[{"id":r.id,"cycle_id":r.cycle_id,"program_id":r.program_id,"quota_code":r.quota_code,"rule_key":r.rule_key,"criteria":json.loads(r.criteria_json or '{}'),"active":r.active,"version":r.version} for r in q.all()]}

@router.post("/admissions/eligibility/rules")
def create_eligibility_rule(body: EligibilityRuleIn,ctx=Depends(auth),s=Depends(db)):
    _staff(s,ctx,"manage_eligibility_rules"); _validate_rule_body(s, body, ctx["tenant_id"])
    r=D.AdmissionEligibilityRule(id=uid(),tenant_id=ctx["tenant_id"],cycle_id=body.cycle_id,program_id=body.program_id,quota_code=body.quota_code,rule_key=body.rule_key,criteria_json=json.dumps(body.criteria),active=body.active)
    s.add(r)
    _sync_required_document_requirement(s, ctx["tenant_id"], body.cycle_id, body.program_id,
                                        body.quota_code, body.rule_key, body.criteria, body.active)
    s.commit();write_audit(s,ctx["sub"],ctx["sub"],ctx["office_n"],"admission.eligibility_rule.create",f"eligibility_rule:{r.id}","","active",r.rule_key);return {"id":r.id}

@router.put("/admissions/eligibility/rules/{rule_id}")
def update_eligibility_rule(rule_id:str,body:EligibilityRuleIn,ctx=Depends(auth),s=Depends(db)):
    _staff(s,ctx,"manage_eligibility_rules");r=s.get(D.AdmissionEligibilityRule,rule_id)
    if not r or r.tenant_id!=ctx["tenant_id"]:raise HTTPException(404,"Rule not found")
    _validate_rule_body(s, body, ctx["tenant_id"])
    r.cycle_id,r.program_id,r.quota_code,r.rule_key,r.criteria_json,r.active=body.cycle_id,body.program_id,body.quota_code,body.rule_key,json.dumps(body.criteria),body.active;r.version+=1
    _sync_required_document_requirement(s, ctx["tenant_id"], body.cycle_id, body.program_id,
                                        body.quota_code, body.rule_key, body.criteria, body.active)
    s.commit();write_audit(s,ctx["sub"],ctx["sub"],ctx["office_n"],"admission.eligibility_rule.update",f"eligibility_rule:{r.id}","","active" if r.active else "inactive",r.rule_key);return {"id":r.id,"version":r.version}

@router.get("/admissions/eligibility/quotas")
def quotas(cycle_id:str="",ctx=Depends(auth),s=Depends(db)):
    _staff(s,ctx,"view_eligibility");q=s.query(D.AdmissionQuota).filter_by(tenant_id=ctx["tenant_id"])
    if cycle_id:q=q.filter_by(cycle_id=cycle_id)
    return {"quotas":[{"id":x.id,"cycle_id":x.cycle_id,"program_id":x.program_id,"code":x.code,"name":x.name,"category_code":x.category_code,"description":x.description,"priority":x.priority,"active":x.active} for x in q.all()]}

@router.post("/admissions/eligibility/quotas")
def create_quota(body:QuotaIn,ctx=Depends(auth),s=Depends(db)):
    _staff(s,ctx,"manage_quotas"); _validate_quota_body(s, body, ctx["tenant_id"])
    if s.query(D.AdmissionQuota).filter_by(tenant_id=ctx["tenant_id"],cycle_id=body.cycle_id,code=body.code).first():raise HTTPException(409,"Quota code already exists")
    q=D.AdmissionQuota(id=uid(),tenant_id=ctx["tenant_id"],cycle_id=body.cycle_id,program_id=body.program_id,code=body.code,name=body.name,category_code=body.category_code,description=body.description,priority=body.priority,active=body.active)
    s.add(q);s.commit();write_audit(s,ctx["sub"],ctx["sub"],ctx["office_n"],"admission.quota.create",f"quota:{q.id}","","active",q.code);return {"id":q.id}

@router.put("/admissions/eligibility/quotas/{quota_id}")
def update_quota(quota_id:str,body:QuotaIn,ctx=Depends(auth),s=Depends(db)):
    _staff(s,ctx,"manage_quotas");q=s.get(D.AdmissionQuota,quota_id)
    if not q or q.tenant_id!=ctx["tenant_id"]:raise HTTPException(404,"Quota not found")
    _validate_quota_body(s, body, ctx["tenant_id"])
    duplicate = s.query(D.AdmissionQuota).filter(D.AdmissionQuota.tenant_id == ctx["tenant_id"],
        D.AdmissionQuota.cycle_id == body.cycle_id, D.AdmissionQuota.code == body.code,
        D.AdmissionQuota.id != q.id).first()
    if duplicate: raise HTTPException(409, "Quota code already exists")
    q.cycle_id,q.program_id,q.code,q.name,q.category_code,q.description,q.priority,q.active=body.cycle_id,body.program_id,body.code,body.name,body.category_code,body.description,body.priority,body.active
    s.commit();write_audit(s,ctx["sub"],ctx["sub"],ctx["office_n"],"admission.quota.update",f"quota:{q.id}","","active" if q.active else "inactive",q.code);return {"id":q.id}

@router.post("/admissions/{application_id}/eligibility/evaluate")
def evaluate_eligibility(application_id:str,body:EligibilityEvaluateIn,ctx=Depends(auth),s=Depends(db)):
    _staff(s,ctx,"evaluate_eligibility"); existing=s.get(D.Application, application_id)
    if not existing or existing.tenant_id != ctx["tenant_id"]: raise HTTPException(404, "Application not found")
    _assert_application_scope(existing, ctx)
    app,run=evaluate_application(s,ctx,application_id,body.expected_status_version)
    return {"application_id":app.id,"current_status":app.current_status,"status_version":app.status_version,"run_id":run.id,"outcome":run.outcome}

@router.get("/admissions/{application_id}/eligibility")
def eligibility_detail(application_id:str,ctx=Depends(auth),s=Depends(db)):
    _staff(s,ctx,"view_eligibility");app=s.get(D.Application,application_id)
    if not app or app.tenant_id!=ctx["tenant_id"]:raise HTTPException(404,"Application not found")
    _assert_application_scope(app, ctx)
    runs=s.query(D.EligibilityEvaluationRun).filter_by(application_id=app.id).order_by(D.EligibilityEvaluationRun.started_at.desc()).all()
    checks=s.query(D.ApplicationEligibilityCheck).filter_by(application_id=app.id).order_by(D.ApplicationEligibilityCheck.evaluated_at.desc()).all()
    rules={r.id:r for r in s.query(D.AdmissionEligibilityRule).filter_by(tenant_id=ctx["tenant_id"]).all()}
    quotas={q.id:q for q in s.query(D.AdmissionQuota).filter_by(tenant_id=ctx["tenant_id"]).all()}
    cycle=s.get(D.AdmissionCycle, app.cycle_id) if app.cycle_id else None
    program=s.get(D.Program, app.selected_program_id) if app.selected_program_id else None
    preferences = (s.query(D.ApplicationPreference).filter_by(application_id=app.id)
                   .order_by(D.ApplicationPreference.preference_rank).all())
    preference_programs = {row.id: row for row in s.query(D.Program)
                           .filter(D.Program.id.in_([item.program_id for item in preferences])).all()} if preferences else {}
    documents = s.query(D.ApplicationDocument).filter_by(application_id=app.id).all()
    binding = s.get(D.AdmissionCycleProgram, app.cycle_program_id) if app.cycle_program_id else None
    settings = json.loads(binding.settings_json or "{}") if binding else {}
    if app.current_status == "ELIGIBLE":
        if settings.get("entrance_required"):
            next_step = {"title": "Start entrance assessment", "description": "Record and verify the applicant's entrance assessment before merit and seat allocation.", "destination": "Assessment, Merit & Seats"}
        elif settings.get("counselling_required"):
            next_step = {"title": "Schedule counselling", "description": "Record counselling outcome before the applicant can enter seat allocation.", "destination": "Counselling & Waitlist"}
        else:
            next_step = {"title": "Calculate merit and allocate a seat", "description": "No assessment or counselling is required by this programme policy. Advance the applicant to allocation.", "destination": "Assessment, Merit & Seats"}
    elif app.current_status == "INELIGIBLE":
        next_step = {"title": "No further admission action", "description": "Review the failed checks. The applicant may be reconsidered only after policy or application data changes.", "destination": "Eligibility & Quotas"}
    else:
        next_step = {"title": "Run eligibility evaluation", "description": "All required documents must be verified before a final eligibility decision can be made.", "destination": "Eligibility & Quotas"}
    return {"application":{"id":app.id,"application_no":app.application_no,"applicant_name":app.applicant_name,
        "cycle":cycle.name if cycle else "","program":program.name if program else app.program_name,"campus":app.campus,
        "status":app.current_status,"status_version":app.status_version,"profile":json.loads(app.profile_json or "{}"),
        "preferences":[{"rank": item.preference_rank,"program":preference_programs[item.program_id].name if item.program_id in preference_programs else item.program_id} for item in preferences],
        "documents":[{"type":item.document_type,"file_name":item.file_name,"status":item.verification_status} for item in documents]},"runs":[{"id":r.id,"outcome":r.outcome,
        "started_at":r.started_at.isoformat() if r.started_at else None,"completed_at":r.completed_at.isoformat() if r.completed_at else None,
        "actor_id":r.initiated_by_user_id,"context":json.loads(r.context_json or "{}")}for r in runs],"checks":[{"run_id":c.evaluation_run_id,"rule_id":c.rule_id,
        "rule":rules[c.rule_id].rule_key if c.rule_id in rules else c.check_type,"rule_version":c.rule_version,"quota_id":c.quota_id,
        "quota":{"id":quotas[c.quota_id].id,"code":quotas[c.quota_id].code,"name":quotas[c.quota_id].name} if c.quota_id in quotas else None,
        "type":c.check_type,"outcome":c.outcome,"reason":c.reason,"values":json.loads(c.evaluated_values_json or '{}'),
        "evaluated_at":c.evaluated_at.isoformat() if c.evaluated_at else None}for c in checks],"next_step":next_step}

@router.get("/admissions/eligibility/queue")
def eligibility_queue(cycle_id: str = "", program_id: str = "", campus: str = "", status: str = "", quota_code: str = "", search: str = "", ctx=Depends(auth),s=Depends(db)):
    _staff(s,ctx,"view_eligibility")
    query=s.query(D.Application).filter(D.Application.tenant_id==ctx["tenant_id"],D.Application.current_status.in_(["DOCUMENT_VERIFIED","ELIGIBILITY_PENDING","ELIGIBLE","INELIGIBLE"]))
    if cycle_id: query=query.filter(D.Application.cycle_id == cycle_id)
    if program_id: query=query.filter(D.Application.selected_program_id == program_id)
    if campus: query=query.filter(D.Application.campus == campus)
    if status: query=query.filter(D.Application.current_status == status.upper())
    if search:
        like=f"%{search}%"; query=query.filter((D.Application.application_no.ilike(like)) | (D.Application.applicant_name.ilike(like)))
    actor_campus=ctx.get("scope_ref", "")
    if ctx.get("scope_level") == "campus" and actor_campus and not actor_campus.startswith("scope_"): query=query.filter(D.Application.campus == actor_campus)
    rows=query.order_by(D.Application.submitted_at.desc()).all(); payload=[]
    for a in rows:
        last=s.query(D.EligibilityEvaluationRun).filter_by(application_id=a.id).order_by(D.EligibilityEvaluationRun.started_at.desc()).first()
        evaluated_quotas = [item.get("quota") for item in json.loads(last.context_json or "{}").get("quotas", [])] if last else []
        if quota_code and (not last or quota_code not in evaluated_quotas): continue
        cycle=s.get(D.AdmissionCycle,a.cycle_id) if a.cycle_id else None
        program=s.get(D.Program,a.selected_program_id) if a.selected_program_id else None
        payload.append({"id":a.id,"application_no":a.application_no,"applicant_name":a.applicant_name,"cycle":cycle.name if cycle else "","program":program.name if program else a.program_name,"campus":a.campus,"status":a.current_status,"status_version":a.status_version,"documents":document_completeness(s,a),"last_evaluation_at":last.completed_at.isoformat() if last and last.completed_at else None,"eligibility_result":last.outcome if last else "PENDING","permitted_actions":{"evaluate":_can(ctx,"evaluate_eligibility") and a.current_status in {"DOCUMENT_VERIFIED", "ELIGIBILITY_PENDING"}}})
    return {"applications":payload}

@router.get("/admissions/applicant/{application_id}/eligibility-status")
def applicant_eligibility_status(application_id:str,x_applicant_access_token:str=Header(default=""),s=Depends(db)):
    app,_=_token_application(s,application_id,x_applicant_access_token)
    public={"ELIGIBLE":"Eligible","INELIGIBLE":"Ineligible","ELIGIBILITY_PENDING":"Pending"}.get(app.current_status,"Pending")
    return {"eligibility_status":public,"application_status":app.current_status}


@router.post("/admissions/{application_id}/phase4/advance")
def phase4_advance(application_id: str, body: EligibilityEvaluateIn, ctx=Depends(auth), s=Depends(db)):
    _staff(s, ctx, "record_assessment")
    app = advance_eligible(s, ctx, application_id, body.expected_status_version)
    return _application_payload(app)


@router.get("/admissions/assessments/queue")
def assessment_queue(ctx=Depends(auth), s=Depends(db)):
    _staff(s, ctx, "view_assessment")
    rows=s.query(D.Application).filter(D.Application.tenant_id==ctx["tenant_id"], D.Application.current_status.in_(["ELIGIBLE","ASSESSMENT_PENDING","ASSESSMENT_QUALIFIED","COUNSELLING_PENDING","ALLOCATION_PENDING"])).all()
    payload = []
    for application in rows:
        if ctx.get("scope_level") == "campus" and ctx.get("scope_ref") and not ctx["scope_ref"].startswith("scope_") and application.campus != ctx["scope_ref"]:
            continue
        merit = (s.query(D.ApplicationAssessment)
                 .filter_by(application_id=application.id, assessment_type="ACADEMIC_MERIT", status="CALCULATED")
                 .order_by(D.ApplicationAssessment.verified_at.desc()).first())
        item = _application_payload(application)
        item["merit_score"] = merit.merit_score if merit else None
        item["merit_rank"] = merit.rank if merit else None
        counselling = (s.query(D.ApplicationCounselling)
                       .filter_by(application_id=application.id, outcome="COMPLETED")
                       .order_by(D.ApplicationCounselling.recorded_at.desc(), D.ApplicationCounselling.id.desc()).first())
        item["recommended_program_id"] = counselling.recommended_program_id if counselling else None
        item["qualified_quota_ids"] = [
            row.quota_id for row in s.query(D.ApplicationEligibilityCheck).filter_by(
                application_id=application.id, outcome="PASS"
            ).all() if row.quota_id
        ]
        payload.append(item)
    return {"applications": payload}


@router.post("/admissions/{application_id}/assessments")
def save_assessment(application_id: str, body: AssessmentIn, ctx=Depends(auth), s=Depends(db)):
    _staff(s, ctx, "record_assessment"); app, row = record_assessment(s, ctx, application_id, body)
    return {"application":_application_payload(app),"assessment_id":row.id,"assessment_status":row.status}


@router.post("/admissions/{application_id}/merit")
def calculate_application_merit(application_id: str, ctx=Depends(auth), s=Depends(db)):
    _staff(s, ctx, "manage_merit"); row=calculate_merit(s,ctx,application_id)
    return {"id":row.id,"merit_score":row.merit_score,"rank":row.rank,"context":json.loads(row.merit_context_json or "{}")}


@router.get("/admissions/counselling/sessions")
def counselling_sessions(cycle_id: str = "", ctx=Depends(auth), s=Depends(db)):
    _staff(s,ctx,"view_assessment"); q=s.query(D.AdmissionCounsellingSession).filter_by(tenant_id=ctx["tenant_id"])
    if cycle_id:q=q.filter_by(cycle_id=cycle_id)
    return {"sessions":[{"id":x.id,"cycle_id":x.cycle_id,"campus":x.campus,"scheduled_at":x.scheduled_at.isoformat() if x.scheduled_at else None,"mode":x.mode,"location":x.location,"status":x.status} for x in q.all()]}

@router.get("/admissions/counselling/queue")
def counselling_queue(cycle_id: str = "", program_id: str = "", ctx=Depends(auth), s=Depends(db)):
    _staff(s,ctx,"record_counselling"); q=s.query(D.Application).filter(D.Application.tenant_id==ctx["tenant_id"],D.Application.current_status=="COUNSELLING_PENDING")
    if cycle_id:q=q.filter(D.Application.cycle_id==cycle_id)
    if program_id:q=q.filter(D.Application.selected_program_id==program_id)
    rows=[]
    for app in q.all():
        if ctx.get("scope_level")=="campus" and ctx.get("scope_ref") and not ctx["scope_ref"].startswith("scope_") and app.campus != ctx["scope_ref"]:continue
        merit=s.query(D.ApplicationAssessment).filter_by(application_id=app.id,assessment_type="ACADEMIC_MERIT",status="CALCULATED").order_by(D.ApplicationAssessment.verified_at.desc()).first()
        prefs=s.query(D.ApplicationPreference).filter_by(application_id=app.id).order_by(D.ApplicationPreference.preference_rank).all()
        rows.append({**_application_payload(app),"merit_score":merit.merit_score if merit else None,"merit_rank":merit.rank if merit else None,"preferences":[{"program_id":p.program_id,"rank":p.preference_rank} for p in prefs]})
    return {"applications":rows}


@router.post("/admissions/counselling/sessions")
def create_counselling_session(body: CounsellingSessionIn, ctx=Depends(auth), s=Depends(db)):
    _staff(s,ctx,"schedule_counselling"); cycle=s.get(D.AdmissionCycle,body.cycle_id)
    if not cycle or cycle.tenant_id != ctx["tenant_id"]:raise HTTPException(404,"Cycle not found")
    row=D.AdmissionCounsellingSession(id=uid(),tenant_id=ctx["tenant_id"],cycle_id=body.cycle_id,campus=body.campus or cycle.campus,scheduled_at=parse_datetime(body.scheduled_at),mode=body.mode,location=body.location,status="scheduled")
    s.add(row);s.commit();write_audit(s,ctx["sub"],ctx["sub"],ctx["office_n"],"admission.counselling.session.create",f"counselling_session:{row.id}","","scheduled",row.location);return {"id":row.id}


@router.post("/admissions/{application_id}/counselling")
def record_counselling(application_id: str, body: CounsellingIn, ctx=Depends(auth), s=Depends(db)):
    _staff(s,ctx,"record_counselling"); app=s.get(D.Application,application_id)
    if not app or app.tenant_id != ctx["tenant_id"]:raise HTTPException(404,"Application not found")
    _assert_application_scope(app,ctx)
    if app.status_version != body.expected_status_version:raise HTTPException(409,"Application changed; reload")
    if app.current_status != "COUNSELLING_PENDING":raise HTTPException(409,"Counselling is not pending")
    recommended_program_id = body.recommended_program_id or app.selected_program_id
    binding = s.query(D.AdmissionCycleProgram).filter_by(tenant_id=app.tenant_id, cycle_id=app.cycle_id,
        program_id=recommended_program_id, active=True).first()
    if not binding or binding.campus != app.campus:
        raise HTTPException(422, "The counselling recommendation must be an active programme for this admission cycle and campus")
    if body.recommended_quota_id:
        quota = s.get(D.AdmissionQuota, body.recommended_quota_id)
        if not quota or quota.tenant_id != app.tenant_id or quota.cycle_id != app.cycle_id:
            raise HTTPException(422, "The recommended quota is outside this admission cycle")
    row=D.ApplicationCounselling(id=uid(),tenant_id=app.tenant_id,application_id=app.id,session_id=body.session_id,attendance_status=body.attendance_status,outcome="COMPLETED",counsellor_user_id=ctx["sub"],recorded_at=now_utc(),recommended_program_id=recommended_program_id,recommended_quota_id=body.recommended_quota_id,preference_rank=body.preference_rank,remarks=body.remarks)
    s.add(row);s.commit();app=transition_application(s,ctx,app.id,"complete_counselling",app.status_version,"Counselling outcome recorded");app=transition_application(s,ctx,app.id,"start_allocation",app.status_version,"Ready for allocation");return {"application":_application_payload(app),"counselling_id":row.id}


@router.get("/admissions/seat-pools")
def seat_pools(cycle_id: str = "", ctx=Depends(auth), s=Depends(db)):
    _staff(s,ctx,"view_assessment");q=s.query(D.AdmissionSeatPool).filter_by(tenant_id=ctx["tenant_id"])
    if cycle_id:q=q.filter_by(cycle_id=cycle_id)
    out=[]
    for x in q.all():
        used=s.query(D.AdmissionSeatAllocation).filter(D.AdmissionSeatAllocation.seat_pool_id==x.id,D.AdmissionSeatAllocation.status.in_(["RESERVED","ALLOCATED"])).count();wait=s.query(D.AdmissionSeatAllocation).filter_by(seat_pool_id=x.id,status="WAITLISTED").count()
        quota=s.get(D.AdmissionQuota,x.quota_id) if x.quota_id else None
        out.append({"id":x.id,"cycle_id":x.cycle_id,"campus":x.campus,"program_id":x.program_id,"quota_id":x.quota_id,"quota_name":quota.name if quota else "General","capacity":x.capacity,"used":used,"available":max(0,x.capacity-used),"waitlisted":wait,"status":x.status})
    return {"seat_pools":out}


@router.get("/admissions/{application_id}/seat-pool-readiness")
def admission_seat_pool_readiness(application_id: str, ctx=Depends(auth), s=Depends(db)):
    """Return the policy-bound General-pool setup needed for an applicant."""
    _staff(s, ctx, "manage_seat_pool")
    app = s.get(D.Application, application_id)
    if not app or app.tenant_id != ctx["tenant_id"]: raise HTTPException(404, "Application not found")
    _assert_application_scope(app, ctx)
    programme_id = app.selected_program_id
    counselling = (s.query(D.ApplicationCounselling).filter_by(application_id=app.id, outcome="COMPLETED")
                   .order_by(D.ApplicationCounselling.recorded_at.desc(), D.ApplicationCounselling.id.desc()).first())
    if counselling and counselling.recommended_program_id: programme_id = counselling.recommended_program_id
    binding = s.query(D.AdmissionCycleProgram).filter_by(tenant_id=ctx["tenant_id"], cycle_id=app.cycle_id,
        program_id=programme_id, campus=app.campus, active=True).first()
    if not binding: raise HTTPException(422, "This applicant does not have an active programme intake for the selected cycle and campus")
    pools = s.query(D.AdmissionSeatPool).filter_by(tenant_id=ctx["tenant_id"], cycle_id=app.cycle_id,
        campus=app.campus, program_id=programme_id).all()
    configured_capacity = sum(max(0, pool.capacity or 0) for pool in pools)
    general = next((pool for pool in pools if not pool.quota_id and not pool.category_code and not pool.intake_key), None)
    cycle, programme = s.get(D.AdmissionCycle, app.cycle_id), s.get(D.Program, programme_id)
    return {"application_id":app.id,"application_no":app.application_no,"applicant_name":app.applicant_name,
            "cycle_id":app.cycle_id,"cycle_name":cycle.name if cycle else app.cycle_id,"program_id":programme_id,
            "program_name":programme.name if programme else app.program_name,"campus":app.campus,"approved_intake":binding.intake,
            "configured_capacity":configured_capacity,"unconfigured_capacity":max(0,binding.intake-configured_capacity),
            "general_pool_id":general.id if general else None,"general_pool_status":general.status if general else None,
            "suggested_capacity":max(0,binding.intake-configured_capacity)}


@router.post("/admissions/seat-pools")
def configure_seat_pool(body: SeatPoolIn, ctx=Depends(auth), s=Depends(db)):
    _staff(s,ctx,"manage_seat_pool"); cycle=s.get(D.AdmissionCycle,body.cycle_id);program=s.get(D.Program,body.program_id)
    if not cycle or not program or cycle.tenant_id != ctx["tenant_id"] or program.tenant_id != ctx["tenant_id"]:raise HTTPException(404,"Cycle or programme not found")
    binding = s.query(D.AdmissionCycleProgram).filter_by(tenant_id=ctx["tenant_id"], cycle_id=cycle.id,
        program_id=program.id, campus=body.campus.strip(), active=True).first()
    if not binding:
        raise HTTPException(422, "Programme must be bound and active in this admission cycle before creating a seat pool")
    if body.quota_id:
        quota=s.get(D.AdmissionQuota, body.quota_id)
        if not quota or quota.tenant_id != ctx["tenant_id"] or quota.cycle_id != cycle.id:
            raise HTTPException(422, "Selected quota does not belong to this admission cycle")
    row=s.query(D.AdmissionSeatPool).filter_by(tenant_id=ctx["tenant_id"],cycle_id=body.cycle_id,campus=body.campus,program_id=body.program_id,quota_id=body.quota_id,category_code=body.category_code,intake_key=body.intake_key).first()
    other_capacity = sum(pool.capacity or 0 for pool in s.query(D.AdmissionSeatPool).filter_by(tenant_id=ctx["tenant_id"], cycle_id=body.cycle_id, campus=body.campus, program_id=body.program_id).all() if not row or pool.id != row.id)
    if other_capacity + body.capacity > binding.intake:
        raise HTTPException(422, f"Seat-pool capacity cannot exceed the approved intake of {binding.intake} for this programme and campus")
    if not row: row=D.AdmissionSeatPool(id=uid(),tenant_id=ctx["tenant_id"],cycle_id=body.cycle_id,campus=body.campus,program_id=body.program_id,quota_id=body.quota_id,category_code=body.category_code,intake_key=body.intake_key);s.add(row)
    used=s.query(D.AdmissionSeatAllocation).filter(D.AdmissionSeatAllocation.seat_pool_id==row.id,D.AdmissionSeatAllocation.status.in_(["RESERVED","ALLOCATED"])).count()
    if body.capacity < used:raise HTTPException(409,"Capacity cannot be below active allocations")
    row.capacity,row.status=body.capacity,body.status;s.commit();write_audit(s,ctx["sub"],ctx["sub"],ctx["office_n"],"admission.seat_pool.configure",f"seat_pool:{row.id}","",str(body.capacity),"Seat pool configuration");return {"id":row.id}


@router.post("/admissions/{application_id}/allocate")
def allocate_application(application_id: str, body: AllocationIn, ctx=Depends(auth), s=Depends(db)):
    _staff(s,ctx,"allocate_seat"); app,row=allocate(s,ctx,application_id,body.seat_pool_id,body.expected_status_version,body.round_no);return {"application":_application_payload(app),"allocation_id":row.id,"allocation_status":row.status,"waitlist_position":row.waitlist_position}


@router.post("/admissions/{application_id}/offer/recommend")
def recommend_application_offer(application_id: str, body: OfferActionIn, ctx=Depends(auth), s=Depends(db)):
    _staff(s,ctx,"recommend_offer");app,offer=recommend_offer(s,ctx,application_id,body.expected_status_version)
    email_sent = False
    try:
        email_sent = _send_offer_issued_receipt(app.email, app.applicant_name, offer.offer_no,
                                                app.program_name, app.campus, offer.expires_at)
    except Exception:
        pass
    return {"application":_application_payload(app),"offer_no":offer.offer_no,
            "expires_at":offer.expires_at.isoformat(),"email_sent":email_sent}


@router.post("/admissions/{application_id}/offer/issue")
def issue_application_offer(application_id: str, body: OfferActionIn, ctx=Depends(auth), s=Depends(db)):
    _staff(s,ctx,"issue_offer");app,offer=issue_offer(s,ctx,application_id,body.expected_status_version,body.expiry_days);return {"application":_application_payload(app),"offer_no":offer.offer_no,"expires_at":offer.expires_at.isoformat()}

@router.post("/admissions/offers/expire")
def process_expired_offers(ctx=Depends(auth),s=Depends(db)):
    _staff(s,ctx,"manage_waitlist"); return {"expired":expire_offers(s,ctx)}

@router.get("/admissions/waitlist")
def waitlist_queue(ctx=Depends(auth),s=Depends(db)):
    _staff(s,ctx,"manage_waitlist"); rows=s.query(D.AdmissionSeatAllocation).filter_by(tenant_id=ctx["tenant_id"],status="WAITLISTED").order_by(D.AdmissionSeatAllocation.seat_pool_id,D.AdmissionSeatAllocation.waitlist_position).all()
    return {"waitlist":[{"id":r.id,"application_id":r.application_id,"application_no":s.get(D.Application,r.application_id).application_no,"applicant_name":s.get(D.Application,r.application_id).applicant_name,"seat_pool_id":r.seat_pool_id,"rank":r.merit_rank,"position":r.waitlist_position,"round_no":r.round_no,"created_at":r.created_at.isoformat() if r.created_at else None,"status":r.status} for r in rows]}

@router.get("/admissions/offers")
def offers_queue(status: str = "", ctx=Depends(auth),s=Depends(db)):
    _staff(s,ctx,"view_assessment"); q=s.query(D.Application).filter(D.Application.tenant_id==ctx["tenant_id"],D.Application.current_status.in_(["ALLOCATED","OFFER_RECOMMENDATION_PENDING","OFFER_APPROVAL_PENDING","OFFERED","OFFER_ACCEPTED","OFFER_DECLINED","OFFER_EXPIRED"]))
    if status:q=q.filter(D.Application.current_status==status)
    out=[]
    for app in q.all():
        offer=s.query(D.AdmissionOffer).filter_by(application_id=app.id).order_by(D.AdmissionOffer.issued_at.desc()).first();link=s.query(D.AdmissionWorkflowLink).filter_by(application_id=app.id,purpose="admission_offer",status="active").first();wf=s.get(WorkflowInstance,link.workflow_id) if link else None
        joining = json.loads(app.profile_json or "{}").get("joining_preferences", {})
        out.append({**_application_payload(app),"offer_no":offer.offer_no if offer else None,"offer_status":offer.status if offer else None,"expires_at":offer.expires_at.isoformat() if offer and offer.expires_at else None,"workflow_id":link.workflow_id if link else None,"workflow_state":wf.state if wf else None,"joining_preferences":joining,"can_recommend":_can(ctx,"recommend_offer") and app.current_status in {"ALLOCATED","OFFER_RECOMMENDATION_PENDING","OFFER_APPROVAL_PENDING"},"can_issue":False})
    return {"offers":out}

@router.get("/admissions/applicant/{application_id}/offer")
def applicant_offer(application_id:str,x_applicant_access_token:str=Header(default=""),s=Depends(db)):
    app,_=_token_application(s,application_id,x_applicant_access_token);expire_offers(s,{"sub":"system","tenant_id":app.tenant_id,"office_n":15,"scope_level":"global","auth_level":"system"});app=s.get(D.Application,app.id);offer=s.query(D.AdmissionOffer).filter_by(application_id=app.id).order_by(D.AdmissionOffer.issued_at.desc()).first()
    if not offer:return {"offer":None}
    program=s.get(D.Program,offer.program_id);quota=s.get(D.AdmissionQuota,offer.quota_id) if offer.quota_id else None
    return {"offer":{"offer_no":offer.offer_no,"status":offer.status,"programme":program.name if program else app.program_name,"campus":offer.campus,"quota":quota.name if quota else None,"issued_at":offer.issued_at.isoformat() if offer.issued_at else None,"expires_at":offer.expires_at.isoformat() if offer.expires_at else None,"terms":json.loads(offer.conditions_json or "[]")},"application_status":app.current_status,"status_version":app.status_version}


@router.get("/admissions/{application_id}/class-allocation-options")
def class_allocation_options(application_id: str, ctx=Depends(auth), s=Depends(db)):
    _staff(s, ctx, "view_application")
    app = s.get(D.Application, application_id)
    if not app or app.tenant_id != ctx["tenant_id"]: raise HTTPException(404, "Application not found")
    _assert_application_scope(app, ctx)
    preference_ids = [row.program_id for row in s.query(D.ApplicationPreference).filter_by(application_id=app.id).order_by(D.ApplicationPreference.preference_rank).all()]
    if app.selected_program_id and app.selected_program_id not in preference_ids: preference_ids.insert(0, app.selected_program_id)
    programs = [row for row in s.query(D.Program).filter(D.Program.tenant_id == app.tenant_id,
                                                          D.Program.id.in_(preference_ids)).all()] if preference_ids else []
    sections = [row for row in s.query(D.Section).filter_by(tenant_id=app.tenant_id).all() if row.dept_id in {program.dept_id for program in programs}]
    cycle = s.get(D.AdmissionCycle, app.cycle_id) if app.cycle_id else None
    campuses = list(dict.fromkeys([value for value in (app.campus, cycle.campus if cycle else "") if value]))
    setup_required = bool(programs) and not sections
    return {"programmes": [{"id": row.id, "name": row.name, "dept_id": row.dept_id} for row in programs],
            "sections": [{"id": row.id, "code": row.section_code, "dept_id": row.dept_id, "term": row.term} for row in sections],
            "campuses": campuses,
            "setup_required": setup_required,
            "setup_message": ("No class sections exist for the applicant's programme department. "
                              "Create course offerings and class sections in Academics before completing admission allocation.")
                             if setup_required else ""}


@router.post("/admissions/{application_id}/class-allocation")
def complete_class_allocation(application_id: str, body: FinalClassAllocationIn, ctx=Depends(auth), s=Depends(db)):
    _staff(s, ctx, "recommend_offer")
    existing = s.get(D.Application, application_id)
    if not existing or existing.tenant_id != ctx["tenant_id"]: raise HTTPException(404, "Application not found")
    if existing.status_version != body.expected_status_version: raise HTTPException(409, "Application changed; reload")
    app, student, email_sent, email_note = provision_student_after_offer_acceptance(
        s, ctx, application_id, body.program_id, body.campus, body.section_id, body.group_name,
    )
    return {"application": application_payload(s, app), "student_id": student.id, "roll_no": student.roll_no,
            "email_sent": email_sent, "email_note": email_note}

@router.post("/admissions/applicant/{application_id}/offer/{response}")
def respond_to_offer(application_id:str,response:str,body:EligibilityEvaluateIn,x_applicant_access_token:str=Header(default=""),s=Depends(db)):
    app,token=_token_application(s,application_id,x_applicant_access_token);expire_offers(s,{"sub":"system","tenant_id":app.tenant_id,"office_n":15,"scope_level":"global","auth_level":"system"});app=s.get(D.Application,app.id);offer=s.query(D.AdmissionOffer).filter_by(application_id=app.id,status="ISSUED").first()
    if not offer or app.current_status != "OFFERED":raise HTTPException(409,"No active offer")
    if app.status_version != body.expected_status_version:raise HTTPException(409,"Application changed; reload")
    ctx={"sub":f"applicant-token:{token.id}","tenant_id":app.tenant_id,"office_n":0,"scope_level":"individual","auth_level":"token"}
    if response == "accept":offer.status="ACCEPTED";offer.accepted_at=now_utc();action="accept_offer"
    elif response == "decline":
        offer.status="DECLINED";offer.declined_at=now_utc();allocation=s.get(D.AdmissionSeatAllocation,offer.allocation_id);release_allocation(s,ctx,allocation,"Applicant declined offer");action="decline_offer"
    else:raise HTTPException(422,"Invalid offer response")
    s.commit();app=transition_application(s,ctx,app.id,action,app.status_version,f"Applicant {response}ed offer",skip_capability=True)
    email_sent = False
    if response == "accept":
        sync_admission_service_requests(s, app)
        s.commit()
    write_audit(s,ctx["sub"],"Applicant",0,f"admission.offer.{response}",f"application:{app.id}","OFFERED",app.current_status,offer.offer_no,"token");return {"application_status":app.current_status,"status_version":app.status_version,"email_sent":email_sent}


@router.post("/admissions/{application_id}/fees/resolve")
def resolve_admission_fees(application_id: str, body: FeeResolutionIn, ctx=Depends(auth), s=Depends(db)):
    app=resolve_fees(s,ctx,application_id,body.expected_status_version,body.fee_structure_id,parse_datetime(body.due_date));return {"application":_application_payload(app)}


@router.post("/admissions/{application_id}/invoice")
def issue_admission_invoice(application_id: str, body: ApplicantInvoiceIn, ctx=Depends(auth), s=Depends(db)):
    app,invoice,challan=issue_applicant_invoice(s,ctx,application_id,body.expected_status_version,parse_datetime(body.due_date));return {"application":_application_payload(app),"invoice_id":invoice.id,"challan_no":challan.challan_no if challan else None}


@router.post("/admissions/{application_id}/payments")
def record_admission_payment(application_id: str, body: ApplicantPaymentIn, ctx=Depends(auth), s=Depends(db)):
    app,payment=record_applicant_payment(s,ctx,application_id,body.expected_status_version,body.amount,body.reference,body.method,body.challan_id);return {"application":_application_payload(app),"payment_id":payment.id}


@router.post("/admissions/{application_id}/payments/{payment_id}/verify")
def verify_admission_payment(application_id: str, payment_id: str, body: PaymentVerificationIn, ctx=Depends(auth), s=Depends(db)):
    app,payment=verify_payment(s,ctx,application_id,payment_id,body.expected_status_version,body.status,body.note);return {"application":_application_payload(app),"payment_status":payment.status}


@router.post("/admissions/{application_id}/finance/clear")
def clear_admission_finance(application_id: str, body: FinalAdmissionIn, ctx=Depends(auth), s=Depends(db)):
    app,row=clear_finance(s,ctx,application_id,body.expected_status_version);return {"application":_application_payload(app),"clearance":{"status":row.finance_status,"balance":row.balance}}


@router.post("/admissions/{application_id}/final-approval")
def request_admission_final_approval(application_id: str, body: FinalAdmissionIn, ctx=Depends(auth), s=Depends(db)):
    app,wf=request_final_approval(s,ctx,application_id,body.expected_status_version);return {"application":_application_payload(app),"workflow_id":wf.id}


@router.post("/admissions/{application_id}/final-approval/complete")
def complete_admission_final_approval(application_id: str, body: FinalAdmissionIn, ctx=Depends(auth), s=Depends(db)):
    app=complete_final_approval(s,ctx,application_id,body.expected_status_version);return {"application":_application_payload(app)}


@router.get("/admissions/{application_id}/ready-to-admit")
def admission_ready_to_admit(application_id: str, ctx=Depends(auth), s=Depends(db)):
    _staff(s,ctx,"view_assessment");return checklist(s,ctx,application_id)


@router.post("/admissions/{application_id}/convert")
def convert_admission_to_student(application_id: str, body: ConvertApplicantIn, ctx=Depends(auth), s=Depends(db)):
    conversion,student=convert_to_student(s,ctx,application_id,body.expected_status_version);return {"conversion_id":conversion.id,"student_id":student.id,"roll_no":student.roll_no}


@router.get("/admissions/applicant/{application_id}/finance")
def applicant_finance(application_id: str, x_applicant_access_token: str=Header(default=""), s=Depends(db)):
    app,_=_token_application(s,application_id,x_applicant_access_token);invoice=s.query(D.FeeInvoice).filter_by(application_id=app.id,invoice_type="admission_fee").first();assignments=s.query(D.ApplicantFeeAssignment).filter_by(application_id=app.id).all();challan=s.query(D.AdmissionChallan).filter_by(invoice_id=invoice.id).first() if invoice else None;clearance=s.query(D.AdmissionFinanceClearance).filter_by(application_id=app.id).first()
    return {"application_status":app.current_status,"invoice":None if not invoice else {"id":invoice.id,"amount":invoice.amount,"paid":invoice.paid,"balance":invoice.amount-invoice.paid,"status":invoice.status,"due_date":invoice.due_date.isoformat() if invoice.due_date else None},"components":[{"name":x.component_name,"amount":x.amount,"waived":x.waived_amount} for x in assignments],"challan":None if not challan else {"number":challan.challan_no,"amount":challan.amount,"status":challan.status,"due_at":challan.due_at.isoformat() if challan.due_at else None},"finance_clearance":clearance.finance_status if clearance else "PENDING"}


@router.get("/admissions")
def list_applications(ctx=Depends(auth), s=Depends(db)):
    if not _can(ctx, "view"):
        raise HTTPException(403, "Not authorized to view admissions")
    rows = (s.query(D.Application)
            .filter(D.Application.tenant_id == ctx.get("tenant_id"))
            .order_by(desc(D.Application.score)).all())
    return {
        "applications": [_application_payload(application) for application in rows],
        "can_verify": _can(ctx, "complete_document_verification"),
        "can_offer": _can(ctx, "issue_offer"),
    }


@router.post("/admissions/decide")
def decide_application(body: LegacyAdmissionDecisionIn, ctx=Depends(auth), s=Depends(db)):
    application = legacy_decision(s, ctx, body.application_id, body.action, body.expected_status_version)
    return {"status": application.status, "current_status": application.current_status,
            "status_version": application.status_version,
            "decision": {"outcome": "ALLOW", "reason": "Transition applied", "authority": "Guarded"}}


@router.post("/admissions/{application_id}/actions")
def apply_admission_action(application_id: str, body: AdmissionActionIn, ctx=Depends(auth), s=Depends(db)):
    if body.action == "request_correction" and not body.reason.strip():
        raise HTTPException(422, "Describe the corrections required before returning the application to the applicant")
    if body.action == "complete_document_verification":
        application = s.get(D.Application, application_id)
        if not application or application.tenant_id != ctx["tenant_id"]:
            raise HTTPException(404, "Application not found")
        _assert_application_scope(application, ctx)
        completeness = document_completeness(s, application)
        if not completeness["complete"]:
            raise HTTPException(409, "All mandatory documents must be uploaded before verification")
        for document in s.query(D.ApplicationDocument).filter_by(application_id=application.id).all():
            document.verification_status = "verified"
        s.flush()
    application = transition_application(s, ctx, application_id, body.action,
                                         body.expected_status_version, body.reason)
    return _application_payload(application)
