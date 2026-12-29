"""FastAPI application for local testing of the NexusAI HTTP contract."""

import re
import sqlite3
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from pipelines.answers.grounded import AnswerModel, synthesize
from pipelines.answers.openai_provider import AnswerProviderFailed, AnswerProviderUnavailable
from pipelines.api.boundary import RequestBoundary
from pipelines.api.models import (
    AnswerResponse, ErrorResponse, HealthResponse, SearchRequest, SearchResponse, SourceQuery, SourceResponse,
)
from pipelines.retrieval.search import SilverSearch

EMPLOYEE_HEADER = "X-NexusAI-Employee"
IDENTIFIER = r"^[a-z0-9_-]{1,128}$"
_API_FIELDS = {"body", "path", "query", "header", "question", "limit", "source_type", "as_of",
               "document_id", "version_id", EMPLOYEE_HEADER}


def _problem(status: int, code: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code})


async def _invalid_request(_request: Request, error: RequestValidationError) -> JSONResponse:
    issues = [{"location": [item for item in issue["loc"] if isinstance(item, str) and item in _API_FIELDS],
               "type": issue["type"]} for issue in error.errors()]
    return JSONResponse({"detail": {"code": "invalid_request", "issues": issues}}, status_code=422)


def create_app(search: SilverSearch, answer_model: AnswerModel | None = None) -> FastAPI:
    """Bind a corpus and optional answer provider. Employee headers are development fixtures."""
    app = FastAPI(title="NexusAI Local API", version="1.0.0",
                  description="Local development API using fictional Meridian employee identities.")
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"], www_redirect=False)
    app.add_middleware(RequestBoundary)
    app.add_exception_handler(RequestValidationError, _invalid_request)
    identities = frozenset(employee["employee_id"] for employee in search.company["employees"])

    def employee_identity(employees: Annotated[list[str] | None, Header(
        alias=EMPLOYEE_HEADER, description="Fictional employee identity for this local development server."
    )] = None) -> str:
        if not employees or len(employees) != 1:
            raise _problem(401, "employee_identity_required")
        employee = employees[0]
        if not re.fullmatch(r"emp_[a-z0-9_]+", employee) or employee not in identities:
            raise _problem(401, "employee_identity_required")
        return employee

    def retrieve(body: SearchRequest, employee: str, *, for_answer: bool = False) -> dict:
        try:
            return search.search(employee, body.question, as_of=body.as_of, source_type=body.source_type,
                                 limit=body.limit, evidence_checks=for_answer)
        except (OSError, ValueError, KeyError, sqlite3.Error):
            raise _problem(503, "retrieval_unavailable") from None

    common_errors = {
        401: {"model": ErrorResponse, "description": "Missing or invalid local employee identity"},
        422: {"model": ErrorResponse, "description": "Invalid request"},
        503: {"model": ErrorResponse, "description": "Service or corpus unavailable"},
    }
    post_errors = {
        **common_errors,
        400: {"model": ErrorResponse, "description": "Invalid request framing or query string"},
        413: {"model": ErrorResponse, "description": "Request exceeds the JSON size limit"},
        415: {"model": ErrorResponse, "description": "Expected application/json"},
    }

    @app.get("/health", response_model=HealthResponse)
    def health() -> dict:
        return {"status": "ready"}

    @app.post("/v1/search", response_model=SearchResponse, response_model_exclude_unset=True, responses=post_errors)
    def search_route(body: SearchRequest, request: Request, employee: Annotated[str, Depends(employee_identity)]):
        if request.query_params:
            raise _problem(400, "unexpected_query_parameters")
        return retrieve(body, employee)

    @app.post(
        "/v1/answers", response_model=AnswerResponse, response_model_exclude_unset=True,
        responses={**post_errors, 502: {"model": ErrorResponse, "description": "Answer provider request failed"}},
    )
    def answer_route(body: SearchRequest, request: Request, employee: Annotated[str, Depends(employee_identity)]):
        if request.query_params:
            raise _problem(400, "unexpected_query_parameters")
        if answer_model is None:
            raise _problem(503, "generation_disabled")
        retrieval = retrieve(body, employee, for_answer=True)
        try:
            return synthesize(body.question, retrieval, answer_model)
        except AnswerProviderUnavailable:
            raise _problem(503, "answer_provider_unavailable") from None
        except AnswerProviderFailed:
            raise _problem(502, "answer_provider_failed") from None

    @app.get(
        "/v1/sources/{document_id}/{version_id}", response_model=SourceResponse, response_model_exclude_unset=True,
        responses={**common_errors, 404: {"model": ErrorResponse, "description": "Source unavailable"}},
    )
    def source_route(
        document_id: Annotated[str, Path(pattern=IDENTIFIER)],
        version_id: Annotated[str, Path(pattern=IDENTIFIER)],
        query: Annotated[SourceQuery, Query()],
        request: Request,
        employee: Annotated[str, Depends(employee_identity)],
    ):
        if len(request.query_params.getlist("as_of")) > 1:
            raise _problem(422, "invalid_request")
        try:
            source = search.lookup_source(employee, document_id, version_id, as_of=query.as_of)
        except (OSError, ValueError, KeyError, sqlite3.Error):
            raise _problem(503, "retrieval_unavailable") from None
        if source is None:
            raise _problem(404, "source_unavailable")
        return source

    return app
