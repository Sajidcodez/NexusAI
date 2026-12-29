"""Resolve structured regulation section numbers and headings in Silver."""

import re
import unicodedata
from dataclasses import dataclass

_NUMBER = r"\d+\.\d+"
_SECTION_MARKER = r"(?:§{1,2}|\b(?:sections?|secs?)\b\.?|\b\d+\s+C\.?F\.?R\.?)"
_NUMBER_GROUP = re.compile(
    rf"{_SECTION_MARKER}\s*(?P<values>{_NUMBER}(?:\s*\([^()]*\))*"
    rf"(?:\s*(?:,\s*(?:and\s+)?|\band\s+)\s*{_NUMBER}(?:\s*\([^()]*\))*)*)",
    re.IGNORECASE,
)
_CFR_TITLE = re.compile(r"\b(\d+)\s+C\.?F\.?R\b", re.IGNORECASE)
_REGULATION_WORDS = re.compile(r"\b(?:hipaa|gdpr|cfr|regulation|regulations|statute|statutory)\b")
_HEADING_PREFIX = re.compile(rf"^\s*(?:§+\s*)?{_NUMBER}\s*[.\-:]?\s*")
_TOKEN = re.compile(r"[^\W_]+", re.UNICODE)


def _tokens(text: str) -> tuple[str, ...]:
    return tuple(_TOKEN.findall(unicodedata.normalize("NFKC", text).casefold()))


@dataclass(frozen=True)
class SectionQuery:
    references: tuple[str, ...]
    words: tuple[str, ...]
    title: str | None
    family: str | None
    ambiguous_title: bool


def section_query(question: str, source_type: str | None) -> SectionQuery | None:
    if source_type not in (None, "regulation"):
        return None
    text = unicodedata.normalize("NFKC", question)
    words = _tokens(text)
    references = tuple(dict.fromkeys(
        number for match in _NUMBER_GROUP.finditer(text)
        for number in re.findall(_NUMBER, match.group("values"))
    ))
    regulatory_context = (
        source_type == "regulation" or "§" in text or _REGULATION_WORDS.search(" ".join(words))
    )
    if not regulatory_context and not any(len(number.split(".")[0]) >= 3 for number in references):
        return None
    titles = set(_CFR_TITLE.findall(text))
    families = set(words) & {"hipaa", "gdpr"}
    family = next(iter(families)) if len(families) == 1 else None
    title = next(iter(titles)) if len(titles) == 1 else None
    return SectionQuery(references, words, title, family, len(titles) > 1)


def matching_sections(query: SectionQuery, documents: list[dict]) -> dict[tuple[int, int], str]:
    # A query spanning several CFR titles needs an explicit title-to-section mapping.
    if query.ambiguous_title:
        return {}
    matches = {}
    for document_index, document in enumerate(documents):
        if document["knowledge_type"] != "regulation":
            continue
        if query.title and query.title not in _CFR_TITLE.findall(document["title"]):
            continue
        if query.family and query.family not in _tokens(f"{document['document_id']} {document['title']}"):
            continue
        for index, section in enumerate(document["sections"]):
            reference = re.search(_NUMBER, section.get("section_reference", ""))
            if not reference:
                continue
            number = reference.group()
            if query.references:
                selected = number in query.references
            else:
                heading = _tokens(_HEADING_PREFIX.sub("", section.get("heading", "")))
                width = len(heading)
                selected = width >= 2 and any(
                    query.words[start:start + width] == heading for start in range(len(query.words) - width + 1)
                )
            if selected:
                matches[(document_index, index)] = number
    return matches
