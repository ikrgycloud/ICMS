"""Isolated workbook/template/preview contract tests. No production data is used."""
import asyncio
import io
import sys
import unittest
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from isolated_test_environment import prepare
prepare(demo=True)
from fastapi import FastAPI, Depends, HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel, Field
from core import auth
from excel_workbook import workbook, read_workbook
from excel_import_api import router, creation_routes, resource


class BookIn(BaseModel):
    title: str = Field(min_length=2)
    copies: int = Field(ge=1)
    isbn: str = ''
    active: bool = True
    tags: list[str] = []


class LineIn(BaseModel):
    fee_head_id: str
    amount: float = Field(gt=0)


class StructureIn(BaseModel):
    name: str
    lines: list[LineIn] = Field(min_length=1)


class ExcelTests(unittest.TestCase):
    def setUp(self):
        self.app = FastAPI()
        self.ctx = {'sub': 'test', 'tenant_id': 't_main', 'office_n': 19}
        self.created = []
        @self.app.post('/api/library/books')
        def create_book(body: BookIn, ctx=Depends(auth)):
            if ctx['office_n'] != 19:
                raise HTTPException(403, 'Library officer required')
            self.created.append(body.model_dump()); return {'id': len(self.created)}
        @self.app.post('/api/fee-structures/{parent_id}/children')
        def create_fee_structure(parent_id: str, body: StructureIn, ctx=Depends(auth)):
            return {'id': parent_id}
        @self.app.post('/api/finance/pay')
        def execute_payment():
            return {'paid': True}
        self.app.include_router(router)
        self.app.dependency_overrides[auth] = lambda: self.ctx
        self.client = TestClient(self.app)
        self.items = self.client.get('/api/excel-import/catalog').json()['resources']
        self.book = next(item for item in self.items if item['label'] == 'Book')

    def tearDown(self):
        self.client.close()

    def filled(self, item, values):
        response = self.client.get(f"/api/excel-import/{item['id']}/template")
        self.assertEqual(response.status_code, 200, response.text)
        sheets = read_workbook(response.content)
        headers = [c['key'] for c in item['columns']]
        meta = [[cells.get(0), cells.get(1)] for _, cells in sheets['ICMS Template']]
        return workbook({'Data': [headers] + [[row.get(key, '') for key in headers] for row in values], 'ICMS Template': meta})

    def preview(self, item, data):
        return self.client.post(f"/api/excel-import/{item['id']}/preview", files={'file': ('filled.xlsx', data, 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')})

    def test_real_xlsx_template_all_fields_and_no_creation_during_preview(self):
        data = self.filled(self.book, [{'title': 'Test book', 'copies': 3, 'isbn': '0012345', 'active': 'false', 'tags': '["science"]'}])
        self.assertTrue(data.startswith(b'PK'))
        response = self.preview(self.book, data)
        self.assertEqual(response.status_code, 200, response.text)
        row = response.json()['rows'][0]
        self.assertEqual(row['row'], 2)
        self.assertEqual(row['body'], {'title': 'Test book', 'copies': 3, 'isbn': '0012345', 'active': False, 'tags': ['science']})
        self.assertEqual(self.created, [])
        self.assertEqual(self.client.post('/api' + row['path'], json=row['body']).status_code, 200)
        self.assertEqual(len(self.created), 1)
        self.ctx['office_n'] = 10
        self.assertEqual(self.client.post('/api' + row['path'], json=row['body']).status_code, 403)

    def test_required_numeric_json_and_duplicate_rows_report_excel_numbers(self):
        values = [{'title': 'Valid book', 'copies': 1}, {'title': 'Valid book', 'copies': 1}, {'title': 'Missing copies'}, {'title': 'Invalid number', 'copies': -1}, {'title': 'Invalid array', 'copies': 1, 'tags': 'science'}]
        result = self.preview(self.book, self.filled(self.book, values)).json()
        self.assertEqual((result['valid'], result['invalid']), (1, 4))
        self.assertEqual([row['row'] for row in result['rows']], [2, 3, 4, 5, 6])
        self.assertTrue(all('body' not in row for row in result['rows'][1:]))

    def test_nested_array_parent_identifiers_and_invalid_parent(self):
        item = next(item for item in self.items if item['label'] == 'Fee structure')
        data = self.filled(item, [{'name': 'Fees', 'lines': '[{"fee_head_id":"head","amount":1200}]', 'path.parent_id': 'parent-001'}])
        row = self.preview(item, data).json()['rows'][0]
        self.assertEqual(row['path'], '/fee-structures/parent-001/children')
        self.assertEqual(row['body']['lines'][0]['amount'], 1200)
        bad = self.filled(item, [{'name': 'Fees', 'lines': '[{"fee_head_id":"head","amount":-1}]', 'path.parent_id': '../other'}])
        self.assertTrue(self.preview(item, bad).json()['invalid'])

    def test_wrong_template_changed_headers_and_empty_workbooks(self):
        item = next(item for item in self.items if item['label'] == 'Fee structure')
        data = self.filled(self.book, [{'title': 'Book', 'copies': 1}])
        self.assertEqual(self.preview(item, data).status_code, 422)
        self.assertEqual(self.preview(self.book, self.filled(self.book, [])).status_code, 422)
        sheets = read_workbook(data)
        meta = [[cells.get(0), cells.get(1)] for _, cells in sheets['ICMS Template']]
        changed = workbook({'Data': [['Wrong heading'], ['Book']], 'ICMS Template': meta})
        self.assertEqual(self.preview(self.book, changed).status_code, 422)

    def test_formulas_row_limits_and_invalid_zip_rejected(self):
        data = self.filled(self.book, [{'title': 'Book', 'copies': 1}])
        out = io.BytesIO()
        with ZipFile(io.BytesIO(data)) as source, ZipFile(out, 'w', ZIP_DEFLATED) as target:
            for entry in source.infolist():
                content = source.read(entry.filename)
                if entry.filename == 'xl/worksheets/sheet1.xml':
                    content = content.replace(b'<c r="A2" t="inlineStr">', b'<c r="A2" t="inlineStr"><f>1+1</f>')
                target.writestr(entry.filename, content)
        self.assertEqual(self.preview(self.book, out.getvalue()).status_code, 422)
        self.assertEqual(self.preview(self.book, b'not excel').status_code, 422)
        many = self.filled(self.book, [{'title': f'Book {i}', 'copies': 1} for i in range(201)])
        self.assertEqual(self.preview(self.book, many).status_code, 422)

    def test_catalog_requires_auth_and_excludes_non_creation_actions(self):
        self.assertEqual(len(self.items), 2)
        self.app.dependency_overrides.clear()
        self.assertEqual(self.client.get('/api/excel-import/catalog').status_code, 401)

    def test_excel_shared_strings_and_date_cells(self):
        data = workbook({'Data': [['Label', 'Joining date'], ['Test', '2026-12-02']]})
        out = io.BytesIO()
        with ZipFile(io.BytesIO(data)) as source, ZipFile(out, 'w', ZIP_DEFLATED) as target:
            for entry in source.infolist():
                content = source.read(entry.filename)
                if entry.filename == 'xl/worksheets/sheet1.xml':
                    content = content.replace(b'<c r="A2" t="inlineStr"><is><t xml:space="preserve">Test</t></is></c>', b'<c r="A2" t="s"><v>0</v></c>')
                    content = content.replace(b'<c r="B2" t="inlineStr"><is><t xml:space="preserve">2026-12-02</t></is></c>', b'<c r="B2" s="0"><v>46358</v></c>')
                target.writestr(entry.filename, content)
            target.writestr('xl/sharedStrings.xml', '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><si><t>001234</t></si></sst>')
            target.writestr('xl/styles.xml', '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><cellXfs count="1"><xf numFmtId="14"/></cellXfs></styleSheet>')
        cells = read_workbook(out.getvalue())['Data'][1][1]
        self.assertEqual(cells[0], '001234')
        self.assertEqual(cells[1], '2026-12-02')

    def test_employee_onboarding_document_filenames_and_custom_salary_names(self):
        from main import app
        from excel_import_api import preview_rows, EMPLOYEE_REQUIRED, template
        from starlette.requests import Request
        identifier, route = next((key, route) for key, route in creation_routes(app).items() if route.name == 'faculty_onboarding')
        item = resource(route, identifier)
        response = template(identifier, Request({'type': 'http', 'app': app}), self.ctx)
        meta = [[cells.get(0), cells.get(1)] for _, cells in read_workbook(response.body)['ICMS Template']]
        values = {f'details.{key}': 'Test value' for key in EMPLOYEE_REQUIRED}
        values.update({'name': 'Test Employee', 'email': 'test@example.test', 'phone': '9000000000', 'office_n': 19, 'password': 'Test-Password-123', 'details.basic_salary': 20000, 'details.gross_salary': 23000, 'details.hra': 3000, 'details.salary_component_labels.hra': 'Travel allowance', 'files.photograph': 'photo.png'})
        keys = [col['key'] for col in item['columns']]
        data = workbook({'Data': [keys, [values.get(key, '') for key in keys]], 'ICMS Template': meta})
        missing = asyncio.run(preview_rows(data, route, item, {}))
        self.assertEqual(missing['invalid'], 1)
        self.assertIn('photo.png', missing['rows'][0]['errors'][0])
        result = asyncio.run(preview_rows(data, route, item, {'photo.png': {'filename': 'photo.png', 'content_type': 'image/png', 'data': 'cG5n'}}))
        self.assertEqual(result['valid'], 1, result)
        body = result['rows'][0]['body']
        self.assertEqual(body['details']['salary_component_labels']['hra'], 'Travel allowance')
        self.assertEqual(body['documents'][0]['kind'], 'photograph')

    def test_all_real_creation_templates_build(self):
        from main import app
        routes = creation_routes(app)
        self.assertGreater(len(routes), 100)
        from excel_import_api import template
        from starlette.requests import Request
        request = Request({'type': 'http', 'app': app})
        for identifier, route in routes.items():
            with self.subTest(route=route.path):
                item = resource(route, identifier)
                self.assertTrue(item['columns'])
                keys = [col['key'] for col in item['columns']]
                self.assertEqual(len(keys), len(set(keys)))
                response = template(identifier, request, self.ctx)
                sheets = read_workbook(response.body)
                self.assertEqual(list(sheets['Data'][0][1].values()), [col['label'] for col in item['columns']])

    def test_payroll_template_has_salary_run_inputs_and_validates_month(self):
        from main import app
        from excel_import_api import preview_rows, template
        from starlette.requests import Request
        identifier, route = next((key, route) for key, route in creation_routes(app).items() if route.name == 'create_payroll_run')
        item = resource(route, identifier)
        self.assertEqual(item['group'], 'HR & payroll')
        self.assertEqual([col['key'] for col in item['columns']], ['payroll_month', 'run_name'])
        response = template(identifier, Request({'type': 'http', 'app': app}), self.ctx)
        meta = [[cells.get(0), cells.get(1)] for _, cells in read_workbook(response.body)['ICMS Template']]
        data = workbook({'Data': [['payroll_month', 'run_name'], ['2026-12', ''], ['2026-13', 'Invalid month'], ['2027-01', 'January payroll']], 'ICMS Template': meta})
        result = asyncio.run(preview_rows(data, route, item, {}))
        self.assertEqual((result['valid'], result['invalid']), (2, 1))
        self.assertEqual(result['rows'][0]['body'], {'payroll_month': '2026-12'})
        self.assertEqual(result['rows'][2]['body'], {'payroll_month': '2027-01', 'run_name': 'January payroll'})
        self.assertEqual(result['rows'][0]['path'], '/portal/payroll/runs')

    def test_human_form_headings_and_repeating_fee_lines(self):
        from excel_import_api import template, resource
        from starlette.requests import Request
        identifier, route = next((key, route) for key, route in creation_routes(self.app).items() if route.name == 'create_fee_structure')
        item = resource(route, identifier)
        response = template(identifier, Request({'type': 'http', 'app': self.app}), self.ctx)
        sheets = read_workbook(response.body, include_sheets={'Data', 'ICMS Template', 'Rows 1', 'Form fields'})
        self.assertIn('Rows 1', sheets)
        self.assertIn('Form fields', sheets)
        metadata = [[cells.get(0), cells.get(1)] for _, cells in sheets['ICMS Template']]
        headers = [col['label'] for col in item['columns']]
        values = {'name': 'Tuition', 'path.parent_id': 'parent-1'}
        data = [[values.get(col['key'], '') for col in item['columns']]]
        repeating = item['repeating_sections'][0]
        child_headers = ['data_row'] + [col['label'] for col in repeating['columns']]
        content = workbook({'Data': [headers] + data, 'Rows 1': [child_headers, [2, 'head-1', 1000], [2, 'head-2', 500]], 'ICMS Template': metadata})
        result = self.preview(item, content).json()
        self.assertEqual(result['valid'], 1, result)
        self.assertEqual(result['rows'][0]['body']['lines'], [{'fee_head_id': 'head-1', 'amount': 1000}, {'fee_head_id': 'head-2', 'amount': 500}])
        invalid = workbook({'Data': [headers] + data, 'Rows 1': [child_headers, [99, 'head-1', 1000]], 'ICMS Template': metadata})
        self.assertEqual(self.preview(item, invalid).status_code, 422)
        values['lines'] = '[{"fee_head_id":"head","amount":100}]'
        conflict = workbook({'Data': [headers, [values.get(col['key'], '') for col in item['columns']]], 'Rows 1': [child_headers, [2, 'head-1', 1000]], 'ICMS Template': metadata})
        self.assertEqual(self.preview(item, conflict).json()['invalid'], 1)

    def test_primitive_lists_accept_one_excel_value_per_row(self):
        identifier, route = next((key, route) for key, route in creation_routes(self.app).items() if route.name == 'create_book')
        from excel_import_api import template
        from starlette.requests import Request
        item = resource(route, identifier)
        response = template(identifier, Request({'type': 'http', 'app': self.app}), self.ctx)
        sheets = read_workbook(response.body)
        metadata = [[cells.get(0), cells.get(1)] for _, cells in sheets['ICMS Template']]
        section = next(section for section in item['repeating_sections'] if section['key'] == 'tags')
        self.assertTrue(section['primitive'])
        values = {'title': 'Scientific book', 'copies': 2}
        content = workbook({'Data': [[col['label'] for col in item['columns']], [values.get(col['key'], '') for col in item['columns']]],
            section['sheet']: [['data_row', section['columns'][0]['label']], [2, 'science'], [2, 'engineering']], 'ICMS Template': metadata})
        result = self.preview(item, content).json()
        self.assertEqual(result['valid'], 1, result)
        self.assertEqual(result['rows'][0]['body']['tags'], ['science', 'engineering'])

    def test_actual_form_labels_and_schema_field_coverage(self):
        from main import app
        from excel_import_api import form_columns, resolve
        for identifier, route in creation_routes(app).items():
            item = resource(route, identifier)
            columns, adapter = form_columns(route)
            keys = {col['key'] for col in columns}
            schema = adapter.json_schema()
            expected = set()
            def leaves(node, prefix=''):
                node = resolve(node, schema.get('$defs', {}))
                if node.get('properties'):
                    for key, child in node['properties'].items():
                        leaves(child, prefix + '.' + key if prefix else key)
                else:
                    expected.add(prefix or 'body_json')
            leaves(schema)
            if route.name != 'faculty_onboarding' and route.body_field.type_ is not dict:
                self.assertTrue(expected <= keys, (route.path, expected - keys))
            labels = [col['label'] for col in columns]
            self.assertEqual(len(labels), len(set(labels)), route.path)
            if route.name == 'create_book':
                self.assertEqual(next(col['label'] for col in columns if col['key'] == 'copies_total'), 'Number of copies')
            if route.name == 'faculty_onboarding':
                self.assertEqual({section['key'] for section in item['repeating_sections']}, {'details.qualifications', 'details.previous_employment'})
                self.assertEqual(next(col['label'] for col in columns if col['key'] == 'name'), 'Full name')


if __name__ == '__main__':
    unittest.main()
