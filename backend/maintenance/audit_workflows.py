"""Build source-only audit evidence without importing ICMS or opening databases.

Run from any directory. Classifications deliberately distinguish source presence
from test verification. No environment files or operational data are collected.
"""
import ast
import csv
import hashlib
import json
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEST = ROOT / "demo-data" / "phase-a"


def literal_assignments(tree):
    result = {}
    symbolic = {'F': 'Full', 'L': 'Limited', 'V': 'View Only', 'R': 'Recommend',
                'D': 'Delegated', 'C': 'Conditional', 'X': 'Not Allowed'}
    class ResolveSymbols(ast.NodeTransformer):
        def visit_Name(self, node):
            return ast.copy_location(ast.Constant(symbolic[node.id]), node) if node.id in symbolic else node
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    try:
                        import copy
                        result[target.id] = ast.literal_eval(ResolveSymbols().visit(copy.deepcopy(node.value)))
                    except (ValueError, TypeError):
                        pass
    return result


def module_for(path):
    segments = path.strip('/').split('/')
    return segments[1] if len(segments) > 1 and segments[0] == 'api' else 'platform'


def build():
    DEST.mkdir(parents=True, exist_ok=True)
    reference = (ROOT / 'demo-data/ICMS_MASTER_WORKFLOW_PROMPT.txt').read_text(encoding='utf-8')
    catalog = json.loads((ROOT / 'backend/catalog.json').read_text(encoding='utf-8-sig'))
    trees = {p: ast.parse(p.read_text(encoding='utf-8-sig')) for p in sorted((ROOT / 'backend').glob('*.py'))}
    routes, schemas, models, duplicate_keys = [], [], [], []
    for path, tree in trees.items():
        source = path.relative_to(ROOT).as_posix()
        prefixes = {'app': ''}
        for node in ast.walk(tree):
            if isinstance(node, ast.Dict):
                keys = [k.value for k in node.keys if isinstance(k, ast.Constant) and isinstance(k.value, (str, int))]
                duplicate_keys.extend({'source': f'{source}:{node.lineno}', 'key': k} for k, count in Counter(keys).items() if count > 1)
        for node in tree.body:
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) and ast.unparse(node.value.func) == 'APIRouter':
                prefix = next((ast.literal_eval(k.value) for k in node.value.keywords if k.arg == 'prefix'), '')
                prefixes.update({t.id: prefix for t in node.targets if isinstance(t, ast.Name)})
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                calls = sorted({ast.unparse(n.func) for n in ast.walk(node) if isinstance(n, ast.Call)})
                for dec in node.decorator_list:
                    if not (isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute) and isinstance(dec.func.value, ast.Name)):
                        continue
                    if dec.func.value.id not in prefixes or dec.func.attr not in {'get', 'post', 'put', 'patch', 'delete', 'head', 'options'}:
                        continue
                    route = prefixes[dec.func.value.id] + ast.literal_eval(dec.args[0])
                    routes.append({'id': f'{dec.func.attr.upper()} {route}', 'module': module_for(route), 'source': f'{source}:{node.lineno}', 'handler': node.name,
                                   'classification': 'Implemented but unverified', 'local_calls': calls,
                                   'dependencies': [ast.unparse(d) for d in node.args.defaults],
                                   'domain_models': sorted({n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id in {'D', 'A', 'S'}}),
                                   'verification': 'Source discovery only; check indirect auth/audit helpers and runtime router mounting.'})
            if isinstance(node, ast.ClassDef):
                bases = [ast.unparse(b) for b in node.bases]
                row = {'name': node.name, 'source': f'{source}:{node.lineno}'}
                if 'BaseModel' in bases:
                    schemas.append({**row, 'fields': [ast.unparse(n) for n in node.body if isinstance(n, ast.AnnAssign)]})
                if any(b in {'Base', 'RegistryBase'} for b in bases):
                    for child in node.body:
                        if isinstance(child, ast.Assign) and any(isinstance(t, ast.Name) and t.id == '__tablename__' for t in child.targets):
                            models.append({**row, 'table': ast.literal_eval(child.value), 'declarations': [ast.unparse(n) for n in node.body if isinstance(n, (ast.Assign, ast.AnnAssign))]})
    matrix = literal_assignments(trees[ROOT / 'backend/matrices.py'])
    capabilities = literal_assignments(trees[ROOT / 'backend/capabilities.py'])
    frontend = sorted((ROOT / 'frontend/src').rglob('*.tsx'))
    tests = sorted(list((ROOT / 'backend/tests').glob('test_*.py')) + list((ROOT / 'backend/tenant_tests').glob('test_*.py')) + list((ROOT / 'frontend/tests').glob('*.cjs')))
    coverage = []
    for module in sorted(set(capabilities['MODULES']) | {r['module'] for r in routes}):
        selected = [r for r in routes if r['module'] == module]
        screens = [p.relative_to(ROOT).as_posix() for p in frontend if module.replace('_', '') in p.stem.lower().replace('_', '')]
        test_candidates = [p.relative_to(ROOT).as_posix() for p in tests if module.replace('_', '') in p.stem.lower().replace('_', '')]
        coverage.append({'module': module, 'classification': 'Implemented but unverified' if selected or screens else 'Partially implemented',
                         'routes': [r['id'] for r in selected], 'frontend_candidates': screens, 'test_candidates': test_candidates,
                         'offices': [o['n'] for o in catalog['offices'] if module in capabilities.get('OFFICE_MODULES', {}).get(o['n'], [])],
                         'actions': capabilities.get('MODULE_ACTIONS', {}).get(module, {}),
                         'domain_models': sorted({m for r in selected for m in r['domain_models']}),
                         'limit': 'Name-based screen/test candidates require manual mapping; empty candidates do not prove absence.'})
    duplicates = [{'route': name, 'count': count} for name, count in Counter(r['id'] for r in routes).items() if count > 1]
    summary = {'reference_sha256': hashlib.sha256(reference.encode()).hexdigest(), 'reference_lines_read': len(reference.splitlines()),
               'offices': len(catalog['offices']), 'role_entries': sum(len(o['internal_roles']) for o in catalog['offices']),
               'approval_processes': len(matrix['APPROVAL_MATRIX']), 'routes': len(routes), 'schemas': len(schemas), 'models_including_registry': len(models),
               'classification_policy': 'Static evidence is unverified. Promote only after named tests pass. Prior runs are historical evidence, not current verification.',
               'duplicate_routes': duplicates, 'duplicate_dictionary_keys': duplicate_keys}
    outputs = {'inventory-summary': summary, 'module-coverage': coverage, 'route-coverage': routes, 'schemas': schemas, 'database-relationships': models,
               'office-responsibilities': catalog, 'approval-authority': matrix,
               'module-dependencies': {m['module']: m['domain_models'] for m in coverage}}
    responsibilities = []
    for office in catalog['offices']:
        for category, key in [('role', 'internal_roles'), ('responsibility', 'functionalities'), ('workflow', 'workflows')]:
            for index, item in enumerate(office.get(key, []), 1):
                responsibilities.append({'id': f'office-{office["n"]}-{category}-{index}', 'office': office['n'],
                    'office_name': office['name'], 'category': category, 'requirement': item,
                    'classification': 'Implemented but unverified',
                    'evidence': 'Declared in backend/catalog.json; execution and per-role behavior require named tests.'})
    outputs['responsibility-coverage'] = responsibilities
    outputs['approval-workflow-coverage'] = [{**process, 'classification': 'Implemented but unverified',
        'coverage_required': ['source entity', 'initiator', 'reviewer', 'approver', 'executor', 'scope',
            'prerequisites', 'validation', 'transitions', 'versioning', 'delegation', 'limits', 'evidence',
            'reject', 'return/resubmit', 'escalation', 'expiry/cancel', 'domain effects', 'audit', 'notification',
            'dependency/delete policy', 'tests'],
        'evidence': 'Declared policy; workflow-specific evidence is tracked separately.'} for process in matrix['APPROVAL_MATRIX']]
    for name, value in outputs.items():
        (DEST / f'{name}.json').write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    with (DEST / 'module-coverage.csv').open('w', encoding='utf-8', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(['module', 'classification', 'route_count', 'frontend_candidates', 'test_candidates', 'offices'])
        for m in coverage:
            writer.writerow([m['module'], m['classification'], len(m['routes']), '; '.join(m['frontend_candidates']), '; '.join(m['test_candidates']), '; '.join(map(str, m['offices']))])
    print(json.dumps(summary, indent=2))


if __name__ == '__main__':
    build()
