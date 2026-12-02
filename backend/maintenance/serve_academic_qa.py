"""Dedicated temporary college with existing synthetic test-role fixtures."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from isolated_test_environment import prepare
root = prepare(demo=True)
from database import seed, TENANT, SessionLocal
seed()
from institutes import ensure_registry, ControlSession, institute_context, InstituteIn, create_institute
from institute_models import Institute
from models import User, OrgScope
import domain_models as D
import provision_workflow_demo as fixtures
from provision_workflow_demo import put, DEPTS, make_people, academics
ensure_registry()
with ControlSession() as session:
    admin = session.query(User).filter_by(role='Super Admin').one()
    ctx = {'sub': admin.id, 'tenant_id': admin.tenant_id, 'office_n': 28, 'role': 'Super Admin', 'auth_level': 'mfa'}
result = create_institute(InstituteIn(name='ICMS-QA-2026-1129 Test Institute', location='Synthetic QA Campus'), ctx)
with ControlSession() as session:
    institute = session.get(Institute, result['institute']['id'])
with institute_context(institute), SessionLocal() as session:
    for code, name in DEPTS:
        put(session, D.Department, 'demo_dept_' + code, code=code, name=name, campus=institute.name, school_id='school_institute', status='active')
        put(session, OrgScope, 'scope_demo_dept_' + code, level='department', name=name, parent_id='scope_institute')
    session.commit()
roles = make_people(institute, ctx)
academics(institute, roles, 32)
print('QA_READY: dedicated temporary college, synthetic roles, 32 baseline students; no worker or providers', flush=True)
from main import app
app.router.on_startup.clear()
import uvicorn
uvicorn.run(app, host='127.0.0.1', port=8937)
