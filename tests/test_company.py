import copy
import unittest

from pipelines.synthetic.company import generate_company, serialize, validate_company


class CompanyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dataset = generate_company()

    def test_mvp_and_reproducibility(self):
        self.assertEqual(serialize(self.dataset), serialize(generate_company()))
        self.assertNotEqual(serialize(self.dataset), serialize(generate_company(seed=7)))
        for collection, count in [('departments', 8), ('employees', 100), ('clients', 10), ('roles', 4)]:
            self.assertEqual(len(self.dataset[collection]), count)

    def test_changed_seed_preserves_entity_ids(self):
        other = generate_company(seed=7)
        self.assertEqual([e['employee_id'] for e in self.dataset['employees']],
                         [e['employee_id'] for e in other['employees']])

    def test_invalid_snapshots_are_rejected(self):
        def change(collection, index, field, value):
            return lambda data: data[collection][index].__setitem__(field, value)

        cases = {
            'missing synthetic label': lambda data: data['company'].pop('is_synthetic'),
            'false synthetic label': change('employees', 0, 'is_synthetic', False),
            'bad email domain': change('employees', 0, 'email', 'person@example.com'),
            'bad date': change('employees', 0, 'hire_date', '2026-02-30'),
            'future hire': change('employees', 0, 'hire_date', '2099-01-01'),
            'duplicate email': change('employees', 1, 'email', self.dataset['employees'][0]['email']),
            'duplicate ID': change('employees', 1, 'employee_id', 'emp_001'),
            'unknown department': change('employees', 1, 'department_id', 'dep_999'),
            'unknown role': change('employees', 1, 'role_ids', ['role_unknown']),
            'unknown manager': change('employees', 1, 'manager_id', 'emp_999'),
            'self manager': change('employees', 1, 'manager_id', 'emp_002'),
            'reporting cycle': change('employees', 0, 'manager_id', 'emp_002'),
            'extra root': change('employees', 1, 'manager_id', None),
            'bad head': change('departments', 0, 'head_employee_id', 'emp_006'),
            'missing head': change('departments', 0, 'head_employee_id', None),
            'bad account owner': change('clients', 0, 'account_owner_employee_id', 'emp_999'),
            'bad fact owner': change('policy_facts', 0, 'owner_department_id', 'dep_999'),
            'future fact': change('policy_facts', 0, 'effective_date', '2099-01-01'),
            'unknown predecessor': change('policy_facts', 0, 'supersedes_fact_id', 'fact_999'),
            'self supersession': change('policy_facts', 0, 'supersedes_fact_id', 'fact_001'),
            'incompatible supersession': change('policy_facts', 1, 'supersedes_fact_id', 'fact_001'),
            'wrong count': lambda data: data['clients'].pop(),
        }
        for name, mutate in cases.items():
            with self.subTest(name=name):
                data = copy.deepcopy(self.dataset)
                mutate(data)
                with self.assertRaises(ValueError):
                    validate_company(data)

    def test_valid_policy_history(self):
        data = copy.deepcopy(self.dataset)
        newer = copy.deepcopy(data['policy_facts'][0])
        newer.update(fact_id='fact_013', effective_date=data['as_of_date'], supersedes_fact_id='fact_001')
        data['policy_facts'].append(newer)
        validate_company(data)
        newer['effective_date'] = data['policy_facts'][0]['effective_date']
        with self.assertRaisesRegex(ValueError, 'advance date'):
            validate_company(data)

    def test_reporting_cycle_with_valid_root(self):
        data = copy.deepcopy(self.dataset)
        data['employees'][1]['manager_id'] = 'emp_003'
        data['employees'][2]['manager_id'] = 'emp_002'
        with self.assertRaisesRegex(ValueError, 'reporting cycle'):
            validate_company(data)

    def test_negative_seed(self):
        with self.assertRaises(ValueError):
            generate_company(seed=-1)


if __name__ == '__main__':
    unittest.main()
