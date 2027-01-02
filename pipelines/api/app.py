"""FastAPI application for local testing of the NexusAI HTTP contract."""

import re
import sqlite3
from pathlib import Path as FilePath
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Path, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from pipelines.answers.grounded import AnswerModel, AnswerProviderFailed, AnswerProviderUnavailable, synthesize
from pipelines.api.boundary import RequestBoundary
from pipelines.api.identity import IdentityStore
from pipelines.api.models import (
    AnswerResponse, EmployeeResponse, ErrorResponse, HealthResponse, LoginRequest, LoginResponse,
    SearchRequest, SearchResponse, SourceQuery, SourceResponse,
)
from pipelines.retrieval.search import SilverSearch

EMPLOYEE_HEADER = "X-NexusAI-Employee"
SESSION_COOKIE = "nexusai_session"
IDENTIFIER = r"^[a-z0-9_-]{1,128}$"
_API_FIELDS = {"body", "path", "query", "header", "question", "limit", "source_type", "as_of",
               "document_id", "version_id", "username", "password", EMPLOYEE_HEADER}


def _problem(status: int, code: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code})


async def _invalid_request(_request: Request, error: RequestValidationError) -> JSONResponse:
    issues = [{"location": [item for item in issue["loc"] if isinstance(item, str) and item in _API_FIELDS],
               "type": issue["type"]} for issue in error.errors()]
    return JSONResponse({"detail": {"code": "invalid_request", "issues": issues}}, status_code=422)


def _session_token(request: Request) -> str | None:
    values = []
    for header in request.headers.getlist("cookie"):
        for part in header.split(";"):
            name, separator, value = part.strip().partition("=")
            if separator and name == SESSION_COOKIE:
                values.append(value)
    return values[0] if len(values) == 1 else None


def _check_origin(request: Request) -> None:
    origins = request.headers.getlist("origin")
    expected = f"{request.url.scheme}://{request.url.netloc}"
    if origins and origins != [expected]:
        raise _problem(403, "origin_not_allowed")


def create_app(search: SilverSearch, answer_model: AnswerModel | None = None, *,
               identity_store: IdentityStore | None = None, fixture_identity: bool = False,
               secure_cookies: bool = False, web_dir: FilePath | None = None) -> FastAPI:
    """Bind the API to either a local session store or an explicit fixture mode."""
    if fixture_identity == (identity_store is not None):
        raise ValueError("Configure exactly one identity mode")
    app = FastAPI(title="NexusAI Local API", version="1.0.0",
                  description="Local development API for Meridian documents.")
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"], www_redirect=False)
    app.add_middleware(RequestBoundary)
    app.add_exception_handler(RequestValidationError, _invalid_request)
    identities = frozenset(employee["employee_id"] for employee in search.company["employees"])

    def audit(action, outcome, employee=None, document_id=None, version_id=None) -> None:
        if identity_store is None:
            return
        try:
            identity_store.audit(action, outcome, employee, document_id, version_id)
        except (OSError, sqlite3.Error):
            raise _problem(503, "identity_service_unavailable") from None

    def fixture_employee(employees: Annotated[list[str] | None, Header(
        alias=EMPLOYEE_HEADER, description="Fictional employee identity for this local development server."
    )] = None) -> str:
        if not employees or len(employees) != 1:
            raise _problem(401, "employee_identity_required")
        employee = employees[0]
        if not re.fullmatch(r"emp_[a-z0-9_]+", employee) or employee not in identities:
            raise _problem(401, "employee_identity_required")
        return employee

    def session_employee(request: Request) -> str:
        if request.method == "POST":
            _check_origin(request)
        try:
            employee = identity_store.authenticate(_session_token(request))
        except (OSError, sqlite3.Error):
            raise _problem(503, "identity_service_unavailable") from None
        if employee not in identities:
            audit("authenticate", "denied")
            raise _problem(401, "session_required")
        return employee

    employee_identity = fixture_employee if fixture_identity else session_employee

    def confirm_employee(request: Request, employee: str) -> None:
        if identity_store is not None and session_employee(request) != employee:
            raise _problem(401, "session_required")

    if identity_store is not None:
        @app.post("/v1/session/login", response_model=LoginResponse)
        def login(body: LoginRequest, request: Request, response: Response):
            _check_origin(request)
            if request.query_params:
                raise _problem(400, "unexpected_query_parameters")
            try:
                session = identity_store.sign_in(body.username, body.password, _session_token(request))
                if session is not None and session.employee_id not in identities:
                    identity_store.sign_out(session.token, session.employee_id)
                    session = None
            except (OSError, sqlite3.Error):
                raise _problem(503, "identity_service_unavailable") from None
            if session is None:
                raise _problem(401, "invalid_credentials")
            response.set_cookie(SESSION_COOKIE, session.token, max_age=identity_store.ttl,
                                httponly=True, secure=secure_cookies, samesite="strict", path="/")
            return {"employee_id": session.employee_id, "expires_at": session.expires_at}

        @app.get("/v1/session", response_model=EmployeeResponse)
        def session_status(employee: Annotated[str, Depends(session_employee)]):
            return {"employee_id": employee}

        @app.post("/v1/session/logout", status_code=204, response_class=Response)
        def logout(request: Request, employee: Annotated[str, Depends(session_employee)]):
            try:
                identity_store.sign_out(_session_token(request), employee)
            except (OSError, sqlite3.Error):
                raise _problem(503, "identity_service_unavailable") from None
            response = Response(status_code=204)
            response.delete_cookie(SESSION_COOKIE, path="/", secure=secure_cookies, httponly=True, samesite="strict")
            return response

    def retrieve(body: SearchRequest, employee: str, *, for_answer: bool = False) -> dict:
        try:
            return search.search(employee, body.question, as_of=body.as_of, source_type=body.source_type,
                                 limit=body.limit, evidence_checks=for_answer)
        except (OSError, ValueError, KeyError, sqlite3.Error):
            raise _problem(503, "retrieval_unavailable") from None

    common_errors = {
        401: {"model": ErrorResponse, "description": "Sign-in or fixture identity required"},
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
        result = retrieve(body, employee)
        confirm_employee(request, employee)
        audit("search", result["status"], employee)
        return result

    @app.post(
        "/v1/answers", response_model=AnswerResponse, response_model_exclude_unset=True,
        responses={**post_errors, 502: {"model": ErrorResponse, "description": "Answer provider request failed"}},
    )
    def answer_route(body: SearchRequest, request: Request, employee: Annotated[str, Depends(employee_identity)]):
        if request.query_params:
            raise _problem(400, "unexpected_query_parameters")
        if answer_model is None:
            audit("answer", "generation_disabled", employee)
            raise _problem(503, "generation_disabled")
        audit("answer", "requested", employee)
        retrieval = retrieve(body, employee, for_answer=True)
        confirm_employee(request, employee)
        try:
            result = synthesize(body.question, retrieval, answer_model)
        except AnswerProviderUnavailable:
            audit("answer", "provider_unavailable", employee)
            raise _problem(503, "answer_provider_unavailable") from None
        except AnswerProviderFailed:
            audit("answer", "provider_failed", employee)
            raise _problem(502, "answer_provider_failed") from None
        confirm_employee(request, employee)
        audit("answer", result["status"], employee)
        return result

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
            audit("source_open", "denied", employee, document_id, version_id)
            raise _problem(404, "source_unavailable")
        confirm_employee(request, employee)
        audit("source_open", "allowed", employee, document_id, version_id)
        return source

    if web_dir is not None:
        if not (web_dir / "index.html").is_file():
            raise ValueError("Build the frontend before serving its output")
        app.mount("/", StaticFiles(directory=web_dir, html=True), name="web")
    return app
