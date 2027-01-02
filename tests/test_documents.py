import copy
import json
import tempfile
import unittest
from collections import Counter
from pathlib import Path

from jsonschema import Draft202012Validator

from pipelines.synthetic.company import generate_company, serialize
from pipelines.synthetic.documents import (
    NOTICE, ROOT, SPECS, _manifest, _render, can_read, generate_documents, sha256,
    validate_directory, validate_document, write_documents,
)
from pipelines.synthetic.projects import load_projects


class DocumentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.company = generate_company()
        cls.documents = generate_documents(cls.company)

    def test_schemas_are_valid(self):
        for filename in ['document.schema.json', 'document-manifest.schema.json']:
            with self.subTest(filename=filename):
                Draft202012Validator.check_schema(json.loads((ROOT / 'schemas' / filename).read_text()))

    def test_complete_detailed_grounded_batch(self):
        self.assertEqual(len(self.documents), 34)
        facts = {f['fact_id']: f for f in self.company['policy_facts']}
        for metadata, body in self.documents:
            with self.subTest(title=metadata['title']):
                self.assertIn(NOTICE, body)
                if metadata['document_id'] == 'doc_031':
                    self.assertEqual(body.count('\n- '), len(self.company['employees']))
                    for employee in self.company['employees']:
                        self.assertIn(f"{employee['name']} ({employee['employee_id']})", body)
                        self.assertNotIn(employee['email'], body)
                    self.assertEqual(metadata['effective_date'], self.company['as_of_date'])
                    self.assertEqual(metadata['access']['audience'], 'all_employees')
                elif metadata['document_id'] == 'doc_032':
                    for client in self.company['clients']:
                        self.assertIn(f"{client['name']} ({client['client_id']})", body)
                        self.assertNotIn(client['account_owner_employee_id'], body)
                    self.assertNotIn('Data categories', body)
                    self.assertIn('Admin is an application role', body)
                    self.assertEqual(metadata['access']['audience'], 'all_employees')
                elif metadata['document_id'] == 'doc_033':
                    projects = load_projects(self.company)
                    counts = Counter(project['client_id'] for project in projects)
                    self.assertEqual(set(counts), {client['client_id'] for client in self.company['clients']})
                    self.assertTrue(all(1 <= count <= 2 for count in counts.values()))
                    self.assertEqual(metadata['access']['audience'], 'all_employees')
                    self.assertEqual(metadata['effective_date'], self.company['as_of_date'])
                    self.assertTrue(all(f"({project['project_id']})" in body for project in projects))
                elif metadata['status'] == 'draft':
                    self.assertGreater(len(body.split()), 700)
                    self.assertGreaterEqual(body.count('\n## '), 7)
                else:
                    self.assertGreater(len(body.split()), 200)
                    self.assertGreaterEqual(body.count('\n## '), 4)
                self.assertEqual(metadata['content_sha256'], sha256(body))
                for fid in metadata['provenance']['source_fact_ids']:
                    self.assertIn(facts[fid]['statement'], body)
                self.assertEqual(metadata['provenance']['method'], 'authored_template')
                self.assertIsNone(metadata['provenance']['llm'])

    def test_reproducibility_and_snapshot_identity(self):
        self.assertEqual(self.documents, generate_documents(self.company))
        changed = generate_documents(generate_company(seed=7))
        self.assertEqual([m['document_id'] for m, _ in self.documents], [m['document_id'] for m, _ in changed])
        self.assertTrue(all(a['version_id'] != b['version_id'] for (a, _), (b, _) in zip(self.documents, changed)))

    def test_tampering_is_rejected(self):
        original, body = self.documents[2]
        mutations = {
            'synthetic label': lambda m: m.__setitem__('is_synthetic', False),
            'owner': lambda m: m.__setitem__('owner_department_id', 'dep_999'),
            'effective date': lambda m: m.__setitem__('effective_date', '2099-01-01'),
            'hash': lambda m: m.__setitem__('content_sha256', '0' * 64),
            'source facts': lambda m: m['provenance'].__setitem__('source_fact_ids', ['fact_999']),
            'snapshot': lambda m: m['provenance'].__setitem__('dataset_sha256', '0' * 64),
            'permissions': lambda m: m['access'].__setitem__('employee_ids', ['emp_999']),
            'version': lambda m: m.__setitem__('version_id', 'doc_003_v1_' + '0' * 16),
            'llm provenance': lambda m: m['provenance'].__setitem__('llm', {'model': 'unrecorded'}),
        }
        for name, mutate in mutations.items():
            with self.subTest(name=name):
                metadata = copy.deepcopy(original)
                mutate(metadata)
                with self.assertRaises(ValueError):
                    validate_document(metadata, body, self.company)
        for altered in [body.replace(NOTICE, ''), body + '\nInvented approval.\n', body.replace('written Security and client approval', 'manager approval')]:
            with self.subTest(content=sha256(altered)):
                with self.assertRaisesRegex(ValueError, 'content mismatch'):
                    validate_document(original, altered, self.company)

    def test_changed_policy_requires_template_review(self):
        changed = copy.deepcopy(self.company)
        changed['policy_facts'][5]['statement'] = 'Full-time employees receive 25 days of leave.'
        with self.assertRaisesRegex(ValueError, 'policy changed'):
            generate_documents(changed)

    def test_superseded_policy_requires_explicit_version_selection(self):
        changed = copy.deepcopy(self.company)
        new_fact = copy.deepcopy(changed['policy_facts'][0])
        new_fact.update(fact_id='fact_013', supersedes_fact_id='fact_001', effective_date=changed['as_of_date'])
        changed['policy_facts'].append(new_fact)
        with self.assertRaisesRegex(ValueError, 'superseded'):
            generate_documents(changed)

    def test_access_boundaries(self):
        restricted = self.documents[4][0]
        employees = self.company['employees']
        ordinary = next(e for e in employees if e['department_id'] == 'dep_002' and e['role_ids'] == ['role_employee'])
        admin = next(e for e in employees if 'role_admin' in e['role_ids'] and 'role_manager' not in e['role_ids'])
        manager = next(e for e in employees if 'role_manager' in e['role_ids'])
        compliance = next(e for e in employees if 'role_compliance' in e['role_ids'])
        delivery = next(e for e in employees if e['department_id'] == 'dep_008' and e['role_ids'] == ['role_employee'])
        for employee, expected in [(ordinary, False), (admin, False), (manager, True), (compliance, True), (delivery, True)]:
            with self.subTest(employee=employee['employee_id']):
                self.assertEqual(can_read(restricted, self.company, employee['employee_id']), expected)
        self.assertFalse(can_read(restricted, self.company, 'emp_999'))
        self.assertTrue(can_read(self.documents[0][0], self.company, ordinary['employee_id']))
        self.assertFalse(can_read(self.documents[0][0], self.company, 'emp_999'))
        empty = copy.deepcopy(restricted)
        empty['access'].update(role_ids=[], department_ids=[], employee_ids=[])
        self.assertFalse(can_read(empty, self.company, manager['employee_id']))
        empty['access']['employee_ids'] = [ordinary['employee_id']]
        self.assertTrue(can_read(empty, self.company, ordinary['employee_id']))

    def test_restricted_personnel_record_and_policy_history(self):
        documents = {m['document_id']: m for m, _ in self.documents if m['status'] != 'superseded'}
        personnel = documents['doc_019']
        self.assertTrue(can_read(personnel, self.company, 'emp_007'))
        self.assertFalse(can_read(personnel, self.company, 'emp_008'))
        hr = next(e['employee_id'] for e in self.company['employees'] if e['department_id'] == 'dep_005')
        self.assertTrue(can_read(personnel, self.company, hr))
        archived = next(m for m, _ in self.documents if m['status'] == 'superseded')
        current = documents['doc_003']
        self.assertEqual(archived['document_id'], current['document_id'])
        self.assertEqual(current['supersedes_version_id'], archived['version_id'])
        self.assertLess(archived['effective_date'], archived['expiry_date'])
        self.assertEqual(current['effective_date'], archived['expiry_date'])

    def test_legacy_manifest_remains_readable_and_upgrades_in_place(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            legacy = [_render(self.company, spec) for spec in SPECS]
            original_manifest = _manifest(self.company, legacy)
            for metadata, body in legacy:
                folder = output / metadata['version_id']
                folder.mkdir()
                (folder / 'content.md').write_text(body, encoding='utf-8')
                (folder / 'metadata.json').write_text(serialize(metadata), encoding='utf-8')
            (output / 'manifest.json').write_text(serialize(original_manifest), encoding='utf-8')
            self.assertEqual(validate_directory(self.company, output), original_manifest)
            updated = write_documents(self.company, output)
            self.assertEqual(len(updated['document_versions']), 33)
            self.assertEqual(len(updated['historical_versions']), 1)
            self.assertEqual(validate_directory(self.company, output), updated)
            old_ai, body = legacy[2]
            self.assertEqual((output / old_ai['version_id'] / 'content.md').read_text(encoding='utf-8'), body)

    def test_files_roundtrip_idempotency_and_immutable_artifacts(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            manifest = write_documents(self.company, output)
            validate_directory(self.company, output)
            first_files = {p.relative_to(output): p.read_bytes() for p in output.rglob('*') if p.is_file()}
            self.assertEqual(manifest, write_documents(self.company, output))
            self.assertEqual(first_files, {p.relative_to(output): p.read_bytes() for p in output.rglob('*') if p.is_file()})
            version = manifest['document_versions'][0]['version_id']
            content = output / version / 'content.md'
            content.write_text('tampered')
            with self.assertRaises(ValueError):
                validate_directory(self.company, output)
            with self.assertRaisesRegex(ValueError, 'Refusing to overwrite'):
                write_documents(self.company, output)
            self.assertEqual(content.read_text(), 'tampered')

    def test_manifest_rejects_omissions_and_path_traversal(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            original = write_documents(self.company, output)
            missing = copy.deepcopy(original)
            missing['document_versions'].pop()
            traversal = copy.deepcopy(original)
            traversal['document_versions'][0]['version_id'] = '../outside'
            duplicate = copy.deepcopy(original)
            duplicate['document_versions'][1] = duplicate['document_versions'][0]
            for manifest in [missing, traversal, duplicate]:
                (output / 'manifest.json').write_text(serialize(manifest))
                with self.assertRaises(ValueError):
                    validate_directory(self.company, output)

    def test_manifest_snapshot_mismatch(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            write_documents(self.company, output)
            with self.assertRaisesRegex(ValueError, 'snapshot mismatch'):
                validate_directory(generate_company(seed=7), output)


if __name__ == '__main__':
    unittest.main()
