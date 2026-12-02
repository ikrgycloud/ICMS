"""Run directly: .venv-audit/Scripts/python backend/tests/test_campus_facilities.py."""
import os
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from isolated_test_environment import prepare
prepare(demo=True)
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from models import Base, OrgScope
import domain_models as D
from core import auth, db
from campus_facilities_api import router


class FacilitiesTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.session = Session(self.engine)
        self.session.add_all([OrgScope(id='campus-a', tenant_id='t_main', level='campus', name='Campus A'), OrgScope(id='campus-b', tenant_id='t_main', level='campus', name='Campus B'),
            D.Department(id='dept-a', tenant_id='t_main', campus='Campus A', name='Computer Science', code='CSE', status='active'),
            D.Department(id='dept-b', tenant_id='t_main', campus='Campus B', name='Other campus department', code='ECE', status='active')])
        self.session.commit()
        self.ctx = {'sub': 'test-head', 'office_n': 3, 'tenant_id': 't_main', 'scope_level': 'campus', 'scope_ref': 'campus-a'}
        app = FastAPI(); app.include_router(router)
        app.dependency_overrides[auth] = lambda: self.ctx
        app.dependency_overrides[db] = lambda: self.session
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close(); self.session.close(); self.engine.dispose()

    def create(self):
        response = self.client.post('/api/campus-facilities/buildings', json={'code': 'A', 'name': 'Academic Block', 'floors': 3})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()['id']

    def test_create_update_assign_and_counts(self):
        bid = self.create()
        room = {'number': '101', 'floor': 1, 'kind': 'Classroom', 'capacity': 60, 'department_id': 'dept-a'}
        response = self.client.post(f'/api/campus-facilities/buildings/{bid}/rooms', json=room)
        self.assertEqual(response.status_code, 201, response.text)
        rid = response.json()['id']
        room.update(number='102', capacity=45, department_id=None)
        self.assertEqual(self.client.put(f'/api/campus-facilities/buildings/{bid}/rooms/{rid}', json=room).status_code, 200)
        response = self.client.put(f'/api/campus-facilities/buildings/{bid}', json={'code': 'B', 'name': 'Renamed Block', 'floors': 2})
        self.assertEqual(response.status_code, 200, response.text)
        data = self.client.get('/api/campus-facilities').json()
        self.assertEqual(data['summary'], {'buildings': 1, 'rooms': 1, 'assigned_rooms': 0, 'capacity': 45})
        self.assertEqual(data['buildings'][0]['name'], 'Renamed Block')
        self.assertEqual(data['rooms'][0]['number'], '102')
        self.assertEqual([d['id'] for d in data['departments']], ['dept-a'])

    def test_invalid_duplicate_and_floor_changes(self):
        bid = self.create()
        self.assertEqual(self.client.post('/api/campus-facilities/buildings', json={'code': 'a', 'name': 'Duplicate'}).status_code, 409)
        room = {'number': '201', 'floor': 2, 'department_id': 'dept-b'}
        url = f'/api/campus-facilities/buildings/{bid}/rooms'
        self.assertEqual(self.client.post(url, json=room).status_code, 422)
        room['department_id'] = 'dept-a'
        self.assertEqual(self.client.post(url, json=room).status_code, 201)
        self.assertEqual(self.client.post(url, json=room).status_code, 409)
        room['number'] = '999'; room['floor'] = 3
        self.assertEqual(self.client.post(url, json=room).status_code, 422)
        self.assertEqual(self.client.put(f'/api/campus-facilities/buildings/{bid}', json={'code': 'A', 'name': 'Academic Block', 'floors': 1}).status_code, 422)
        self.assertEqual(self.client.post('/api/campus-facilities/buildings', json={'code': ' ', 'name': 'Invalid'}).status_code, 422)

    def test_role_campus_and_tenant_isolation(self):
        bid = self.create()
        self.ctx['scope_ref'] = 'campus-b'
        self.assertEqual(self.client.get('/api/campus-facilities').json()['summary']['buildings'], 0)
        self.assertEqual(self.client.post(f'/api/campus-facilities/buildings/{bid}/rooms', json={'number': '001'}).status_code, 404)
        self.ctx['office_n'] = 10
        self.assertEqual(self.client.get('/api/campus-facilities').status_code, 403)
        self.assertEqual(self.client.post('/api/campus-facilities/buildings', json={'code': 'B', 'name': 'Unauthorized'}).status_code, 403)
        self.ctx.update(office_n=3, tenant_id='other-tenant')
        self.assertEqual(self.client.get('/api/campus-facilities').status_code, 403)

    def test_academic_room_options_and_saved_section_room(self):
        from student_sections_api import router as sections_router
        self.client.app.include_router(sections_router)
        bid = self.create()
        url = f'/api/campus-facilities/buildings/{bid}/rooms'
        assigned = self.client.post(url, json={'number': '101', 'department_id': 'dept-a', 'capacity': 60}).json()['id']
        shared = self.client.post(url, json={'number': '102', 'capacity': 40}).json()['id']
        self.session.add(D.Program(id='program-a', tenant_id='t_main', dept_id='dept-a', name='Computer Science', code='CSE', duration_years=4))
        self.session.add(D.Program(id='program-b', tenant_id='t_main', dept_id='dept-b', name='Other Program', code='OTHER', duration_years=4))
        self.session.commit()
        self.ctx.update(office_n=17, scope_level='department', scope_ref='dept-a')
        response = self.client.get('/api/campus-facilities/room-options?program_id=program-a')
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual({r['id'] for r in response.json()['rooms']}, {assigned, shared})
        self.assertEqual(self.client.get('/api/campus-facilities/room-options?program_id=program-b').status_code, 404)
        body = {'program_id': 'program-a', 'academic_year': '2026-27', 'term': 'Odd', 'semester': 1, 'code': 'A', 'room_id': assigned}
        response = self.client.post('/api/academics/student-sections', json=body)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['section']['room_id'], assigned)
        self.assertEqual(response.json()['section']['room'], 'A / 101')
        body.update(code='B', room_id='unregistered-room')
        self.assertEqual(self.client.post('/api/academics/student-sections', json=body).status_code, 422)

    def test_excel_rows_use_real_facilities_api_and_enforce_role(self):
        from excel_import_api import router as excel_router
        from excel_workbook import workbook, read_workbook
        self.client.app.include_router(excel_router)
        items = self.client.get('/api/excel-import/catalog').json()['resources']
        item = next(row for row in items if row['label'] == 'Building')
        template = self.client.get(f"/api/excel-import/{item['id']}/template")
        meta = [[cells.get(0), cells.get(1)] for _, cells in read_workbook(template.content)['ICMS Template']]
        keys = [col['key'] for col in item['columns']]
        values = {'code': 'XLS', 'name': 'Imported Academic Block', 'floors': 2}
        data = workbook({'Data': [keys, [values.get(key, '') for key in keys]], 'ICMS Template': meta})
        response = self.client.post(f"/api/excel-import/{item['id']}/preview", files={'file': ('buildings.xlsx', data)})
        self.assertEqual(response.status_code, 200, response.text)
        row = response.json()['rows'][0]
        self.assertEqual(self.session.query(D.CampusBuilding).count(), 0)
        response = self.client.post('/api' + row['path'], json=row['body'])
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(self.client.get('/api/campus-facilities').json()['summary']['buildings'], 1)
        self.assertEqual(self.client.post('/api' + row['path'], json=row['body']).status_code, 409)
        self.ctx['office_n'] = 10
        self.assertEqual(self.client.post('/api' + row['path'], json=row['body']).status_code, 403)

    def test_superadmin_can_manage_selected_institute_campuses(self):
        from tenancy_context import database_id
        self.ctx.update(office_n=28, role='Super Admin', scope_level='global', scope_ref='global')
        self.assertEqual(self.client.get('/api/campus-facilities').status_code, 403)
        token = database_id.set('selected-institute')
        try:
            response = self.client.get('/api/campus-facilities')
            self.assertEqual(response.status_code, 200, response.text)
            data = response.json()
            self.assertTrue(data['can_select_campus'])
            self.assertEqual({row['id'] for row in data['campuses']}, {'campus-a', 'campus-b'})
            response = self.client.post('/api/campus-facilities/buildings', json={'code': 'B', 'name': 'Science Block', 'floors': 2, 'campus_id': 'campus-b'})
            self.assertEqual(response.status_code, 201, response.text)
            bid = response.json()['id']
            room = {'number': '101', 'floor': 1, 'capacity': 30, 'department_id': 'dept-b'}
            response = self.client.post(f'/api/campus-facilities/buildings/{bid}/rooms', json=room)
            self.assertEqual(response.status_code, 201, response.text)
            rid = response.json()['id']
            room.update(number='102')
            self.assertEqual(self.client.put(f'/api/campus-facilities/buildings/{bid}/rooms/{rid}', json=room).status_code, 200)
            self.assertEqual(self.client.put(f'/api/campus-facilities/buildings/{bid}', json={'code': 'B', 'name': 'Updated Science Block', 'floors': 3}).status_code, 200)
            self.assertEqual(self.client.get('/api/campus-facilities?campus_id=campus-b').json()['summary']['rooms'], 1)
            self.assertEqual(self.client.get('/api/campus-facilities?campus_id=campus-a').json()['summary']['rooms'], 0)
            self.assertEqual(self.client.get('/api/campus-facilities?campus_id=outside-institute').status_code, 404)
            self.assertEqual(self.client.post('/api/campus-facilities/buildings', json={'code': 'X', 'name': 'Outside', 'campus_id': 'outside-institute'}).status_code, 404)
            self.ctx['role'] = 'System Administrator'
            self.assertEqual(self.client.get('/api/campus-facilities').status_code, 403)
        finally:
            database_id.reset(token)

    def test_campus_head_cannot_select_other_campus(self):
        response = self.client.get('/api/campus-facilities')
        self.assertFalse(response.json()['can_select_campus'])
        self.assertEqual([campus['id'] for campus in response.json()['campuses']], ['campus-a'])
        self.assertEqual(self.client.get('/api/campus-facilities?campus_id=campus-b').status_code, 403)
        self.assertEqual(self.client.post('/api/campus-facilities/buildings', json={'code': 'X', 'name': 'Other Campus', 'campus_id': 'campus-b'}).status_code, 403)

    def test_demo_is_idempotent_and_disabled_outside_demo(self):
        for _ in range(2):
            response = self.client.post('/api/campus-facilities/demo')
            self.assertEqual(response.status_code, 200, response.text)
        data = self.client.get('/api/campus-facilities').json()
        self.assertEqual(data['summary']['buildings'], 2)
        self.assertEqual(data['summary']['rooms'], 8)
        self.assertEqual(data['summary']['assigned_rooms'], 6)
        os.environ['DEMO_DATA_ENABLED'] = 'false'
        try:
            self.assertEqual(self.client.post('/api/campus-facilities/demo').status_code, 403)
        finally:
            os.environ['DEMO_DATA_ENABLED'] = 'true'


if __name__ == '__main__':
    unittest.main()
