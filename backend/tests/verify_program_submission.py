"""Exercise the real legacy Create Programme entry point; rollback all test data."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sqlalchemy.orm import Session
from fastapi import HTTPException
from institutes import ControlSession, institute_engine, institute_context
from institute_models import Institute
from models import User, Notification
import domain_models as D
from domain_api import (create_programme, ProgramIn, decide_program_proposal, AcademicProposalTransitionIn,
                        program_proposals, list_programmes)
from governance_api import assess_program, ProgramAssessmentIn


def main():
    with ControlSession() as registry:
        institute = registry.query(Institute).filter_by(code="INST482721F8DA").one()
        engine = institute_engine(institute)
    with institute_context(institute), engine.connect() as connection:
        transaction = connection.begin()
        s = Session(bind=connection)
        s.commit = s.flush
        try:
            def ctx(user):
                return dict(sub=user.id, tenant_id=user.tenant_id, office_n=user.office_n,
                            scope_ref=user.scope_ref, scope_level=user.scope_level, role=user.role)
            hod = s.query(User).filter_by(username="demo_hod").first()
            if not hod:
                hod = s.query(User).filter(User.office_n == 10).order_by(User.id).first()
            dean = s.query(User).filter_by(office_n=6, status="active").first()
            hctx, dctx = ctx(hod), ctx(dean)
            dept = s.query(D.StaffMember).filter_by(user_id=hod.id).one().dept_id
            before = s.query(D.Program).count()
            result = create_programme(ProgramIn(department_id=dept, code="VERIFY-PROGRAM", name="Verification Program",
                duration_years=4, effective_term="2027-Odd", rationale="Rolled-back source-to-Dean submission check"), hctx, s)
            proposal = result["proposal"]
            assert proposal["state"] == "SUBMITTED"
            assert s.query(D.Program).count() == before, "An unapproved programme must not be materialized"
            assert any(p["id"] == proposal["id"] for p in program_proposals(dctx, s)["proposals"])
            assert s.query(Notification).filter_by(user_id=dean.id, title="Programme proposal awaiting decision").first()
            # Department choices and the direct creation endpoint must share scope.
            assert {d["id"] for d in list_programmes(hctx, s)["departments"]} == {dept}
            other = s.query(D.Department).filter(D.Department.id != dept).first()
            try:
                create_programme(ProgramIn(department_id=other.id, code="VERIFY-WRONG", name="Wrong Department", duration_years=4, effective_term="2027-Odd", rationale="Must reject"), hctx, s)
                raise AssertionError("Cross-department programme creation was accepted")
            except HTTPException as error:
                assert error.status_code in {403, 404}
            assess_program(ProgramAssessmentIn(proposal_id=proposal["id"], capacity=60, intake=40, faculty_workload=4,
                faculty_ready=True, infrastructure_ready=True), dctx, s)
            approved = decide_program_proposal(proposal["id"], "approve",
                AcademicProposalTransitionIn(expected_status_version=proposal["status_version"], reason="Feasibility confirmed"), dctx, s)["proposal"]
            assert approved["state"] == "APPROVED" and approved["implementation_ref"]
            assert s.query(D.Program).count() == before + 1
            assert s.get(D.Program, approved["implementation_ref"]).dept_id == dept
            print("PASS: Create Programme submits to Dean, stays out of the master until approved, notifies the Dean, restricts HOD department choices, and materializes once on approval. ALL verification changes rolled back.")
        finally:
            s.close()
            transaction.rollback()


if __name__ == "__main__":
    main()
