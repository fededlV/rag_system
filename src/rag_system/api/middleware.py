"""What surrounds every request: its ID, headers, log event, body limit, and access check.

The checks run in this order: request ID, route and method, access, and validation.
"""

import asyncio
import time
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from fastapi import Request, Response
from fastapi.routing import APIRoute
from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import ClientDisconnect
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from rag_system.api.errors import ApiError, log_failure, problem_response
from rag_system.domain.models import Role
from rag_system.observability.telemetry import bind_correlation_id, get_logger

UNMATCHED_ROUTE = "<unmatched>"
OTHER_METHOD = "<other>"

# The page can only load and call its own origin, and nothing inline runs.
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
        "font-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; "
        "frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
}

_METHODS = frozenset(
    {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE", "CONNECT"}
)
# Longer numbers are over any limit, and `int` rejects the ones with thousands of digits.
_MAX_LENGTH_DIGITS = 20

_logger = get_logger(__name__)

type Guard = Callable[[Request], Awaitable[None]]


@dataclass
class RequestContext:
    """Data of one request. The guard sets the identity; the log event has the role and key ID."""

    request_id: str
    role: Role | None = None
    key_id: str | None = None
    client: str | None = None


def request_context(request: Request) -> RequestContext:
    context = request.state.context
    assert isinstance(context, RequestContext)
    return context


class RequestMiddleware:
    """Outermost layer of the application. No exception passes through it to the server."""

    def __init__(self, app: ASGIApp, max_body_bytes: int) -> None:
        self._app = app
        self._max_body_bytes = max_body_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        context = RequestContext(request_id=str(uuid4()))
        scope.setdefault("state", {})["context"] = context
        status: int | None = None

        async def send_with_headers(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                headers = MutableHeaders(scope=message)
                headers["X-Request-ID"] = context.request_id
                headers["Cache-Control"] = "no-store"
                headers.update(SECURITY_HEADERS)
            await send(message)

        started = time.perf_counter()
        with bind_correlation_id(context.request_id):
            try:
                limited = _limit_body(scope, receive, self._max_body_bytes)
                await self._app(scope, limited, send_with_headers)
            except Exception as error:
                log_failure(error)
                # After the start, the server closes the connection of an incomplete response.
                if status is None:
                    response = problem_response("internal_error", context.request_id)
                    await response(scope, receive, send_with_headers)
            except asyncio.CancelledError:
                # The server cancels the requests that are still running when its shutdown ends,
                # and would answer with plain text.
                if status is None:
                    response = problem_response("internal_error", context.request_id)
                    await response(scope, receive, send_with_headers)
                raise
            finally:
                _logger.info(
                    "api.request",
                    route=getattr(scope.get("route"), "path_format", UNMATCHED_ROUTE),
                    method=scope["method"] if scope["method"] in _METHODS else OTHER_METHOD,
                    status_code=status,
                    duration_ms=round((time.perf_counter() - started) * 1000, 3),
                    role=context.role,
                    key_id=context.key_id,
                )


class ServiceRoute(APIRoute):
    """Route that checks the access before it reads the body.

    The framework reads the body before any dependency runs, so a dependency is too late. Every
    router of the service needs `route_class=ServiceRoute`, and declares its own prefix, which
    the log event would otherwise miss.
    """

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            guard: Guard = request.app.state.guard
            await guard(request)
            if self.body_field is not None and not _is_json(request.headers):
                raise ApiError("unsupported_media_type")
            try:
                # Also for a route without a body, so that the limit holds for all of them.
                await request.body()
            except ClientDisconnect:
                raise ApiError("invalid_request", reason="incomplete") from None
            return await handler(request)

        return handle


def _is_json(headers: Headers) -> bool:
    values = headers.getlist("content-type")
    return len(values) == 1 and values[0].split(";")[0].strip().lower() == "application/json"


def _limit_body(scope: Scope, receive: Receive, limit: int) -> Receive:
    """Reject a larger body when it is read: at once if it declares its size."""
    lengths = Headers(scope=scope).getlist("content-length")
    too_large = any(_exceeds(length, limit) for length in lengths)
    size = 0

    async def receive_limited() -> Message:
        nonlocal size
        if too_large:
            raise ApiError("body_too_large")
        message = await receive()
        size += len(message.get("body", b""))
        if size > limit:
            raise ApiError("body_too_large")
        return message

    return receive_limited


def _exceeds(length: str, limit: int) -> bool:
    if not (length.isascii() and length.isdigit()):
        return False  # The size is still counted.
    return len(length) > _MAX_LENGTH_DIGITS or int(length) > limit
