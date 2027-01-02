"""Read directory answers from citable sections rather than generate a roster with a model."""

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass

from pipelines.synthetic.documents import COMPANY_DIRECTORY_ID, EMPLOYEE_DIRECTORY_ID, PROJECT_DIRECTORY_ID
from pipelines.synthetic.projects import PROJECT_STATUSES, load_projects

_TOPICS = {
    "employees": (EMPLOYEE_DIRECTORY_ID, "Employee roster"),
    "clients": (COMPANY_DIRECTORY_ID, "Client roster"),
    "departments": (COMPANY_DIRECTORY_ID, "Departments and leadership"),
    "roles": (COMPANY_DIRECTORY_ID, "Access roles"),
    "company": (COMPANY_DIRECTORY_ID, "Company profile"),
    "projects": (PROJECT_DIRECTORY_ID, "Project roster"),
}
_PROJECT_SECTIONS = {"Open for staffing": "Projects open to join", "In progress": "Active projects"}
_PROJECT_STATUS = {
    "active": "In progress", "in progress": "In progress", "underway": "In progress",
    "open": "Open for staffing", "available": "Open for staffing", "open for staffing": "Open for staffing",
    "open to join": "Open for staffing", "can i join": "Open for staffing", "taking people": "Open for staffing",
    "not open": "not open for staffing", "not available": "not open for staffing",
    "unavailable": "not open for staffing", "not open to join": "not open for staffing",
    "not open for staffing": "not open for staffing", "closed to new people": "not open for staffing",
    "planned": "Planned", "completed": "Completed", "finished": "Completed",
}
_STATUS_PATTERN = "|".join(sorted(_PROJECT_STATUS, key=len, reverse=True))
_ALIASES = {
    "employees": "employees?|staff(?: members)?|people|personnel|workforce",
    "clients": "clients?|customers?|accounts",
    "departments": "departments?|teams|business units",
}
_REQUEST = (r"(?:can you |could you |please )*(?:give me|list|show(?: me)?|name|who are|"
            r"what are|which are|which|what|who are on|pull up|bring up|find|tell me who|what is) ?")
_SCOPE = r"(?:(?:all(?: of)?|the|our|current|meridian s|company) )*"
_SUFFIX = (r"(?: (?:does meridian have|do we have|(?:work )?at meridian|for meridian|in (?:this|the|our) company|"
           r"(?:that )?(?:this|the|our) company has|(?:that )?we have|are available|are open))?")
_COUNT = re.compile(r"(?:how many|(?:the )?(?:total )?(?:number|count) of|(?:total )?headcount(?: of)?) (.+)")
_LOOKUP = re.compile(r"(?:who is|tell me about|look up|find|show me|what is) (.+)")
_PROJECT_TOPIC = re.compile(r"\bprojects?\b")
_NON_CURRENT_SCOPE = re.compile(
    r"\b(?:last|next|previous) (?:year|month|quarter|week)\b|\b(?:as of|in|during|before|after) (?:19|20)\d{2}\b"
)
_PLAN_SCOPES = {
    "all": None, "open": "Open for staffing", "not_open": "not open for staffing",
    "active": "In progress", "planned": "Planned", "completed": "Completed",
}
_PROJECTS = re.compile(
    rf"(?:a )?(?:(?:directory|list|roster) of )?{_SCOPE}"
    rf"(?:(?P<prefix>{_STATUS_PATTERN}) )?projects?(?: (?:directory|list|roster|count))?"
    rf"(?: (?:are currently |are |that are |have been )?(?P<suffix>{_STATUS_PATTERN}))?"
    r"(?: (?:are there|does (?:meridian|(?:this|the|our) company) have|do we have|at meridian|"
    r"(?:that )?(?:this|the|our) company has|(?:that )?we have|in (?:this|the|our) company))?"
    r"(?: (?:for|with) (?P<client>.+))?"
)


@dataclass(frozen=True)
class DirectoryQuery:
    topic: str
    count: bool = False
    entry_id: str | None = None
    filter_label: str | None = None
    entry_ids: tuple[str, ...] = ()
    project_status: str | None = None

    @property
    def source(self) -> tuple[str, str]:
        document_id, heading = _TOPICS[self.topic]
        return document_id, _PROJECT_SECTIONS.get(self.project_status, heading)

    def render(self, section: str) -> str | None:
        heading, separator, body = section.partition("\n")
        if not separator or not heading.startswith("#"):
            body = section
        body = re.sub(r"\b(?:fictional|synthetic)[ \t]+", "", body, flags=re.IGNORECASE).strip()
        if self.entry_id:
            marker = f"({self.entry_id})"
            return next((line.removeprefix("- ") for line in body.splitlines()
                         if line.startswith("- ") and marker in line), None)
        if self.filter_label or (self.project_status and self.project_status not in _PROJECT_SECTIONS):
            rows = [line for line in body.splitlines() if line.startswith("- ")]
            if self.project_status and self.project_status not in _PROJECT_SECTIONS:
                statuses = [line.partition(" · ")[2].partition(".")[0] for line in rows]
                total = re.match(r"^(\d+) ", body)
                if not total or int(total[1]) != len(rows) or any(status not in PROJECT_STATUSES for status in statuses):
                    return None
                rows = [line for line, status in zip(rows, statuses) if _matches_status(status, self.project_status)]
            if self.filter_label:
                markers = tuple(f"({entry_id})" for entry_id in self.entry_ids)
                rows = [line for line in rows if any(marker in line for marker in markers)]
                if len(rows) != len(markers):
                    return None
            if self.topic == "projects":
                status = f" {self.project_status.lower()}" if self.project_status else ""
                client = f" for {self.filter_label}" if self.filter_label else ""
                summary = f"{len(rows)} projects{status}{client}."
            else:
                summary = f"{len(rows)} {self.topic} matching {self.filter_label}."
            return summary if self.count else "\n\n".join((summary, "\n".join(rows)))
        if self.count:
            first, _, _ = body.partition("\n")
            return first if re.match(r"^\d+ ", first) else None
        return body or None


def _matches_status(actual: str, requested: str | None) -> bool:
    if requested == "not open for staffing":
        return actual != "Open for staffing"
    return requested is None or actual == requested


def project_query(company: dict, *, count: bool, status: str | None = None,
                  client_name: str | None = None) -> DirectoryQuery | None:
    if not client_name:
        return DirectoryQuery("projects", count=count, project_status=status)
    matches = [client for client in company["clients"] if client_name in {
        normalize(client["name"]), normalize(client["client_id"]), " ".join(normalize(client["name"]).split()[:2]),
    }]
    if len(matches) != 1:
        return None
    client = matches[0]
    ids = tuple(project["project_id"] for project in load_projects(company)
                if project["client_id"] == client["client_id"] and _matches_status(project["status"], status))
    return DirectoryQuery("projects", count=count, filter_label=client["name"], entry_ids=ids, project_status=status)


def _parse_one(text: str, company: dict) -> DirectoryQuery | None:
    text = text.strip().removesuffix(" please")
    if re.fullmatch(r"(?:what (?:permissions|roles) (?:do we have|are there)|(?:access |login |user )?roles|"
                    r"(?:who|which roles) can (?:see|access) (?:restricted|confidential) (?:documents|records)|"
                    r"(?:what can|does) (?:an? )?(?:admin|manager|employee|compliance reviewer) (?:see|access)(?: everything)?|"
                    r"(?:access roles|roles and permissions)|is there (?:an? )?(?:admin|manager) log ?in)", text):
        return DirectoryQuery("roles")
    if re.fullmatch(r"(?:tell me about meridian(?: technologies)?|what does meridian do|who are we|"
                    r"where is meridian (?:based|headquartered)|company (?:profile|overview))", text):
        return DirectoryQuery("company")
    if text in ("headcount", "total headcount", "company headcount"):
        return DirectoryQuery("employees", count=True)
    if re.fullmatch(r"who works (?:at|for) (?:meridian(?: technologies)?|the company)", text):
        return DirectoryQuery("employees")
    count = _COUNT.fullmatch(text)
    target = count[1] if count else re.sub(f"^{_REQUEST}", "", text)
    if client_projects := re.fullmatch(r"projects does (.+) have", target):
        if client_projects[1] not in ("meridian", "this company", "the company", "our company"):
            target = f"projects for {client_projects[1]}"
    target = re.sub(r"\baren t\b", "are not", target)
    target = target.replace("not currently available", "not available")
    if projects := _PROJECTS.fullmatch(target):
        prefix = _PROJECT_STATUS.get(projects["prefix"])
        suffix = _PROJECT_STATUS.get(projects["suffix"])
        if prefix and suffix and prefix != suffix:
            return None
        return project_query(company, count=bool(count or target.endswith(" count")), status=prefix or suffix,
                             client_name=projects["client"])
    if match := re.fullmatch(rf"{_SCOPE}(?:{_ALIASES['employees']}) (?:are )?(?:in|on|from) (?:the )?(.+?)(?: department| team)?", target):
        for department in company["departments"]:
            if normalize(department["name"]) == match[1]:
                ids = tuple(e["employee_id"] for e in company["employees"] if e["department_id"] == department["department_id"])
                return DirectoryQuery("employees", count=bool(count), filter_label=department["name"], entry_ids=ids)
    if match := re.fullmatch(rf"{_SCOPE}(?:{_ALIASES['clients']}) (?:are )?(?:in|from) (?:the )?(.+)", target):
        for field in ("industry", "country"):
            matches = [client for client in company["clients"] if normalize(client[field]) == match[1]]
            if matches:
                return DirectoryQuery("clients", count=bool(count), filter_label=matches[0][field],
                                      entry_ids=tuple(client["client_id"] for client in matches))
    if leadership := re.fullmatch(r"who (?:leads|heads|runs) (?:the )?(.+?)(?: department| team)?", text):
        for department in company["departments"]:
            if normalize(department["name"]) == leadership[1]:
                return DirectoryQuery("departments", entry_id=department["department_id"])
    for topic, aliases in _ALIASES.items():
        if re.fullmatch(rf"{_SCOPE}(?:{aliases})(?: (?:directory|list|roster|count|headcount))?{_SUFFIX}", target):
            return DirectoryQuery(topic, count=bool(count or target.endswith((" count", " headcount"))))
        if re.fullmatch(rf"(?:a )?{_SCOPE}(?:directory|list|roster) of {_SCOPE}(?:{aliases}){_SUFFIX}", target):
            return DirectoryQuery(topic)

    lookup = _LOOKUP.fullmatch(text)
    target = lookup[1] if lookup else text
    for topic, field in (("employees", "employee_id"), ("clients", "client_id"), ("departments", "department_id")):
        matches = [row[field] for row in company[topic]
                   if target == row[field].replace("_", " ")
                   or (lookup and target == normalize(row["name"]))]
        if len(matches) == 1:
            return DirectoryQuery(topic, entry_id=matches[0])
    if lookup or re.fullmatch(r"prj [0-9]{3}", target):
        for project in load_projects(company):
            if target in (normalize(project["project_id"]), normalize(project["name"])):
                return DirectoryQuery("projects", entry_id=project["project_id"])
    return None


def normalize(text: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", text).casefold()))


def directory_queries(question: str, company: dict,
                      planner: Callable[[str], dict | None] | None = None) -> list[DirectoryQuery]:
    text = normalize(question)
    if query := _parse_one(text, company):
        return [query]

    # Split only when every clause is recognized. This avoids silently dropping an unsupported modifier.
    parts = re.split(r"\b(?:and also|as well as|and)\b", text, maxsplit=3)
    queries = [_parse_one(part, company) for part in parts] if len(parts) > 1 else []
    if queries and all(queries):
        return list(dict.fromkeys(query for query in queries if query))
    if planner and _PROJECT_TOPIC.search(text) and not _NON_CURRENT_SCOPE.search(text):
        plan = planner(question)
        if plan and plan["scope"] in _PLAN_SCOPES:
            client = normalize(plan["client"]) if plan["client"] else None
            if client and f" {client} " not in f" {text} ":
                return []
            if not client and any(f" {normalize(row['name'])} " in f" {text} " for row in company["clients"]):
                return []
            planned = project_query(company, count=plan["count"], status=_PLAN_SCOPES[plan["scope"]], client_name=client)
            return [planned] if planned else []
    return []
