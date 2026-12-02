"""Export creation templates without connecting to or changing live institute data."""
import sys
from pathlib import Path
from io import BytesIO
from zipfile import ZipFile, ZIP_DEFLATED

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
from isolated_test_environment import prepare
prepare(demo=True)
from main import app
from excel_import_api import creation_routes, resource, template
from excel_workbook import read_workbook, workbook
from starlette.requests import Request


def export():
    folder = BACKEND.parent / 'docs' / 'templates'
    folder.mkdir(parents=True, exist_ok=True)
    request = Request({'type': 'http', 'app': app})
    items, archive = [], BytesIO()
    routes = creation_routes(app)
    with ZipFile(archive, 'w', ZIP_DEFLATED) as output:
        for identifier, route in routes.items():
            item = resource(route, identifier)
            items.append(item)
            data = template(identifier, request, {}).body
            read_workbook(data)
            filename = f"{item['group'].replace('&', 'and')}/ICMS-{identifier}-{route.name}.xlsx"
            output.writestr(filename, data)
            if route.name == 'faculty_onboarding':
                (folder / 'ICMS-employee-onboarding-template.xlsx').write_bytes(data)
        index = [['Workspace', 'Creation form', 'Workbook filename', 'Main fields', 'Repeating form sections']]
        for item in sorted(items, key=lambda value: (value['group'], value['label'])):
            route = routes[item['id']]
            index.append([item['group'], item['label'], f"{item['group'].replace('&', 'and')}/ICMS-{item['id']}-{route.name}.xlsx", len(item['columns']), ', '.join(section['label'] + ' -> ' + section['sheet'] for section in item['repeating_sections'])])
        output.writestr('START-HERE.xlsx', workbook({'Template index': index, 'Instructions': [['Instructions'], ['Use one creation workbook per batch. Fill Data starting on row 2.'], ['Repeating sections use Rows worksheets; data_row is the parent Data row number.'], ['Read Form fields for the same parameter list shown in the application.'], ['Read-only totals, generated IDs, payment state and action buttons are filled by ICMS.']]}))
    destination = folder / 'ICMS-all-creation-templates.zip'
    destination.write_bytes(archive.getvalue())
    print(f'Exported {len(items)} creation templates; {sum(bool(item["repeating_sections"]) for item in items)} support repeating worksheets. {destination}')


if __name__ == '__main__':
    export()
