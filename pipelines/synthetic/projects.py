"""Load the authored project fixtures tied to stable client IDs."""

import json
import re
from collections import Counter
from pathlib import Path

PROJECT_STATUSES = ("Open for staffing", "In progress", "Planned", "Completed")
CATALOG = Path(__file__).with_name("templates") / "projects.json"


def load_projects(company: dict) -> list[dict]:
    projects = json.loads(CATALOG.read_bytes())
    if not isinstance(projects, list) or not all(isinstance(project, dict) for project in projects):
        raise ValueError("The project catalog must contain a list of project objects")
    clients = {client["client_id"] for client in company["clients"]}
    ids = set()
    names = set()
    counts = Counter()
    fields = {"project_id", "client_id", "name", "status", "summary"}
    for project in projects:
        if project.keys() != fields or not all(isinstance(value, str) and value.strip() == value
                                              and value and "\n" not in value and "\r" not in value
                                              for value in project.values()):
            raise ValueError("Each project must have an ID, client, name, status and one-line summary")
        project_id, name = project["project_id"], project["name"].casefold()
        if not re.fullmatch(r"prj_[0-9]{3}", project_id) or project_id in ids or name in names:
            raise ValueError("Project IDs and names must be unique, with IDs in prj_000 format")
        if project["client_id"] not in clients or project["status"] not in PROJECT_STATUSES:
            raise ValueError("Every project must reference a known client and staffing status")
        ids.add(project_id)
        names.add(name)
        counts[project["client_id"]] += 1
    if any(not 1 <= counts[client_id] <= 2 for client_id in clients):
        raise ValueError("Each client must have one or two fictional projects")
    return sorted(projects, key=lambda project: project["project_id"])
