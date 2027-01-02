"""Render Meridian's synthetic internal documents from a validated company snapshot."""

import argparse
import hashlib
import json
from datetime import date, timedelta
from pathlib import Path
from string import Template

from jsonschema import Draft202012Validator, FormatChecker

from pipelines.synthetic.company import serialize, validate_company
from pipelines.synthetic.projects import load_projects

ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = Path(__file__).with_name('templates')
NOTICE = '**SYNTHETIC — FICTIONAL COMPANY DATA. Draft for development and evaluation only.**'
SPECS = [
    ('doc_001', 'company_overview', 'Company Overview', 'dep_001', 'internal_reference', [9, 10, 11, 12]),
    ('doc_002', 'employee_handbook', 'Employee Handbook', 'dep_005', 'internal_policy', [1, 2, 4, 5, 6, 7, 11]),
    ('doc_003', 'ai_usage_policy', 'AI Usage Policy', 'dep_004', 'internal_policy', [1, 2, 4, 8, 11]),
    ('doc_004', 'data_classification_policy', 'Data Classification Policy', 'dep_004', 'internal_policy', [1, 2, 3, 4, 8, 11]),
    ('doc_005', 'client_data_handling_policy', 'Client Data Handling Policy', 'dep_007', 'internal_policy', [1, 2, 3, 4, 8, 11, 12]),
]
HISTORICAL_SPEC = ('doc_003', 'historical_ai_policy', 'AI Usage Policy (Archived Edition)',
                   'dep_004', 'internal_policy', [1])
EMPLOYEE_DIRECTORY_ID = 'doc_031'
DIRECTORY_SPEC = (EMPLOYEE_DIRECTORY_ID, 'employee_directory', 'Employee Directory', 'dep_005', 'internal_reference', [])
COMPANY_DIRECTORY_ID = 'doc_032'
COMPANY_DIRECTORY_SPEC = (COMPANY_DIRECTORY_ID, 'company_directory', 'Company Directory', 'dep_001', 'internal_reference', [])
PROJECT_DIRECTORY_ID = 'doc_033'
PROJECT_DIRECTORY_SPEC = (PROJECT_DIRECTORY_ID, 'project_directory', 'Project Directory', 'dep_008', 'internal_reference', [])
DIRECTORY_VERSIONS = {'1.1.0': DIRECTORY_SPEC, '1.2.0': COMPANY_DIRECTORY_SPEC, '1.3.0': PROJECT_DIRECTORY_SPEC}
LATEST_MANIFEST_VERSION = '1.3.0'


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def check_schema(value: dict, filename: str) -> None:
    schema = json.loads((ROOT / 'schemas' / filename).read_text(encoding='utf-8'))
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    errors = sorted(validator.iter_errors(value), key=lambda error: str(list(error.path)))
    if errors:
        error = errors[0]
        raise ValueError(f"{'/'.join(map(str, error.path))}: {error.message}")


def can_read(metadata: dict, company: dict, employee_id: str) -> bool:
    """Reference audience check for canonical fixture identities, not authentication.

    The caller must validate metadata/company first. Production retrieval must use
    server-resolved authenticated identities and enforce access inside its queries.
    """
    employee = next((e for e in company['employees'] if e['employee_id'] == employee_id), None)
    if employee is None:
        return False
    access = metadata['access']
    if access['audience'] == 'all_employees':
        return True
    if access['audience'] != 'restricted':
        return False
    return bool(set(employee['role_ids']) & set(access['role_ids'])
                or employee['department_id'] in access['department_ids']
                or employee_id in access['employee_ids'])


def _render(company: dict, spec: tuple, record: dict | None = None,
            predecessor: str | None = None) -> tuple[dict, str]:
    document_id, template_name, title, owner_id, kind, fact_numbers = spec
    departments = {d['department_id']: d for d in company['departments']}
    employees = {e['employee_id']: e for e in company['employees']}
    facts = {f['fact_id']: f for f in company['policy_facts']}
    contract_text = (TEMPLATES / 'contract.json').read_text(encoding='utf-8')
    contract = json.loads(contract_text)
    for department in contract['departments']:
        if departments[department['department_id']]['name'] != department['name']:
            raise ValueError('Department names changed; review the authored templates and their contract')
    fact_ids = [f'fact_{n:03d}' for n in fact_numbers]
    superseded = {f['supersedes_fact_id'] for f in facts.values() if f['supersedes_fact_id']}
    for fid in fact_ids:
        if fid not in facts:
            raise ValueError(f'{document_id}: required source fact {fid} is missing')
        if fid in superseded:
            raise ValueError(f'{document_id}: {fid} is superseded; revise the document specification')
        expected_fact = next(f for f in contract['policy_facts'] if f['fact_id'] == fid)
        if any(facts[fid][field] != expected_fact[field]
               for field in ('topic', 'statement', 'owner_department_id')):
            raise ValueError(f'{fid}: policy changed; review the authored templates and their contract')
    # Entity references describe the actual company-specific rows used in prose.
    refs = {('company', company['company']['company_id']), ('departments', owner_id)}
    department_rows = ['| Department | Employees | Department head |', '| --- | ---: | --- |']
    if template_name == 'company_overview':
        for did, department in sorted(departments.items()):
            head = employees[department['head_employee_id']]
            count = sum(e['department_id'] == did for e in employees.values())
            department_rows.append(f"| {department['name']} | {count} | {head['name']} (`{head['employee_id']}`) |")
            refs.update({('departments', did), ('employees', head['employee_id'])})
        # Every employee record contributes to the department headcounts.
        refs.update(('employees', eid) for eid in employees)
        refs.update(('clients', client['client_id']) for client in company['clients'])
    client_rows = ['| Fictional client | Industry | Country | Data categories | Account owner |', '| --- | --- | --- | --- | --- |']
    if template_name == 'client_data_handling_policy':
        for client in sorted(company['clients'], key=lambda c: c['client_id']):
            employee = employees[client['account_owner_employee_id']]
            client_rows.append(f"| {client['name']} (`{client['client_id']}`) | {client['industry']} | {client['country']} | {', '.join(client['data_categories'])} | {employee['name']} (`{employee['employee_id']}`) |")
            refs.update({('clients', client['client_id']), ('employees', employee['employee_id'])})
    fact_blocks = '\n\n'.join(
        f"### {fid}: {facts[fid]['topic']}\n\n> {facts[fid]['statement']}\n\n"
        f"Source: `{fid}`; owner `{facts[fid]['owner_department_id']}`; effective {facts[fid]['effective_date']}."
        for fid in fact_ids
    )
    template_text = (TEMPLATES / f'{template_name}.md').read_text(encoding='utf-8')
    created_date = company['as_of_date']
    effective_date = max((facts[fid]['effective_date'] for fid in fact_ids), default=created_date)
    expiry_date = None
    status = 'draft'
    restricted = document_id == 'doc_005'
    confidentiality = 'confidential' if restricted else 'internal'
    access = dict(audience='restricted' if restricted else 'all_employees',
                  role_ids=['role_compliance', 'role_manager'] if restricted else [],
                  department_ids=['dep_007', 'dep_008'] if restricted else [], employee_ids=[])
    context = dict(company_name=company['company']['name'], industry=company['company']['industry'],
                   country=company['company']['headquarters_country'], currency=company['company']['currency'],
                   employee_count=len(employees), department_count=len(departments), client_count=len(company['clients']),
                   as_of_date=company['as_of_date'], owner_name=departments[owner_id]['name'],
                   department_table='\n'.join(department_rows), client_table='\n'.join(client_rows), fact_blocks=fact_blocks)
    if spec == DIRECTORY_SPEC:
        roster = []
        for eid, employee in sorted(employees.items()):
            department_id = employee['department_id']
            department = departments[department_id]['name']
            roster.append(f"- {employee['name']} ({eid}) — {employee['job_title']}, {department}")
            refs.update({('employees', eid), ('departments', department_id)})
        context['employee_roster'] = '\n'.join(roster)
    if spec == COMPANY_DIRECTORY_SPEC:
        context['client_roster'] = '\n'.join(
            f"- {client['name']} ({client['client_id']}) — {client['industry']}, {client['country']}"
            for client in sorted(company['clients'], key=lambda item: item['client_id'])
        )
        context['department_roster'] = '\n'.join(
            f"- {department['name']} ({did}) — led by {employees[department['head_employee_id']]['name']}"
            for did, department in sorted(departments.items())
        )
        refs.update(('clients', client['client_id']) for client in company['clients'])
        refs.update(('departments', did) for did in departments)
        refs.update(('employees', department['head_employee_id']) for department in departments.values())
        refs.update(('roles', role['role_id']) for role in company['roles'])
    if spec == PROJECT_DIRECTORY_SPEC:
        projects = load_projects(company)
        clients = {client['client_id']: client['name'] for client in company['clients']}
        roster = {project['project_id']: (
            f"- {project['name']} ({project['project_id']}) — {clients[project['client_id']]} · "
            f"{project['status']}. {project['summary']}"
        ) for project in projects}
        for label, group in (
            ('project', projects),
            ('open', [project for project in projects if project['status'] == 'Open for staffing']),
            ('active', [project for project in projects if project['status'] == 'In progress']),
        ):
            context[f'{label}_count'] = len(group)
            context[f'{label}_roster'] = '\n'.join(roster[project['project_id']] for project in group)
        refs.update(('clients', project['client_id']) for project in projects)
    if template_name == 'historical_ai_policy':
        status = 'superseded'
        expiry_date = effective_date
        effective_date = (date.fromisoformat(expiry_date) - timedelta(days=90)).isoformat()
        created_date = effective_date
        context.update(effective_date=effective_date, expiry_date=expiry_date)
    if record is not None:
        status = 'recorded'
        created_date = (date.fromisoformat(effective_date) + timedelta(days=record['days_after_policy'])).isoformat()
        if created_date > company['as_of_date']:
            raise ValueError(f'{document_id}: case date exceeds the company snapshot date')
        effective_date = created_date
        confidentiality = record['confidentiality']
        access = {key: record[key] for key in ('role_ids', 'department_ids', 'employee_ids')}
        access['audience'] = 'all_employees' if confidentiality == 'internal' else 'restricted'
        known_roles = {role['role_id'] for role in company['roles']}
        if (set(access['role_ids']) - known_roles or set(access['department_ids']) - departments.keys()
                or set(access['employee_ids']) - employees.keys()):
            raise ValueError(f'{document_id}: unknown access allowlist entry')
        if (access['audience'] == 'restricted') != any(access[key] for key in ('role_ids', 'department_ids', 'employee_ids')):
            raise ValueError(f'{document_id}: invalid audience configuration')
        refs.update(('employees', eid) for eid in access['employee_ids'])
        client_note = ''
        if record['client_id']:
            client = next(c for c in company['clients'] if c['client_id'] == record['client_id'])
            refs.add(('clients', client['client_id']))
            client_note = f"Client: {client['name']} (`{client['client_id']}`).\n\n"
        context.update(context=client_note + record['context'], decision=record['decision'],
                       evidence=record['evidence'], follow_up=record['follow_up'])
    body = (f'# {title}\n\n{NOTICE}\n\n'
            f'Logical document: `{document_id}` | Status: {status} | Classification: {confidentiality}\n\n'
            f"Owner: {departments[owner_id]['name']} (`{owner_id}`) | Effective: {effective_date} | Snapshot: {company['as_of_date']}\n\n"
            'This is an internal synthetic source, not an authentic external regulation or proof of compliance. '
            'Examples explain the supplied facts and do not add approved policy terms.\n\n'
            + Template(template_text).substitute(context).rstrip() + '\n')
    metadata = dict(
        schema_version='1.0.0', document_id=document_id, title=title, knowledge_type=kind,
        is_synthetic=True, status=status, owner_department_id=owner_id, confidentiality=confidentiality,
        access=access, created_date=created_date, effective_date=effective_date,
        expiry_date=expiry_date, supersedes_version_id=predecessor, content_sha256=sha256(body),
        provenance=dict(dataset_version=company['dataset_version'], dataset_sha256=sha256(serialize(company)),
                        source_fact_ids=fact_ids,
                        source_entities=[dict(collection=collection, id=eid) for collection, eid in sorted(refs)],
                        template_name=f'{template_name}.md', template_version='1.0.0', template_sha256=sha256(template_text),
                        template_contract_sha256=sha256(contract_text),
                        generator_version='1.0.0', method='authored_template', llm=None),
    )
    if record is not None:
        metadata['provenance']['record_spec_sha256'] = sha256(serialize(record))
    if spec == PROJECT_DIRECTORY_SPEC:
        metadata['provenance']['record_spec_sha256'] = sha256(serialize(projects))
    edition = 2 if predecessor else 1
    metadata['version_id'] = f"{document_id}_v{edition}_{sha256(serialize(metadata))[:16]}"
    return metadata, body


def _render_corpus(company: dict, legacy: bool = False, *, manifest_version: str = LATEST_MANIFEST_VERSION) -> list[tuple[dict, str]]:
    if legacy:
        return [_render(company, spec) for spec in SPECS]
    history = _render(company, HISTORICAL_SPEC)
    documents = [_render(company, spec, predecessor=history[0]['version_id'] if spec[0] == 'doc_003' else None)
                 for spec in SPECS]
    records = json.loads((TEMPLATES / 'records.json').read_text(encoding='utf-8'))
    for record in records:
        fact_numbers = [int(fid.removeprefix('fact_')) for fid in record['source_fact_ids']]
        spec = (record['document_id'], 'operational_record', record['title'],
                record['owner_department_id'], 'internal_record', fact_numbers)
        documents.append(_render(company, spec, record=record))
    if [metadata['document_id'] for metadata, _ in documents] != [f'doc_{i:03}' for i in range(1, 31)]:
        raise ValueError('Corpus must contain one current edition of each document doc_001 through doc_030')
    documents.extend(_render(company, spec) for version, spec in DIRECTORY_VERSIONS.items() if version <= manifest_version)
    return [*documents, history]


def validate_document(metadata: dict, body: str, company: dict) -> None:
    """Check schema plus exact reproduction against this snapshot and template.

    Exact reproduction detects drift from the supported authored templates; it is
    not a semantic fact checker for arbitrary LLM prose or external documents.
    """
    validate_company(company)
    check_schema(metadata, 'document.schema.json')
    expected = dict((m['version_id'], (m, content)) for m, content in _render_corpus(company))
    original = SPECS[2]
    legacy_metadata, legacy_body = _render(company, original)
    expected[legacy_metadata['version_id']] = (legacy_metadata, legacy_body)
    _validate_matches(metadata, body, expected)


def _validate_matches(metadata: dict, body: str, expected: dict) -> None:
    expected_metadata, expected_body = expected.get(metadata['version_id'], (None, None))
    if metadata != expected_metadata:
        raise ValueError(f"{metadata['document_id']}: metadata, provenance, or version mismatch")
    if body != expected_body:
        raise ValueError(f"{metadata['document_id']}: content mismatch against canonical template rendering")


def generate_documents(company: dict) -> list[tuple[dict, str]]:
    validate_company(company)
    documents = _render_corpus(company)
    for metadata, _ in documents:
        check_schema(metadata, 'document.schema.json')
    return documents


def _manifest(company: dict, documents: list[tuple[dict, str]]) -> dict:
    directory_versions = {spec[0]: version for version, spec in DIRECTORY_VERSIONS.items()}
    version = max(directory_versions.get(metadata['document_id'], '1.0.0') for metadata, _ in documents)
    manifest = dict(schema_version=version, is_synthetic=True,
                    dataset_sha256=sha256(serialize(company)), document_versions=[])
    for metadata, _ in documents:
        key = 'historical_versions' if metadata['status'] == 'superseded' else 'document_versions'
        manifest.setdefault(key, []).append(dict(document_id=metadata['document_id'], version_id=metadata['version_id']))
    return manifest


def write_documents(company: dict, output: Path) -> dict:
    documents = generate_documents(company)
    manifest = _manifest(company, documents)
    check_schema(manifest, 'document-manifest.schema.json')
    # Preflight all version paths before any mutation. Existing versions are immutable.
    artifacts = []
    for metadata, body in documents:
        folder = output / metadata['version_id']
        for path, content in [(folder / 'content.md', body), (folder / 'metadata.json', serialize(metadata))]:
            if path.exists() and path.read_text(encoding='utf-8') != content:
                raise ValueError(f'Refusing to overwrite modified version artifact: {path}')
            artifacts.append((path, content))
    for path, content in artifacts:
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_text(content, encoding='utf-8')
    output.mkdir(parents=True, exist_ok=True)
    # Publish the manifest only after every referenced artifact is written.
    temporary = output / 'manifest.json.tmp'
    temporary.write_text(serialize(manifest), encoding='utf-8')
    temporary.replace(output / 'manifest.json')
    return manifest


def validate_directory(company: dict, output: Path) -> dict:
    validate_company(company)
    manifest = json.loads((output / 'manifest.json').read_text(encoding='utf-8'))
    check_schema(manifest, 'document-manifest.schema.json')
    if manifest['dataset_sha256'] != sha256(serialize(company)):
        raise ValueError('Manifest company snapshot mismatch')
    documents = _render_corpus(company, legacy='historical_versions' not in manifest,
                               manifest_version=manifest['schema_version'])
    if manifest != _manifest(company, documents):
        raise ValueError('Manifest does not match the expected document versions and policy history')
    expected = {m['version_id']: (m, content) for m, content in documents}
    entries = manifest['document_versions'] + manifest.get('historical_versions', [])
    for entry in entries:
        folder = output / entry['version_id']
        metadata = json.loads((folder / 'metadata.json').read_text(encoding='utf-8'))
        if metadata.get('version_id') != entry['version_id'] or metadata.get('document_id') != entry['document_id']:
            raise ValueError('Manifest document/version mismatch')
        check_schema(metadata, 'document.schema.json')
        _validate_matches(metadata, (folder / 'content.md').read_text(encoding='utf-8'), expected)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--company', type=Path, default=Path('data/company/meridian.json'))
    parser.add_argument('--output', type=Path, default=Path('data/bronze/synthetic'))
    parser.add_argument('--validate', action='store_true', help='Validate the manifest and referenced files')
    args = parser.parse_args()
    try:
        company = json.loads(args.company.read_text(encoding='utf-8'))
        manifest = validate_directory(company, args.output) if args.validate else write_documents(company, args.output)
        action = 'Validated' if args.validate else 'Generated'
        print(f"{action} {len(manifest['document_versions'])} current documents and "
              f"{len(manifest.get('historical_versions', []))} historical versions in {args.output}")
    except (ValueError, OSError, KeyError) as error:
        parser.exit(1, f'Error: {error}\n')


if __name__ == '__main__':
    main()
