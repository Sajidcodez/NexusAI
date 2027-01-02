"""Evidence requirements for specific questions in the local corpus."""

import re
import unicodedata
from dataclasses import dataclass

_WORDS = re.compile(r"[^\W_]+", re.UNICODE)
_LEAVE = re.compile(r"\b(?:leave|pto|vacation|time off)\b")
_BALANCE = re.compile(r"\b(?:balanc\w*|remaining|left|available|accru\w*|unused)\b")
_PERSONAL = re.compile(r"\b(?:i|my|me|personal|individual|employee s|employee has)\b")
_TIME_OFF_SCHEDULE = re.compile(
    r"\b(?:my (?:scheduled )?(?:off days|days off|leave dates|leave schedule)|"
    r"(?:when|(?:which|what) days) (?:am i off|do i have off|am i on leave))\b"
)
_CLIENT_PORTFOLIO = re.compile(
    r"(?:(?:show(?: me)?|who are|list) (?:the |our )?)?(?:client portfolio|client account owners)"
)
_PROJECT_ROSTER = re.compile(
    r"\b(?:(?:what|which) projects (?:are available|are open|can i join)|"
    r"(?:list|show) (?:me )?(?:all )?(?:the )?(?:available|open) projects|"
    r"project (?:directory|roster))\b"
)
_INSURANCE_PRICE = re.compile(r"\b(?:premiums?|rates?|cost|price|pricing)\b")
_INSURANCE = re.compile(r"\b(?:health insurance|medical insurance|employee health plan)\b")
_RETENTION_LENGTH = re.compile(r"\b(?:how long|number of days|how many (?:days|months|years)|retention (?:period|duration))\b")
_RETENTION = re.compile(r"\b(?:retain\w*|retention|keep\w*)\b")
_DIRECTORY_FIELDS = {"client_portfolio", "available_projects"}
_AI = re.compile(r"\b(?:ai|llm|generative ai)\b")
_VENDOR = re.compile(r"\b(?:vendor|provider|tool|service|platform)s?\b")
_APPROVAL = re.compile(r"\b(?:approv\w*|clear\w*|allow\w*|authoriz\w*|whitelist\w*)\b")
_INVENTORY = re.compile(
    r"\b(?:(?:vendor|provider|tool|service|platform)s?\s+(?:list|inventory|registry|register)"
    r"|(?:list|inventory|registry|register|enumerate)\s+(?:of\s+)?"
    r"(?:(?:the|approved|permitted|external|outside|generative|ai|llm)\s+){0,6}"
    r"(?:vendor|provider|tool|service|platform)s?)\b"
)
_VENDOR_QUESTION = re.compile(
    r"\b(?:which|what|name)\s+(?:(?:the|exact|external|outside|approved|permitted|generative|ai|llm)\s+){0,6}"
    r"(?:vendors|providers|tools|services|platforms)\b"
)
_CASE = re.compile(r"\b(?:ticket|record|decision|request|case|outcome|incident|handover|review|upload|approv\w*)\b")
_GENERAL = re.compile(r"\b(?:policy|rule|requirements?|guidance|must|needed|required)\b")

VERSION = "request-specific-v4"

_MISSING_EVIDENCE = {
    "individual_time_off_schedule": "No individual time-off schedule is available. The handbook covers the general leave policy.",
    "individual_leave_balance": "No individual leave balance is available. The handbook covers the general leave policy.",
    "approved_ai_vendor_inventory": "No approved AI vendor list is available. The AI Usage Policy describes the approval requirements.",
    "available_projects": "Try asking for all projects, projects open to join, or projects for a client by name.",
    "employee_insurance_price": "The available company sources do not include employee health insurance rates.",
    "client_retention_duration": "No exact client retention period is available for that request. The policy calls for a review of the applicable terms.",
}


def _normalize(text: str) -> str:
    return " ".join(_WORDS.findall(unicodedata.normalize("NFKC", text).casefold()))


@dataclass(frozen=True)
class EvidenceRequirement:
    """Structured facts and case scope a related passage must establish."""

    client_id: str | None = None
    evidence_field: str | None = None

    @property
    def is_directory(self) -> bool:
        return self.evidence_field in _DIRECTORY_FIELDS

    @property
    def missing_message(self) -> str | None:
        return _MISSING_EVIDENCE.get(self.evidence_field)

    def allows_record(self, record: dict) -> bool:
        metadata = record["source_metadata"]
        if self.evidence_field == "client_portfolio":
            return record["document_id"] == "doc_005" and record["is_synthetic"]
        if self.evidence_field == "available_projects" and not record["is_synthetic"]:
            return False
        if self.client_id:
            source_refs = metadata.get("provenance", {}).get("source_entities", [])
            if record["knowledge_type"] != "internal_record" or {
                "collection": "clients", "id": self.client_id
            } not in source_refs:
                return False
        return True

    def allows_section(self, section: dict) -> bool:
        # Structured sources must mark the specific section containing the fact.
        # A general reference to balances or vendor approvals cannot satisfy it.
        if self.evidence_field == "client_portfolio":
            return section.get("heading") == "2. Client portfolio and accountable contacts"
        return self.evidence_field is None or self.evidence_field in section.get("evidence_fields", [])


def requirement_for(question: str, company: dict, source_type: str | None) -> EvidenceRequirement:
    text = _normalize(question)
    field = None
    if _PROJECT_ROSTER.search(text):
        field = "available_projects"
    elif _CLIENT_PORTFOLIO.fullmatch(text):
        field = "client_portfolio"
    elif _LEAVE.search(text) and _BALANCE.search(text) and _PERSONAL.search(text):
        field = "individual_leave_balance"
    elif _TIME_OFF_SCHEDULE.search(text):
        field = "individual_time_off_schedule"
    elif (_AI.search(text) and _VENDOR.search(text) and _APPROVAL.search(text)
          and (_INVENTORY.search(text) or _VENDOR_QUESTION.search(text))):
        field = "approved_ai_vendor_inventory"
    elif _INSURANCE.search(text) and _INSURANCE_PRICE.search(text) and source_type in (None, "internal_reference", "internal_policy", "internal_record"):
        field = "employee_insurance_price"

    client_id = None
    if source_type == "internal_record" or (source_type is None and _CASE.search(text) and not _GENERAL.search(text)):
        # Derive short client names from company facts rather than matching case IDs or benchmark questions.
        matches = set()
        for client in company.get("clients", []):
            parts = _normalize(client["name"]).split()
            names = {" ".join(parts), " ".join(parts[:2])} if len(parts) >= 2 else set(parts)
            if any(f" {name} " in f" {text} " for name in names if name):
                matches.add(client["client_id"])
        if len(matches) == 1:
            client_id = matches.pop()
    if client_id and _RETENTION_LENGTH.search(text) and _RETENTION.search(text):
        field = "client_retention_duration"
    return EvidenceRequirement(client_id, field)
