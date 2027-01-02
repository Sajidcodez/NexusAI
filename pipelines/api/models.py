"""Public HTTP request and response contracts."""

import re
from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints

from pipelines.api.identity import MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH, USERNAME_PATTERN
from pipelines.retrieval.search import SourceType


def _calendar_date(value):
    if value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("Use YYYY-MM-DD")
    return date.fromisoformat(value)


CalendarDate = Annotated[date | None, BeforeValidator(_calendar_date)]
Question = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=1500)]


class InputModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SearchRequest(InputModel):
    question: Question
    as_of: CalendarDate = None
    source_type: SourceType | None = None
    limit: Annotated[int, Field(strict=True, ge=1, le=10)] = 3


class SourceQuery(InputModel):
    as_of: CalendarDate = None


class LoginRequest(InputModel):
    username: Annotated[str, StringConstraints(strict=True, pattern=USERNAME_PATTERN)]
    password: Annotated[str, StringConstraints(strict=True, min_length=MIN_PASSWORD_LENGTH,
                                               max_length=MAX_PASSWORD_LENGTH),
                        Field(json_schema_extra={"format": "password", "writeOnly": True})]


class EmployeeResponse(BaseModel):
    employee_id: str


class LoginResponse(EmployeeResponse):
    expires_at: int


class Locator(BaseModel):
    page: int | None = None
    section_reference: str | None = None
    anchor: str | None = None
    start_line: int | None = None
    heading: str | None = None


class Citation(BaseModel):
    document_id: str
    version_id: str
    title: str
    knowledge_type: SourceType
    is_synthetic: bool
    edition_status: Literal["current", "historical"]
    effective_date: date | None
    publication_date: date | None
    edition: str | None
    source_url: str | None
    locator: Locator


class Evidence(BaseModel):
    excerpt: str
    citation: Citation


class ResultContext(BaseModel):
    as_of_date: date
    retrieval_strategy: Literal["exact_section", "ranked"] | None = None
    query_rewrite_applied: bool | None = None
    unmatched_section_references: list[str] | None = None
    direct_answer: bool | None = None
    answer: str


class SearchResponse(ResultContext):
    status: Literal["evidence_found", "insufficient_evidence"]
    sources: list[Evidence]


class Support(BaseModel):
    evidence_id: int
    quote: str


class Claim(BaseModel):
    text: str
    support: list[Support]


class AnswerSource(BaseModel):
    id: int
    citation: Citation


class AnswerResponse(ResultContext):
    status: Literal["answered", "insufficient_evidence"]
    claims: list[Claim]
    sources: list[AnswerSource]
    reason: str | None = None
    model: str | None = None
    prompt_version: str | None = None


class SourceSection(Locator):
    text: str


class SourceResponse(BaseModel):
    citation: Citation
    sections: list[SourceSection]


class HealthResponse(BaseModel):
    status: Literal["ready"]


class ErrorResponse(BaseModel):
    detail: dict
