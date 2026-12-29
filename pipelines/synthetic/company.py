"""Generate and validate a reproducible, fictional Meridian snapshot.

Run from the repository root: python -m pipelines.synthetic.company --help
"""

import argparse
import json
import random
from datetime import date, timedelta
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker

SCHEMA_PATH = Path(__file__).resolve().parents[2] / "schemas/company.schema.json"
DEPARTMENTS = [
    ("Executive", 5, "Chief Executive Officer", "Strategy Analyst"),
    ("Engineering", 25, "VP of Engineering", "Software Engineer"),
    ("Cloud and IT", 15, "IT Director", "Cloud Engineer"),
    ("Cybersecurity and Compliance", 10, "Security Director", "Security Analyst"),
    ("Human Resources", 8, "HR Director", "HR Specialist"),
    ("Finance", 8, "Finance Director", "Financial Analyst"),
    ("Sales and Client Success", 14, "Sales Director", "Account Manager"),
    ("Delivery and Operations", 15, "Operations Director", "Project Manager"),
]
ROLES = {
    "role_employee": "Standard employee access; document permissions still apply.",
    "role_manager": "Management audience membership; document permissions still apply.",
    "role_compliance": "Compliance review audience membership; document permissions still apply.",
    "role_admin": "Application administration; no automatic confidential document access.",
}
CLIENTS = [
    ("Aster Vale Health", "Healthcare", "US", ["business", "personal", "health"]),
    ("Birch Lantern Finance", "Financial services", "US", ["business", "personal", "financial"]),
    ("Cobalt Meadow Retail", "Retail", "CA", ["business", "personal"]),
    ("Dune Harbor Logistics", "Logistics", "GB", ["business", "personal"]),
    ("Elm Circuit Software", "Software", "US", ["business", "source_code"]),
    ("Fable Ridge Energy", "Energy", "US", ["business"]),
    ("Grove Atlas Learning", "Education", "CA", ["business", "personal"]),
    ("Haven Loom Manufacturing", "Manufacturing", "DE", ["business", "source_code"]),
    ("Iris Beacon Health", "Healthcare", "US", ["business", "personal", "health"]),
    ("Juniper Crest Insurance", "Insurance", "GB", ["business", "personal", "financial"]),
]
# Fictional internal decisions, not statements of legal requirements.
POLICIES = [
    (4, "external_ai", "Confidential or client data must not be uploaded to external AI services without written Security and client approval."),
    (4, "classification", "Company information is classified as public, internal, confidential, or restricted by its owner."),
    (3, "access_review", "System owners review access quarterly and remove access when an employee leaves."),
    (4, "incident_reporting", "Employees report suspected security incidents to Security immediately through the internal incident channel."),
    (5, "remote_work", "Employees may work remotely within their employment country with manager approval."),
    (5, "paid_leave", "Full-time employees receive 20 days of annual paid leave, subject to manager scheduling approval."),
    (6, "expenses", "Expenses above USD 500 require written manager approval before purchase."),
    (7, "client_data", "Client data use is limited to the approved project purpose and applicable contract terms."),
    (2, "code_review", "Production code changes require review by another engineer before merging."),
    (3, "backups", "Production backups are performed daily and restore exercises are performed quarterly."),
    (4, "policy_review", "Policy owners review internal policies annually and record superseded versions."),
    (8, "project_handover", "Project closure includes an owner-approved handover and a review of client data retention requirements."),
]


def serialize(dataset: dict) -> str:
    return json.dumps(dataset, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def validate_company(dataset: dict) -> None:
    """Raise ValueError on structural, reference, or business-rule failures."""
    schema = json.loads(SCHEMA_PATH.read_text())
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    errors = sorted(validator.iter_errors(dataset), key=lambda error: str(list(error.path)))
    if errors:
        error = errors[0]
        raise ValueError(f"{'/'.join(map(str, error.path))}: {error.message}")

    def require(condition, message):
        if not condition:
            raise ValueError(message)

    indexes = {}
    for collection, key, count in [
        ("departments", "department_id", 8), ("employees", "employee_id", 100),
        ("clients", "client_id", 10), ("roles", "role_id", 4),
        ("policy_facts", "fact_id", None),
    ]:
        records = dataset[collection]
        require(count is None or len(records) == count, f"{collection}: expected {count} records")
        indexes[collection] = {record[key]: record for record in records}
        require(len(indexes[collection]) == len(records), f"{collection}: duplicate {key}")
    employees, departments = indexes["employees"], indexes["departments"]
    facts = indexes["policy_facts"]
    require(len({e["email"] for e in employees.values()}) == len(employees), "employees: duplicate email")
    require(sum(e["manager_id"] is None for e in employees.values()) == 1, "employees: expected one root leader")
    as_of = date.fromisoformat(dataset["as_of_date"])
    for eid, employee in employees.items():
        require(employee["department_id"] in departments, f"{eid}: unknown department")
        require(set(employee["role_ids"]) <= indexes["roles"].keys(), f"{eid}: unknown role")
        require(date.fromisoformat(employee["hire_date"]) <= as_of, f"{eid}: future hire date")
        seen, current = set(), eid
        while current is not None:
            require(current in employees, f"{eid}: unknown manager {current}")
            require(current not in seen, f"{eid}: reporting cycle at {current}")
            seen.add(current)
            current = employees[current]["manager_id"]
    for did, department in departments.items():
        head = employees.get(department["head_employee_id"])
        require(head is not None and head["department_id"] == did, f"{did}: invalid department head")
    for cid, client in indexes["clients"].items():
        require(client["account_owner_employee_id"] in employees, f"{cid}: unknown account owner")
    for fid, fact in facts.items():
        require(fact["owner_department_id"] in departments, f"{fid}: unknown policy owner")
        require(date.fromisoformat(fact["effective_date"]) <= as_of, f"{fid}: future policy date")
        seen, current = set(), fid
        while current is not None:
            require(current in facts, f"{fid}: unknown superseded fact {current}")
            require(current not in seen, f"{fid}: fact supersession cycle")
            seen.add(current)
            newer = facts[current]
            older_id = newer["supersedes_fact_id"]
            if older_id in facts:
                older = facts[older_id]
                require(newer["topic"] == older["topic"] and newer["owner_department_id"] == older["owner_department_id"], f"{current}: incompatible superseded fact")
                require(newer["effective_date"] > older["effective_date"], f"{current}: supersession must advance date")
            current = older_id


def generate_company(seed: int = 42, as_of_date: str = "2026-12-28") -> dict:
    if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0:
        raise ValueError("seed must be a nonnegative integer")
    as_of = date.fromisoformat(as_of_date)
    rng = random.Random(seed)
    first = "Amara Ben Clara Dev Elena Farah Gabriel Hana Imani Julian Kai Leila Mateo Nadia Owen Priya Quinn Rafael Sofia Theo".split()
    last = "Adams Brooks Chen Das Evans Flores Grant Hassan Ito Jones Kim Lopez Morgan Novak Okafor Patel Reed Singh Tran Williams".split()
    names = [(a, b) for a in first for b in last]
    rng.shuffle(names)
    employees, departments = [], []
    for d, (name, count, head_title, title) in enumerate(DEPARTMENTS, 1):
        head_id = f"emp_{len(employees) + 1:03d}"
        departments.append(dict(department_id=f"dep_{d:03d}", name=name, head_employee_id=head_id, is_synthetic=True))
        for offset in range(count):
            number = len(employees) + 1
            eid = f"emp_{number:03d}"
            given, surname = names[number - 1]
            role_ids = ["role_employee"]
            if offset == 0:
                role_ids.append("role_manager")
            if d == 4:
                role_ids.append("role_compliance")
            if d == 3 and offset < 2:
                role_ids.append("role_admin")
            employees.append(dict(
                employee_id=eid, name=f"{given} {surname}", email=f"{given}.{surname}".lower() + "@meridian.example",
                job_title=head_title if offset == 0 else title,
                hire_date=(as_of - timedelta(days=rng.randint(30, 2500))).isoformat(),
                department_id=f"dep_{d:03d}",
                manager_id=None if number == 1 else ("emp_001" if offset == 0 else head_id),
                role_ids=sorted(role_ids), is_synthetic=True,
            ))
    owners = [e["employee_id"] for e in employees if e["department_id"] == "dep_007"]
    dataset = dict(
        schema_version="1.0.0", dataset_version="1.0.0", seed=seed, as_of_date=as_of_date, is_synthetic=True,
        company=dict(company_id="cmp_001", name="Meridian Technologies", industry="Technology consulting", headquarters_country="US", currency="USD", is_synthetic=True),
        departments=departments, employees=employees,
        clients=[dict(client_id=f"cli_{i:03d}", name=n, industry=sector, country=country, data_categories=categories,
                      account_owner_employee_id=owners[i - 1], is_synthetic=True)
                 for i, (n, sector, country, categories) in enumerate(CLIENTS, 1)],
        roles=[dict(role_id=rid, name=rid.removeprefix("role_").title(), description=description, is_synthetic=True) for rid, description in sorted(ROLES.items())],
        policy_facts=[dict(fact_id=f"fact_{i:03d}", topic=topic, statement=statement, effective_date=(as_of - timedelta(days=30)).isoformat(),
                           owner_department_id=f"dep_{owner:03d}", supersedes_fact_id=None, is_synthetic=True)
                      for i, (owner, topic, statement) in enumerate(POLICIES, 1)],
    )
    validate_company(dataset)
    return dataset


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--as-of-date", default="2026-12-28")
    parser.add_argument("--output", type=Path, default=Path("data/company/meridian.json"))
    parser.add_argument("--validate", type=Path, help="Validate an existing snapshot instead of generating")
    args = parser.parse_args()
    try:
        if args.validate:
            validate_company(json.loads(args.validate.read_text()))
            print(f"Validated {args.validate}")
        else:
            dataset = generate_company(args.seed, args.as_of_date)
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(serialize(dataset), encoding="utf-8")
            print(f"Generated synthetic dataset: {args.output} (8 departments, 100 employees, 10 clients, 12 policy facts)")
    except (ValueError, OSError) as error:
        parser.exit(1, f"Error: {error}\n")


if __name__ == "__main__":
    main()
