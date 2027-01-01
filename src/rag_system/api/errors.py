"""Error answers of the service: problem details (RFC 9457) with static content.

No answer holds a submitted value, the message of an exception, or a path.
"""

import math
from collections.abc import Mapping, Sequence
from http import HTTPStatus
from typing import Any, Literal

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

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
from rag_system.observability.telemetry import get_logger
from rag_system.retrieval.model_files import ModelFilesError

type ProblemCode = Literal[
    "query_blocked",
    "unauthorized",
    "forbidden",
    "not_found",
    "method_not_allowed",
    "ingestion_running",
    "body_too_large",
    "unsupported_media_type",
    "invalid_request",
    "rate_limited",
    "internal_error",
    "generation_failed",
    "overloaded",
    "auth_unavailable",
    "circuit_open",
    "budget_exhausted",
    "ledger_unavailable",
    "index_unavailable",
    "store_unavailable",
    "model_unavailable",
]
type Location = Sequence[str | int]

PROBLEMS: Mapping[ProblemCode, HTTPStatus] = {
    "query_blocked": HTTPStatus.BAD_REQUEST,
    "unauthorized": HTTPStatus.UNAUTHORIZED,
    "forbidden": HTTPStatus.FORBIDDEN,
    "not_found": HTTPStatus.NOT_FOUND,
    "method_not_allowed": HTTPStatus.METHOD_NOT_ALLOWED,
    "ingestion_running": HTTPStatus.CONFLICT,
    "body_too_large": HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
    "unsupported_media_type": HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
    "invalid_request": HTTPStatus.UNPROCESSABLE_ENTITY,
    "rate_limited": HTTPStatus.TOO_MANY_REQUESTS,
    "internal_error": HTTPStatus.INTERNAL_SERVER_ERROR,
    "generation_failed": HTTPStatus.BAD_GATEWAY,
    "overloaded": HTTPStatus.SERVICE_UNAVAILABLE,
    "auth_unavailable": HTTPStatus.SERVICE_UNAVAILABLE,
    "circuit_open": HTTPStatus.SERVICE_UNAVAILABLE,
    "budget_exhausted": HTTPStatus.SERVICE_UNAVAILABLE,
    "ledger_unavailable": HTTPStatus.SERVICE_UNAVAILABLE,
    "index_unavailable": HTTPStatus.SERVICE_UNAVAILABLE,
    "store_unavailable": HTTPStatus.SERVICE_UNAVAILABLE,
    "model_unavailable": HTTPStatus.SERVICE_UNAVAILABLE,
}

UNKNOWN_NAME = "<unknown>"

_RETRYABLE: frozenset[ProblemCode] = frozenset({"rate_limited", "circuit_open", "overloaded"})
# The handler of the closest class wins, so `CircuitOpenError` is not a `GenerationError` here.
_DOMAIN_ERRORS: Mapping[type[Exception], ProblemCode] = {
    GuardrailError: "query_blocked",
    InvalidQuestionError: "invalid_request",
    RateLimitError: "rate_limited",
    CircuitOpenError: "circuit_open",
    GenerationError: "generation_failed",
    BudgetExceededError: "budget_exhausted",
    CostLedgerError: "ledger_unavailable",
    VectorStoreError: "index_unavailable",
    EvaluationStoreError: "store_unavailable",
    ApiKeyStoreError: "auth_unavailable",
    ModelFilesError: "model_unavailable",
}
# The framework answers 400 to a body that it cannot decode.
_FRAMEWORK_STATUSES: Mapping[int, ProblemCode] = {
    400: "invalid_request",
    404: "not_found",
    405: "method_not_allowed",
}

_logger = get_logger(__name__)


class ApiError(HTTPException):
    """A problem that a route or a check raises. `location` and `reason` must be static.

    It is an `HTTPException` because the framework replaces any other one that is raised while
    it reads the body.
    """

    def __init__(
        self,
        code: ProblemCode,
        *,
        retry_after: float | None = None,
        location: Location = ("body",),
        reason: str = "invalid",
    ) -> None:
        super().__init__(PROBLEMS[code])
        self.code: ProblemCode = code
        self.retry_after = retry_after
        self.location = location
        self.reason = reason


def problem_response(
    code: ProblemCode,
    request_id: str,
    *,
    errors: Sequence[Mapping[str, object]] = (),
    retry_after: float | None = None,
    allow: str | None = None,
) -> JSONResponse:
    status = PROBLEMS[code]
    # With `about:blank`, the title is the phrase of the status, and `code` tells them apart.
    content: dict[str, object] = {
        "type": "about:blank",
        "title": status.phrase,
        "status": int(status),
        "code": code,
        "request_id": request_id,
    }
    headers = {}
    if code == "invalid_request":
        content["errors"] = list(errors)
    if code == "unauthorized":
        headers["WWW-Authenticate"] = "Bearer"
    if code in _RETRYABLE:
        headers["Retry-After"] = str(max(1, math.ceil(retry_after or 0)))
    if allow is not None:
        headers["Allow"] = allow
    return JSONResponse(content, int(status), headers, media_type="application/problem+json")


def log_failure(error: Exception) -> None:
    """Log a failure of the service. It must be called while the exception is handled."""
    _logger.exception("api.error", error_type=type(error).__name__)


def install_error_handlers(app: FastAPI) -> None:
    """Handle every expected exception; `RequestMiddleware` handles the others."""
    app.add_exception_handler(HTTPException, _handle_http_error)
    app.add_exception_handler(RequestValidationError, _handle_validation_error)
    for error_class in _DOMAIN_ERRORS:
        app.add_exception_handler(error_class, _handle_domain_error)


async def _handle_http_error(request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, HTTPException)
    if isinstance(error, ApiError):
        code = error.code
        errors = [_describe(error.location, error.reason)]
        retry_after = error.retry_after
    else:
        code = _FRAMEWORK_STATUSES.get(error.status_code, "internal_error")
        errors = [_describe(("body",), "malformed")]
        retry_after = None
    if PROBLEMS[code] >= 500:
        log_failure(error)
    # The only header that is kept: its value comes from the route.
    allow = (error.headers or {}).get("Allow") if code == "method_not_allowed" else None
    return problem_response(
        code, _request_id(request), errors=errors, retry_after=retry_after, allow=allow
    )


async def _handle_validation_error(request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, RequestValidationError)
    errors: list[dict[str, object]] = []
    for item in error.errors():
        # The type is a static name; the message, the input, and the context can quote a value.
        description = _describe(_safe_location(item), item["type"])
        # Unknown names look the same, so a body full of them gets one entry.
        if description not in errors:
            errors.append(description)
    return problem_response("invalid_request", _request_id(request), errors=errors)


async def _handle_domain_error(request: Request, error: Exception) -> JSONResponse:
    code = next(_DOMAIN_ERRORS[base] for base in type(error).__mro__ if base in _DOMAIN_ERRORS)
    if PROBLEMS[code] >= 500:
        log_failure(error)
    retry_after = getattr(error, "retry_after", None)
    # Only an invalid question is an `invalid_request`, and only that code shows the errors.
    errors = [_describe(("body", "question"), "invalid_question")]
    return problem_response(code, _request_id(request), errors=errors, retry_after=retry_after)


def _safe_location(item: Mapping[str, Any]) -> Location:
    """Hide a name that the contract does not define.

    It relies on the schemas, which forbid extra fields and have no mapping with free keys.
    """
    location: Location = item["loc"]
    if item["type"] == "extra_forbidden":
        return (*location[:-1], UNKNOWN_NAME)
    # The position of the error in malformed JSON says nothing useful.
    return location[:1] if item["type"] == "json_invalid" else location


def _describe(location: Location, reason: str) -> dict[str, object]:
    return {"location": list(location), "reason": reason}


def _request_id(request: Request) -> str:
    # Set by `RequestMiddleware`, which wraps every handler.
    return str(request.state.context.request_id)
