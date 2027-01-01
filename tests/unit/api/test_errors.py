"""Every error is a problem document without the submitted values (S8.1, S8.4)."""

from collections.abc import Iterator
from pathlib import Path
from typing import Annotated, Any

import pytest
from fastapi import FastAPI, HTTPException, Query
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict, Field

from rag_system.api.app import create_app
from rag_system.api.errors import PROBLEMS, ApiError
from rag_system.config import load_settings
from rag_system.domain.errors import (
    ApiKeyStoreError,
    BudgetExceededError,
    CircuitOpenError,
    CostLedgerError,
    EvaluationStoreError,
    GenerationError,
    GuardrailError,
    InvalidQuestionError,
    RateLimitError,
    VectorStoreError,
)
from rag_system.retrieval.model_files import ModelFilesError
from tests.unit.api import captured_logs, events

MARKER = "marker_7c1e"

# The table of S8.1.
CODES = {
    "query_blocked": 400,
    "unauthorized": 401,
    "forbidden": 403,
    "not_found": 404,
    "method_not_allowed": 405,
    "ingestion_running": 409,
    "body_too_large": 413,
    "unsupported_media_type": 415,
    "invalid_request": 422,
    "rate_limited": 429,
    "internal_error": 500,
    "generation_failed": 502,
    "overloaded": 503,
    "auth_unavailable": 503,
    "circuit_open": 503,
    "budget_exhausted": 503,
    "ledger_unavailable": 503,
    "index_unavailable": 503,
    "store_unavailable": 503,
    "model_unavailable": 503,
}


class Nested(BaseModel):
    model_config = ConfigDict(extra="forbid")

    number: int = 0


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(max_length=5)
    nested: Nested = Nested()


class Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    limit: int = 50


@pytest.fixture
def app(workdir: Path) -> FastAPI:
    app = create_app(load_settings())

    @app.post("/test/body")
    def body(body: Body) -> dict[str, str]:
        return {"question": body.question}

    @app.get("/test/query")
    def query(parameters: Annotated[Parameters, Query()]) -> dict[str, int]:
        return {"limit": parameters.limit}

    return app


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    # Exceptions that leave the application fail the test.
    with TestClient(app) as client:
        yield client


def raising(app: FastAPI, error: Exception) -> None:
    @app.get("/test/fail")
    def fail() -> None:
        raise error


def check(response: Any, code: str) -> dict[str, Any]:
    """Check the envelope of a problem and return its body."""
    problem: dict[str, Any] = response.json()
    assert response.status_code == CODES[code] == problem["status"]
    assert response.headers["content-type"] == "application/problem+json"
    assert response.headers["cache-control"] == "no-store"
    assert problem["code"] == code
    assert problem["type"] == "about:blank"
    assert isinstance(problem["title"], str) and problem["title"]
    assert problem["request_id"] == response.headers["x-request-id"]
    expected = {"type", "title", "status", "code", "request_id"}
    assert set(problem) - {"errors"} == expected
    assert ("errors" in problem) == (code == "invalid_request")
    assert MARKER not in response.text and MARKER not in str(response.headers)
    return problem


def test_the_codes_are_the_documented_ones() -> None:
    assert {code: int(status) for code, status in PROBLEMS.items()} == CODES


@pytest.mark.parametrize("code", CODES)
def test_an_api_error_is_a_problem(app: FastAPI, client: TestClient, code: str) -> None:
    raising(app, ApiError(code))  # type: ignore[arg-type]

    response = client.get("/test/fail")

    check(response, code)
    assert response.headers.get("www-authenticate") == (
        "Bearer" if code == "unauthorized" else None
    )
    retried = code in {"rate_limited", "circuit_open", "overloaded"}
    assert response.headers.get("retry-after") == ("1" if retried else None)


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (GuardrailError(MARKER), "query_blocked"),
        (InvalidQuestionError(MARKER), "invalid_request"),
        (RateLimitError(MARKER, retry_after=2.1), "rate_limited"),
        (CircuitOpenError(MARKER), "circuit_open"),
        (GenerationError(MARKER, status_code=400), "generation_failed"),
        (BudgetExceededError(MARKER), "budget_exhausted"),
        (CostLedgerError(MARKER), "ledger_unavailable"),
        (VectorStoreError(MARKER), "index_unavailable"),
        (EvaluationStoreError(MARKER), "store_unavailable"),
        (ApiKeyStoreError(MARKER), "auth_unavailable"),
        (ModelFilesError(MARKER), "model_unavailable"),
        (RuntimeError(MARKER), "internal_error"),
        (HTTPException(418, MARKER, {"X-Detail": MARKER}), "internal_error"),
    ],
    ids=lambda value: type(value).__name__ if isinstance(value, Exception) else value,
)
def test_an_exception_is_a_problem_without_its_message(
    app: FastAPI, client: TestClient, error: Exception, code: str
) -> None:
    raising(app, error)

    with captured_logs() as stream:
        check(client.get("/test/fail"), code)

    assert MARKER not in stream.getvalue()
    failures = events(stream, "api.error")
    assert len(failures) == (CODES[code] >= 500)
    for failure in failures:
        assert failure["fields"]["error_type"] == type(error).__name__
        assert failure["exceptions"][0]["type"] == type(error).__name__


def test_an_invalid_question_has_a_static_reason(app: FastAPI, client: TestClient) -> None:
    raising(app, InvalidQuestionError(MARKER))

    problem = check(client.get("/test/fail"), "invalid_request")

    assert problem["errors"] == [{"location": ["body", "question"], "reason": "invalid_question"}]


@pytest.mark.parametrize("error_class", [RateLimitError, CircuitOpenError])
@pytest.mark.parametrize(("seconds", "header"), [(2.1, "3"), (2.0, "2"), (0.0, "1"), (None, "1")])
def test_retry_after_is_rounded_up(
    app: FastAPI,
    client: TestClient,
    error_class: type[RateLimitError | CircuitOpenError],
    seconds: float | None,
    header: str,
) -> None:
    raising(app, error_class("wait", retry_after=seconds))

    assert client.get("/test/fail").headers["retry-after"] == header


def test_an_unknown_path_is_not_found(client: TestClient) -> None:
    check(client.get(f"/{MARKER}"), "not_found")


@pytest.mark.parametrize("path", ["/test/query/", "/docs", "/redoc"])
def test_there_are_no_redirects_or_documentation_pages(client: TestClient, path: str) -> None:
    check(client.get(path, follow_redirects=False), "not_found")


@pytest.mark.parametrize("method", ["DELETE", MARKER])
def test_a_wrong_method_names_the_allowed_ones(client: TestClient, method: str) -> None:
    response = client.request(method, "/test/body")

    check(response, "method_not_allowed")
    assert response.headers["allow"] == "POST"


@pytest.mark.parametrize(
    ("body", "errors"),
    [
        ({}, [{"location": ["body", "question"], "reason": "missing"}]),
        (
            {"question": MARKER},
            [{"location": ["body", "question"], "reason": "string_too_long"}],
        ),
        (
            {"question": "a", MARKER: MARKER, f"{MARKER}2": 1},
            [{"location": ["body", "<unknown>"], "reason": "extra_forbidden"}],
        ),
        (
            {"question": "a", "nested": {MARKER: 1, "number": MARKER}},
            [
                {"location": ["body", "nested", "number"], "reason": "int_parsing"},
                {"location": ["body", "nested", "<unknown>"], "reason": "extra_forbidden"},
            ],
        ),
    ],
    ids=["missing", "value", "unknown", "nested"],
)
def test_an_invalid_body_reports_only_locations_and_reasons(
    client: TestClient, body: object, errors: object
) -> None:
    assert check(client.post("/test/body", json=body), "invalid_request")["errors"] == errors


@pytest.mark.parametrize(
    "content",
    [b"", b'{"question": marker_7c1e', b'"\xff"', b"[" * 50_000, b"[" + b"9" * 5000 + b"]"],
    ids=["empty", "malformed", "encoding", "depth", "number"],
)
def test_a_body_that_is_not_json_is_invalid(client: TestClient, content: bytes) -> None:
    headers = {"Content-Type": "application/json"}

    check(client.post("/test/body", content=content, headers=headers), "invalid_request")


def test_an_invalid_query_reports_only_locations_and_reasons(client: TestClient) -> None:
    response = client.get("/test/query", params={"limit": MARKER, MARKER: MARKER})

    assert check(response, "invalid_request")["errors"] == [
        {"location": ["query", "limit"], "reason": "int_parsing"},
        {"location": ["query", "<unknown>"], "reason": "extra_forbidden"},
    ]


def test_a_reason_can_be_given(app: FastAPI, client: TestClient) -> None:
    raising(app, ApiError("invalid_request", location=("body", "question"), reason="blank"))

    problem = check(client.get("/test/fail"), "invalid_request")

    assert problem["errors"] == [{"location": ["body", "question"], "reason": "blank"}]
