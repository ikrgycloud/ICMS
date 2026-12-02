"""Explicit, idempotent curriculum setup for a selected demonstration institute.

Dry run by default. Uses only courses already assigned to the named programme;
does not create courses, change existing versions or imply academic approval.
"""
import argparse
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path
from uuid import uuid4
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sqlalchemy.orm import Session
from institutes import ControlSession, institute_context, institute_engine
from institute_models import Institute
from core import write_audit
import domain_models as D


def seed(institute_id, program_code, apply=False):
    with ControlSession() as registry:
        institute = registry.get(Institute, institute_id)
        if not institute or institute.status != 'active' or 'demo' not in institute.name.lower():
            raise ValueError('Select an active demonstration institute explicitly')
    result = []
    with institute_context(institute), Session(institute_engine(institute)) as session:
        program = session.query(D.Program).filter_by(code=program_code).one()
        courses = session.query(D.Course).filter_by(program_id=program.id, dept_id=program.dept_id).order_by(D.Course.code).all()
        for term, parity in [('Odd Semester', 1), ('Even Semester', 0)]:
            existing = session.query(D.CurriculumVersion).filter_by(tenant_id=program.tenant_id,
                program_id=program.id, effective_term=term, status='effective').first()
            if existing:
                result.append({'term': term, 'status': 'existing', 'id': existing.id})
                continue
            selected = [course for course in courses if course.semester and course.semester % 2 == parity]
            if not selected:
                result.append({'term': term, 'status': 'no_matching_courses'})
                continue
            snapshot = [{'id': c.id, 'code': c.code, 'title': c.title, 'credits': c.credits, 'semester': c.semester} for c in selected]
            if not apply:
                result.append({'term': term, 'status': 'would_create', 'courses': len(snapshot)})
                continue
            previous = session.query(D.CurriculumVersion).filter_by(tenant_id=program.tenant_id, program_id=program.id, effective_term=term).all()
            row = D.CurriculumVersion(id=uuid4().hex[:12], tenant_id=program.tenant_id, program_id=program.id,
                regulation='DEMO-2026', effective_term=term, version=max([v.version for v in previous] or [0]) + 1,
                status='effective', snapshot_json=json.dumps(snapshot), created_by='demo_setup', effective_at=datetime.utcnow())
            session.add(row)
            session.flush()
            session.add(D.CurriculumSnapshot(id=uuid4().hex[:12], tenant_id=program.tenant_id,
                curriculum_version_id=row.id, course_set_json=json.dumps(snapshot),
                checksum=hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()))
            write_audit(session, 'demo_setup', 'User-requested demo setup', 28, 'demo.curriculum.create',
                f'curriculum_version:{row.id}', '', 'effective',
                f'Demonstration data requested for {program.code}; term={term}; not an institutional approval', commit=False)
            result.append({'term': term, 'status': 'created', 'id': row.id, 'courses': len(snapshot)})
        if apply:
            session.commit()
    return {'institute': institute.name, 'programme': program_code, 'applied': apply, 'versions': result}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--institute', required=True)
    parser.add_argument('--program-code', required=True)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    print(json.dumps(seed(args.institute, args.program_code, args.apply), indent=2))
