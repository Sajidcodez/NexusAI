"""Manage local API accounts without passing passwords on the command line."""

import argparse
import getpass
import json
import sqlite3
import sys
from pathlib import Path

from pipelines.api.identity import DEFAULT_DB, IdentityStore, initialize
from pipelines.synthetic.company import validate_company


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init")
    create = commands.add_parser("create")
    create.add_argument("username")
    create.add_argument("employee_id")
    create.add_argument("--company", type=Path, default=Path("data/company/meridian.json"))
    for command in ("revoke", "disable", "enable"):
        commands.add_parser(command).add_argument("username")
    commands.add_parser("audit").add_argument("--limit", type=int, default=20)
    args = parser.parse_args()
    try:
        if args.command == "init":
            initialize(args.db)
            print(f"Identity database ready at {args.db}")
            return
        store = IdentityStore(args.db)
        if args.command == "create":
            company = json.loads(args.company.read_bytes())
            validate_company(company)
            if args.employee_id not in {employee["employee_id"] for employee in company["employees"]}:
                raise ValueError("Employee is missing from the selected company snapshot")
            if not sys.stdin.isatty():
                raise ValueError("Run account creation in an interactive terminal")
            password = getpass.getpass("Password: ")
            if password != getpass.getpass("Repeat password: "):
                raise ValueError("Passwords do not match")
            store.create_account(args.username, args.employee_id, password)
            print(f"Created account for {args.employee_id}")
        elif args.command == "audit":
            print(json.dumps(store.recent_audit(args.limit), indent=2))
        elif args.command == "enable":
            store.enable(args.username)
            print("Account enabled")
        else:
            revoked = store.revoke(args.username, disable=args.command == "disable")
            print(f"Revoked {revoked} sessions")
    except (ValueError, OSError, KeyError, sqlite3.Error) as error:
        parser.exit(1, f"Error: {error}\n")


if __name__ == "__main__":
    main()
