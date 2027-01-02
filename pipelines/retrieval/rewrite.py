"""Conservative English vocabulary rewrites for Meridian retrieval."""

import re

VERSION = "meridian-vocabulary-v1"

_RULES = [
    (r"\b(?:my |your |their )?boss(?:es)?\b", "manager"),
    (r"\bsign(?:s|ed|ing)?[ -]+off\s+on\b", "approve"),
    (r"\bsign(?:s|ed|ing)?[ -]+off\b", "approve"),
    (r"\b(?:buy|buying)\b", "purchase"),
    (r"\b(?:once|when|after)\s+(?:someone|a(?:n)? (?:worker|employee))\s+(?:quits|resigns)\b",
     "when an employee leaves"),
    (r"\b(?:take(?:s|n)?\s+away|pull(?:s|ed)?)\s+(?:(?:their|the)\s+)?(?:system\s+)?(?:permissions|access)\b",
     "remove access"),
    (r"\bPTO\b", "paid leave"),
    (r"\b(?:hand[ -]+over|handing[ -]+over)\b", "handover"),
]
_SUBSTITUTIONS = [(re.compile(pattern, re.IGNORECASE), replacement) for pattern, replacement in _RULES]
_PROSPECTIVE = re.compile(r"\b(?:before|need|require\w*)\b", re.IGNORECASE)
_EVENT = re.compile(r"\b(?:already|was|were|did|request|ticket|decision)\b", re.IGNORECASE)
_AMOUNT = re.compile(r"\b(?:costs?|priced|price|dollars?|USD|budget)\b|\$", re.IGNORECASE)


def rewrite_query(question: str, source_type: str | None) -> str | None:
    """Return one supplemental query. Callers keep the original question and scope."""
    if source_type in ("regulation", "guidance", "vendor_documentation"):
        return None
    rewritten = question
    for pattern, replacement in _SUBSTITUTIONS:
        rewritten = pattern.sub(replacement, rewritten)
    if rewritten == question:
        return None
    # For a prospective expense question, its quoted amount is often different
    # from the policy threshold. Look up the general rule without inventing a value.
    # Operational records and past approvals retain their question details.
    if (
        source_type in (None, "internal_policy")
        and "purchase" in rewritten.casefold()
        and "manager" in rewritten.casefold()
        and "approv" in rewritten.casefold()
        and _PROSPECTIVE.search(question)
        and not _EVENT.search(question)
        and _AMOUNT.search(question)
    ):
        return "expense purchase written manager approval before purchase"
    return rewritten
