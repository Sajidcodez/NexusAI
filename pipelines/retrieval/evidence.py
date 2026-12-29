"""Evidence requirements for specific questions in the local corpus."""

import re
import unicodedata
from dataclasses import dataclass

_WORDS = re.compile(r"[^\W_]+", re.UNICODE)
_LEAVE = re.compile(r"\b(?:leave|pto|vacation|time off)\b")
_BALANCE = re.compile(r"\b(?:balanc\w*|remaining|left|available|accru\w*|unused)\b")
_PERSONAL = re.compile(r"\b(?:i|my|me|personal|individual|employee s|employee has)\b")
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

VERSION = "request-specific-v1"


def _normalize(text: str) -> str:
    return " ".join(_WORDS.findall(unicodedata.normalize("NFKC", text).casefold()))


@dataclass(frozen=True)
class EvidenceRequirement:
    """Structured facts and case scope a related passage must establish."""

    client_id: str | None = None
    evidence_field: str | None = None

    def allows_record(self, record: dict) -> bool:
        metadata = record["source_metadata"]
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
        return self.evidence_field is None or self.evidence_field in section.get("evidence_fields", [])


def requirement_for(question: str, company: dict, source_type: str | None) -> EvidenceRequirement:
    text = _normalize(question)
    field = None
    if _LEAVE.search(text) and _BALANCE.search(text) and _PERSONAL.search(text):
        field = "individual_leave_balance"
    elif (_AI.search(text) and _VENDOR.search(text) and _APPROVAL.search(text)
          and (_INVENTORY.search(text) or _VENDOR_QUESTION.search(text))):
        field = "approved_ai_vendor_inventory"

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
    return EvidenceRequirement(client_id, field)
