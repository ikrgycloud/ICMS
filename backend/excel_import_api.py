"""Excel templates/previews derived from the same request models as creation APIs.

This router never executes creations: the UI submits validated rows to the
original routes so authentication, tenancy, RBAC, audit and workflows still run.
"""
import ast
import base64
import hashlib
import inspect
import json
import re
from pathlib import Path
import textwrap
from urllib.parse import quote, urlencode
from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import Response
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from core import auth
from excel_workbook import workbook, read_workbook, MAX_BYTES

router = APIRouter(prefix='/api/excel-import', tags=['Excel import'])
EXTRA_CREATIONS = {
    'faculty_onboarding', 'configure_seat_pool', 'configure_cycle_program',
    'superadmin_start_application', 'start_academic_rollover', 'raise_complaint',
    'schedule_mentoring_follow_up', 'request_hod_appointment', 'start_workflow',
    'initiate_chairman_request', 'start_transport_trip', 'assess_program',
    'set_faculty_availability', 'set_workload_rule', 'record_payment',
    'record_admission_payment', 'submit_offline_proof', 'evidence', 'comment',
}
EXCLUDED = {'create_razorpay_order', 'parent_create_razorpay_order', 'add_preference'}
MIME = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
EMPLOYEE_REQUIRED = set('father_name mother_name date_of_birth gender nationality permanent_address present_address state district city pin_code emergency_name emergency_phone emergency_relationship employment_type joining_date work_location salary_structure basic_salary gross_salary bank_holder bank_account ifsc bank_name'.split())
EMPLOYEE_FIELDS = '''employee_category father_name mother_name date_of_birth gender blood_group marital_status nationality alternate_phone permanent_address present_address state district city pin_code emergency_name emergency_phone emergency_relationship employment_type employment_status specialization joining_date reporting_manager probation offer_terms work_location work_state work_district work_city work_pin_code work_site contract_end_date agency_name agency_contact working_hours designation salary_structure basic_salary hra allowances gross_salary pf_applicable esi_applicable pan bank_holder bank_account ifsc bank_name subjects_expertise teaching_experience research_interests publications professional_memberships lab_capability academic_mentor net_set_gate certifications library_qualification library_systems technical_skills accounting_qualification accounting_systems hr_specialization trade trade_license assigned_area assigned_hostel shift driving_license license_expiry vehicle_class assigned_route stores_specialization security_training administrative_responsibilities'''.split()
DOCUMENT_KINDS = 'photograph aadhaar pan_card qualification experience relieving resume bank_proof appointment medical'.split()


def group_for(path):
    for prefix, group in [('/api/institutes', 'Institute setup & employees'), ('/api/campus-groups', 'Campus & colleges'), ('/api/campus-facilities', 'Buildings & rooms'), ('/api/admissions', 'Admissions'), ('/api/frontdesk', 'Front office'), ('/api/administration', 'Administration'), ('/api/administrative-', 'Administration'), ('/api/specialist', 'Administration'), ('/api/library', 'Library'), ('/api/transport', 'Transport'), ('/api/placements', 'Placements'), ('/api/fees', 'Finance'), ('/api/fee-structures', 'Finance'), ('/api/finance', 'Finance'), ('/api/portal/payroll', 'HR & payroll'), ('/api/faculty/leave', 'HR & payroll'), ('/api/portal/faculty', 'Faculty'), ('/api/faculty/research', 'Research'), ('/api/faculty', 'Faculty'), ('/api/attendance', 'Attendance'), ('/api/exams', 'Examinations'), ('/api/calendar', 'Calendar'), ('/api/academic-calendar', 'Calendar'), ('/api/students', 'Students'), ('/api/portal/student', 'Student portal'), ('/api/academic-governance', 'Academic governance'), ('/api/grievance', 'Grievances'), ('/api/academic-rollover', 'Academics'), ('/api/academics', 'Academics'), ('/api/programs', 'Academics'), ('/api/curriculum', 'Academics')]:
        if path.startswith(prefix):
            return group
    return 'Campus governance'


def creation_routes(app):
    result = {}
    for route in app.routes:
        if not isinstance(route, APIRoute) or 'POST' not in route.methods or route.name in EXCLUDED:
            continue
        if not (route.name.startswith(('create_', 'add_', 'propose_', 'register_', 'new_')) or route.name in EXTRA_CREATIONS):
            continue
        if not route.path.startswith('/api/') or route.body_field is None:
            continue
        media = getattr(route.body_field.field_info, 'media_type', '')
        if media and media != 'application/json':
            continue
        identifier = hashlib.sha256(route.path.encode()).hexdigest()[:16]
        result[identifier] = route
    return result


def resolve(schema, defs):
    if '$ref' in schema:
        return resolve(defs[schema['$ref'].split('/')[-1]], defs)
    if 'anyOf' in schema:
        candidates = [s for s in schema['anyOf'] if s.get('type') != 'null']
        if len(candidates) == 1:
            return {**resolve(candidates[0], defs), **{k: v for k, v in schema.items() if k != 'anyOf'}}
    return schema


def kind_of(schema):
    alternatives = {part.get('type') for part in schema.get('anyOf', [])} - {'null'}
    if alternatives and alternatives <= {'number', 'integer', 'string'} and alternatives & {'number', 'integer'}:
        return 'number' if 'number' in alternatives else 'integer'
    return schema.get('type', 'json' if schema.get('anyOf') else 'string')


def examples(schema, defs, depth=0):
    schema = resolve(schema, defs)
    if 'example' in schema:
        return schema['example']
    if 'enum' in schema:
        return schema['enum'][0]
    if 'default' in schema and schema['default'] is not None:
        return schema['default']
    kind = kind_of(schema)
    if depth > 4:
        return None
    if kind == 'object':
        return {key: examples(value, defs, depth + 1) for key, value in schema.get('properties', {}).items()}
    if kind == 'array':
        return [examples(schema.get('items', {}), defs, depth + 1)]
    if kind == 'boolean':
        return False
    if kind in {'integer', 'number'}:
        return schema.get('minimum', 1)
    if schema.get('format') == 'date':
        return '2026-12-02'
    if schema.get('format') == 'date-time':
        return '2026-12-02T09:00:00'
    return ''


class PayrollRunImportIn(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    payroll_month: str = Field(pattern=r'^[0-9]{4}-(0[1-9]|1[0-2])$', description='Salary month in YYYY-MM format, for example 2026-12')
    run_name: str = Field(default='', max_length=200, description='Optional run label. Leave blank for the automatically generated monthly label.')


def columns_for(route):
    adapter = TypeAdapter(PayrollRunImportIn if route.name == 'create_payroll_run' else route.body_field.type_)
    schema = adapter.json_schema()
    defs = schema.get('$defs', {})
    columns = []
    def walk(node, prefix='', required=True, depth=0):
        node = resolve(node, defs)
        if node.get('properties') and depth < 6:
            for key, value in node['properties'].items():
                walk(value, f'{prefix}.{key}' if prefix else key, required and key in node.get('required', []), depth + 1)
        else:
            kind = kind_of(node)
            columns.append({'key': prefix or 'body_json', 'required': required, 'type': kind,
                            'format': node.get('format', ''), 'default': node.get('default'),
                            'choices': node.get('enum', [node['const']] if 'const' in node else []), 'description': node.get('description', ''),
                            'rules': {key: node[key] for key in ('minLength', 'maxLength', 'minimum', 'maximum', 'exclusiveMinimum', 'exclusiveMaximum', 'pattern', 'minItems', 'maxItems') if key in node},
                            'example': examples(node, defs) if kind in {'object', 'array', 'json'} else None})
    walk(schema)
    if route.body_field.type_ is dict and route.name != 'create_payroll_run':
        # Retain untyped endpoints' actual field names instead of an opaque dict.
        try:
            source = ast.parse(textwrap.dedent(inspect.getsource(route.endpoint)))
            found = {}
            arg = route.body_field.name
            for node in ast.walk(source):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) and node.func.value.id == arg and node.func.attr == 'get' and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                    key = node.args[0].value
                    default = node.args[1].value if len(node.args) > 1 and isinstance(node.args[1], ast.Constant) else None
                    found[key] = {'key': key, 'type': 'string', 'required': False, 'default': default, 'choices': [], 'description': 'Validated by the creation screen API', 'rules': {}, 'format': ''}
                if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id == arg and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
                    key = node.slice.value
                    found[key] = {'key': key, 'type': 'string', 'required': True, 'choices': [], 'description': '', 'rules': {}, 'format': ''}
            if found:
                columns = list(found.values()) + [{'key': 'body_json', 'required': False, 'type': 'object', 'description': 'Optional additional request fields as a JSON object', 'choices': [], 'rules': {}, 'format': ''}]
        except (OSError, TypeError, SyntaxError):
            pass
    if route.name == 'faculty_onboarding':
        columns = [col for col in columns if col['key'] not in {'details', 'documents'}]
        for col in columns:
            if col['key'] in {'email', 'phone'}:
                col['required'] = True
        for key in EMPLOYEE_FIELDS:
            kind = 'number' if key in {'basic_salary', 'hra', 'allowances', 'gross_salary', 'teaching_experience'} else 'string'
            columns.append({'key': 'details.' + key, 'required': key in EMPLOYEE_REQUIRED, 'type': kind, 'format': 'date' if key in {'date_of_birth', 'joining_date', 'contract_end_date', 'license_expiry'} else '', 'description': 'Employment/category-specific requirements are checked when the employee is created.', 'choices': [], 'rules': {}})
        for key in ['basic_salary', 'hra', 'allowances']:
            columns.append({'key': 'details.salary_component_labels.' + key, 'type': 'string', 'required': False, 'description': 'Custom salary component heading', 'choices': [], 'rules': {'maxLength': 60}})
        for key in ['qualifications', 'previous_employment']:
            columns.append({'key': 'details.' + key, 'type': 'array', 'required': False, 'description': 'JSON array of rows, using the same headings as the employee form', 'choices': [], 'rules': {}})
        repeated_examples = {
            'details.qualifications': [{'Qualification': '', 'University / board': '', 'Passing year': '', 'Percentage': '', 'Specialization': '', 'Registration number': ''}],
            'details.previous_employment': [{'Institution': '', 'Designation': '', 'Department': '', 'Experience': '', 'Joining date': '', 'Relieving date': '', 'Last drawn salary': ''}],
        }
        for col in columns:
            if col['key'] in repeated_examples:
                col['example'] = repeated_examples[col['key']]
        from employee_onboarding import EMPLOYMENT_TYPES, CATEGORY_OFFICES
        for col in columns:
            if col['key'] == 'details.employment_type':
                col['choices'] = EMPLOYMENT_TYPES
            if col['key'] == 'details.employee_category':
                col['choices'] = list(CATEGORY_OFFICES)
            if col['key'] == 'office_n':
                col['choices'] = sorted({office for offices in CATEGORY_OFFICES.values() for office in offices})
                col['description'] = 'Employee role number; choose a role belonging to the employee category. See role numbers on the Employee choices worksheet.'
        for kind in DOCUMENT_KINDS:
            columns.append({'key': 'files.' + kind, 'type': 'string', 'required': kind == 'photograph', 'description': 'Exact attachment filename(s); separate multiple filenames with semicolons. Select these files beside the Excel upload.', 'choices': [], 'rules': {}})
    if route.name in {'create_payroll_run', 'create_student_challan'}:
        for col in columns:
            if col['key'] in {'payroll_month', 'invoice_id'}:
                col['required'] = True
            if col['key'] == 'payroll_month':
                col['description'] = 'Payroll month in YYYY-MM format'
            if col['key'] == 'amount':
                col['type'] = 'number'
    for field in list(route.dependant.path_params) + list(route.dependant.query_params):
        prefix = 'path.' if field in route.dependant.path_params else 'query.'
        columns.append({'key': prefix + field.name, 'required': field.required, 'type': 'string', 'description': 'Existing record identifier / context for this creation', 'choices': [], 'rules': {}, 'format': ''})
    return columns, adapter


FORM_FIELDS = json.loads(Path(__file__).with_name('excel_form_fields.json').read_text(encoding='utf-8'))
ACRONYMS = {'id': 'ID', 'ids': 'IDs', 'hra': 'HRA', 'ifsc': 'IFSC', 'pan': 'PAN', 'pf': 'PF', 'esi': 'ESI', 'isbn': 'ISBN', 'dob': 'DOB'}


def field_label(key):
    if '.salary_component_labels.' in key:
        return field_label(key.split('.')[-1]) + ' component name'
    prefix = 'Document: ' if key.startswith('files.') else ''
    value = key.split('.')[-1]
    return prefix + ' '.join(ACRONYMS.get(word, word.capitalize() if index == 0 else word) for index, word in enumerate(value.split('_')))


def form_columns(route):
    columns, adapter = columns_for(route)
    path = re.sub(r'\{[^}]*\}', '{}', route.path.removeprefix('/api'))
    source_fields = FORM_FIELDS.get(path, {}).get('fields', {})
    explicit = {
        'faculty_onboarding': {'name': 'Full name', 'email': 'Personal email', 'phone': 'Mobile number', 'office_n': 'Employee role', 'department_id': 'Department', 'password': 'Temporary password', 'details.basic_salary': 'Basic salary amount (INR)', 'details.hra': 'HRA amount (INR)', 'details.allowances': 'Allowances amount (INR)', 'details.bank_holder': 'Bank account holder', 'details.ifsc': 'IFSC code'},
        'create_payroll_run': {'payroll_month': 'Month', 'run_name': 'Run'},
        'create_room': {'number': 'Room number', 'kind': 'Room type', 'capacity': 'Seating capacity', 'department_id': 'Assign to department', 'path.building_id': 'Building'},
        'create_building': {'code': 'Building code', 'name': 'Building name', 'floors': 'Number of floors (including ground)', 'campus_id': 'Campus'},
    }.get(route.name, {})
    seen = set()
    for col in columns:
        source = source_fields.get(col['key'], {})
        label = explicit.get(col['key']) or source.get('label') or field_label(col['key'])
        if label in seen:
            label += ' (' + col['key'] + ')'
        seen.add(label)
        col['label'] = label
        col['source'] = source.get('source', '')
    return columns, adapter


def repeating_sections(route):
    columns, adapter = form_columns(route)
    schema = adapter.json_schema()
    defs = schema.get('$defs', {})
    sections = []
    def find(node, key):
        for part in key.split('.'):
            node = resolve(node, defs).get('properties', {}).get(part, {})
        return resolve(node, defs)
    for column in columns:
        if column['type'] != 'array':
            continue
        node = find(schema, column['key'])
        item = resolve(node.get('items', {}), defs)
        properties = item.get('properties', {})
        if not properties and column.get('example') and isinstance(column['example'][0], dict):
            properties = {key: {'type': 'string'} for key in column['example'][0]}
        if not properties and item.get('type') in {'string', 'integer', 'number', 'boolean'}:
            sections.append({'key': column['key'], 'label': column['label'], 'sheet': f'Rows {len(sections) + 1}', 'primitive': True,
                'columns': [{'key': 'value', 'label': column['label'] + ' value', 'type': kind_of(item), 'required': True, 'format': item.get('format', ''), 'rules': {}, 'choices': item.get('enum', [])}]})
            continue
        if not properties:
            continue
        fields = []
        def walk(node, prefix='', required=True):
            node = resolve(node, defs)
            if node.get('properties'):
                for key, value in node['properties'].items():
                    walk(value, prefix + '.' + key if prefix else key, required and key in node.get('required', []))
            else:
                fields.append({'key': prefix, 'label': field_label(prefix), 'type': kind_of(node), 'required': required, 'format': node.get('format', ''), 'rules': {key: node[key] for key in ('minLength', 'maxLength', 'minimum', 'maximum', 'exclusiveMinimum', 'exclusiveMaximum', 'pattern') if key in node}, 'choices': node.get('enum', [])})
        walk({'type': 'object', 'properties': properties, 'required': item.get('required', [])})
        sections.append({'key': column['key'], 'label': column['label'], 'sheet': f'Rows {len(sections) + 1}', 'columns': fields})
    return sections


def resource(route, identifier):
    columns, _ = form_columns(route)
    label = route.name
    for prefix in ('create_', 'add_', 'propose_', 'register_'):
        if label.startswith(prefix):
            label = label[len(prefix):]
            break
    label = {'faculty_onboarding': 'Employee onboarding', 'academic_unit': 'School / academic unit', 'bop': 'Branch operational plan', 'configure_seat_pool': 'Admission seat pool'}.get(label, label.replace('_', ' ').capitalize())
    return {'id': identifier, 'label': label, 'group': group_for(route.path), 'path': route.path.removeprefix('/api'), 'columns': columns, 'attachments': route.name == 'faculty_onboarding', 'repeating_sections': repeating_sections(route),
            'description': 'Employee onboarding includes account and role, personal and address details, employment, salary components, bank details, qualifications and document filenames. Each row creates one employee; employee IDs are generated automatically. Select matching photograph/document files alongside the workbook.' if route.name == 'faculty_onboarding' else 'Enter the payroll month and an optional run name. Employees, total payable, paid, remaining and status are calculated from employee salary records and payment history. Payment date is recorded when salaries are paid.' if route.name == 'create_payroll_run' else ''}


def get_resource(request, identifier):
    route = creation_routes(request.app).get(identifier)
    if not route:
        raise HTTPException(404, 'Creation template not found')
    return route, resource(route, identifier)


@router.get('/catalog')
def catalog(request: Request, ctx=Depends(auth)):
    return {'resources': sorted([resource(route, identifier) for identifier, route in creation_routes(request.app).items()], key=lambda r: (r['group'], r['label']))}


@router.get('/{identifier}/template')
def template(identifier: str, request: Request, ctx=Depends(auth)):
    route, item = get_resource(request, identifier)
    columns = item['columns']
    fields = [['Form field / Excel heading', 'Request field', 'Required', 'Type / format', 'Default', 'Allowed values', 'Rules', 'Instructions / JSON example']]
    for col in columns:
        fields.append([col['label'], col['key'], 'Yes' if col['required'] else 'No / conditional', col['type'] + (f" / {col['format']}" if col.get('format') else ''), json.dumps(col.get('default')) if col.get('default') is not None else '', ', '.join(str(v) for v in col.get('choices', [])), json.dumps(col.get('rules', {})), col.get('description', '') + (' JSON shape: ' + json.dumps(col['example']) if col.get('example') is not None else '')])
    schema = columns_for(route)[1].json_schema()
    sheets = {'Data': [[col['label'] for col in columns]], 'Fields': fields,
              'Read me': [['ICMS Excel import', item['label']], ['1', 'Fill Data starting on row 2. One row creates one record. Headings match the creation fields; keep them unchanged.'], ['2', 'Read Fields for required values, constraints, and JSON examples. Blank optional cells use API defaults.'], ['3', 'Enter identifiers from existing records; path.* identifies the parent record, query.* its context.'], ['4', 'Dates: YYYY-MM-DD; timestamps: ISO 8601; booleans: true/false. Keep IDs, phone, bank accounts and room numbers as Text to retain leading zeros.'], ['5', 'For repeating rows, use the Rows worksheets listed on Form fields. data_row links each row to its parent Data row number (2, 3, etc.). You can alternatively use JSON in the corresponding Data cell; do not use both.'], ['6', 'Upload to preview first. Creation uses your current institute, role and normal approval workflow. Domain/duplicate checks happen during creation.'], ['7', 'Maximum 200 rows and 10 MB per workbook. Use .xlsx; formulas must be pasted as values.'], ['8', 'For employee onboarding, enter files.* names and select matching photographs/documents alongside the workbook. Gross salary must equal the component amounts.'], ['9', 'Successful rows are never retried in the same batch. Correct failed rows in a separate workbook; do not re-upload successful rows.']],
              'Request schema': [['Full request schema (JSON)'], [json.dumps(schema)]],
              'ICMS Template': [['resource_id', identifier], ['version', '1'], ['headers', hashlib.sha256(json.dumps([c['key'] for c in columns]).encode()).hexdigest()]]}
    form_fields = [['Form field', 'Excel worksheet', 'Excel column', 'Required', 'Format / notes']]
    for column in columns:
        repeat = next((section for section in item['repeating_sections'] if section['key'] == column['key']), None)
        form_fields.append([column['label'], repeat['sheet'] if repeat else 'Data', 'Repeating rows linked by data_row' if repeat else column['label'], 'Yes' if column['required'] else 'Optional / conditional', column['type']])
    for section in item['repeating_sections']:
        sheets[section['sheet']] = [['data_row'] + [field['label'] for field in section['columns']]]
        for field in section['columns']:
            form_fields.append([section['label'] + ' / ' + field['label'], section['sheet'], field['label'], 'Yes' if field['required'] else 'Optional / conditional', field['type']])
    sheets['Form fields'] = form_fields
    sheets['Read me'].append(['Generated table values', 'Saved employee/record IDs, calculated totals and balances, payment dates, workflow results and action buttons are generated by ICMS where they are read-only in the app. They are not editable creation parameters.'])
    if route.name == 'faculty_onboarding':
        from employee_onboarding import CATEGORY_OFFICES
        from database import office
        choices = [['Employee category', 'Role number (office_n)', 'Role title']]
        for category, roles in CATEGORY_OFFICES.items():
            for number in roles:
                record = office(number)
                choices.append([category, number, record.get('name', str(number))])
        sheets['Employee choices'] = choices
    return Response(workbook(sheets), media_type=MIME, headers={'Content-Disposition': f'attachment; filename="ICMS-{identifier}-template.xlsx"'})


def set_value(body, key, value):
    parts = key.split('.')
    for part in parts[:-1]:
        existing = body.setdefault(part, {})
        if not isinstance(existing, dict):
            raise ValueError(f'{key}: conflicting object fields')
        body = existing
    if parts[-1] in body:
        raise ValueError(f'{key}: duplicate value in JSON and columns')
    body[parts[-1]] = value


def convert(value, column):
    kind = column['type']
    if kind in {'object', 'array', 'json'}:
        try:
            parsed = json.loads(value)
        except (ValueError, TypeError) as error:
            raise ValueError(f"{column['key']}: enter valid JSON") from error
        if kind == 'object' and not isinstance(parsed, dict) or kind == 'array' and not isinstance(parsed, list):
            raise ValueError(f"{column['key']}: expected JSON {kind}")
        return parsed
    if kind == 'boolean':
        if str(value).lower() not in {'true', 'false', 'yes', 'no', '1', '0'}:
            raise ValueError(f"{column['key']}: enter true or false")
        return str(value).lower() in {'true', 'yes', '1'}
    return value


async def preview_rows(content, route, item, attachments):
    sheets = read_workbook(content, include_sheets={'Data', 'ICMS Template', *(section['sheet'] for section in item.get('repeating_sections', []))})
    meta = {cells.get(0): cells.get(1) for _, cells in sheets.get('ICMS Template', [])}
    if meta.get('resource_id') != item['id'] or meta.get('version') != '1':
        raise ValueError('This workbook belongs to another creation form. Download its matching template.')
    data = sheets.get('Data', [])
    if not data or data[0][0] != 1:
        raise ValueError('Keep the Data sheet and its heading row unchanged')
    keys = [column['key'] for column in item['columns']]
    headers = [data[0][1].get(i, '') for i in range(max(data[0][1]) + 1)]
    if headers not in (keys, [column.get('label', column['key']) for column in item['columns']]):
        raise ValueError('Template headings changed or are outdated. Download a fresh template and copy your data into it.')
    adapter = columns_for(route)[1]
    repeated = {}
    parent_rows = {number for number, _ in data[1:]}
    for section in item.get('repeating_sections', []):
        child_rows = sheets.get(section['sheet'], [])
        if not child_rows:
            continue
        expected = ['data_row'] + [field['label'] for field in section['columns']]
        if [child_rows[0][1].get(i, '') for i in range(len(expected))] != expected or max(child_rows[0][1], default=0) >= len(expected):
            raise ValueError(f"{section['sheet']}: keep the repeating-row headings unchanged")
        for child_number, child in child_rows[1:]:
            try:
                parent = int(child.get(0, ''))
                if str(parent) != str(child.get(0, '')).strip() or parent not in parent_rows:
                    raise ValueError()
            except (ValueError, TypeError):
                raise ValueError(f"{section['sheet']} row {child_number}: data_row must identify a filled Data row")
            if any(index >= len(expected) and str(value).strip() for index, value in child.items()):
                raise ValueError(f"{section['sheet']} row {child_number}: remove values outside the template columns")
            values = {}
            for index, field in enumerate(section['columns'], 1):
                value = child.get(index, '')
                if value != '' and str(value).strip():
                    set_value(values, field['key'], convert(value, field))
            if section.get('primitive') and 'value' not in values:
                raise ValueError(f"{section['sheet']} row {child_number}: enter a value")
            repeated.setdefault(parent, {}).setdefault(section['key'], []).append(values['value'] if section.get('primitive') else values)
    result = []
    seen = set()
    preview_bytes = 0
    for number, cells in data[1:]:
        body, path_values, query_values, files = {}, {}, {}, {}
        errors = []
        try:
            if any(index >= len(keys) and str(value).strip() for index, value in cells.items()):
                raise ValueError('Remove data outside the template columns')
            for index, col in enumerate(item['columns']):
                value = cells.get(index, '')
                if value == '' or not str(value).strip():
                    if col['key'] in repeated.get(number, {}):
                        set_value(body, col['key'], repeated[number][col['key']])
                        continue
                    if col['required']:
                        raise ValueError(f"{col['key']}: required value is missing")
                    continue
                if col['key'] in repeated.get(number, {}):
                    raise ValueError(f"{col['label']}: fill its Rows worksheet or the Data cell, not both")
                value = convert(value, col)
                key = col['key']
                if key.startswith('path.'):
                    if str(value) in {'.', '..'} or any(c in str(value) for c in '/\\?#'):
                        raise ValueError(f'{key}: invalid record identifier')
                    path_values[key[5:]] = value
                elif key.startswith('query.'):
                    query_values[key[6:]] = value
                elif key.startswith('files.'):
                    files[key[6:]] = value
                elif key == 'body_json':
                    if not isinstance(value, dict):
                        raise ValueError('body_json: expected a JSON object')
                    for k, v in value.items():
                        set_value(body, k, v)
                else:
                    set_value(body, key, value)
            if item['attachments']:
                body['documents'] = []
                for kind, names in files.items():
                    for name in str(names).split(';'):
                        name = name.strip()
                        if name not in attachments:
                            raise ValueError(f'files.{kind}: select the attachment {name}')
                        file = attachments[name]
                        body['documents'].append({'kind': kind, **file})
            normalized = adapter.validate_python(body)
            payload = adapter.dump_python(normalized, mode='json', by_alias=True, exclude_unset=route.name == 'create_payroll_run')
            path = item['path']
            for key, value in path_values.items():
                path = path.replace('{' + key + '}', quote(str(value), safe=''))
            if '{' in path:
                raise ValueError('Parent record identifier is missing')
            if query_values:
                path += '?' + urlencode(query_values)
            fingerprint = json.dumps([path, payload], sort_keys=True)
            if fingerprint in seen:
                raise ValueError('Duplicate row in this workbook')
            preview_bytes += len(fingerprint.encode('utf-8'))
            if preview_bytes > 40 * 1024 * 1024:
                raise ValueError('Batch data exceeds 40 MB. Split the workbook and attachments into smaller batches.')
            seen.add(fingerprint)
        except ValidationError as error:
            errors = [f"{'.'.join(str(x) for x in e['loc'])}: {e['msg']}" for e in error.errors(include_input=False, include_url=False)]
        except (ValueError, TypeError) as error:
            errors = [str(error)]
        result.append({'row': number, 'errors': errors, **({'path': path, 'body': payload} if not errors else {})})
    if not result:
        raise ValueError('No data rows found. Fill Data starting on row 2.')
    return {'rows': result, 'valid': sum(not row['errors'] for row in result), 'invalid': sum(bool(row['errors']) for row in result), 'resource': {'id': item['id'], 'label': item['label']}}


@router.post('/{identifier}/preview')
async def preview(identifier: str, request: Request, file: UploadFile = File(...), attachments: list[UploadFile] = File(default=[]), ctx=Depends(auth)):
    route, item = get_resource(request, identifier)
    if not (file.filename or '').lower().endswith('.xlsx'):
        raise HTTPException(422, 'Upload an Excel .xlsx workbook downloaded from this creation form')
    if len(attachments) > 20:
        raise HTTPException(422, 'Select at most 20 attachment files per batch')
    content = await file.read(MAX_BYTES + 1)
    documents, total = {}, 0
    for attachment in attachments:
        name = attachment.filename or ''
        raw = await attachment.read(5 * 1024 * 1024 + 1)
        total += len(raw)
        if not name or name in documents or not raw or len(raw) > 5 * 1024 * 1024 or total > 30 * 1024 * 1024:
            raise HTTPException(422, 'Attachments need unique filenames, must be 1 byte–5 MB each and at most 30 MB combined')
        content_type = 'image/png' if raw.startswith(b'\x89PNG\r\n\x1a\n') else 'image/jpeg' if raw.startswith(b'\xff\xd8\xff') else 'application/pdf' if raw.startswith(b'%PDF-') else None
        if content_type is None:
            raise HTTPException(422, 'Attachments must be PDF, JPG or PNG files')
        documents[name] = {'filename': name, 'content_type': content_type, 'data': base64.b64encode(raw).decode('ascii')}
    try:
        return await preview_rows(content, route, item, documents)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
