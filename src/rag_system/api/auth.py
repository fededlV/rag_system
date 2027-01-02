"""Access to the `/v1` routes: authentication, rate limits, and authorization, in that order.

The role of a request comes only from its API key.
"""

import re
import time
from collections.abc import Callable
from hmac import compare_digest

from fastapi import Request
from fastapi.dependencies.models import Dependant
from fastapi.dependencies.utils import get_flat_params, get_validation_alias
from fastapi.routing import APIRoute
from starlette.concurrency import run_in_threadpool

from rag_system.api.errors import UNKNOWN_NAME, ApiError
from rag_system.api.middleware import request_context
from rag_system.config import Settings
from rag_system.domain.models import Role
from rag_system.security.api_keys import ApiKey, ApiKeyStore, digest
from rag_system.security.guardrails import SlidingWindowRateLimiter

PROTECTED_PREFIX = "/v1/"
# Every other protected route is only for `admin`, also a new one that nobody listed.
ROUTES_FOR_ANY_ROLE = frozenset({"/v1/query", "/v1/me"})

MAX_HEADER_BYTES = 256
MAX_TRACKED_ADDRESSES = 1024

_CREDENTIALS = re.compile(r"bearer +([\x21-\x7e]+)", re.IGNORECASE)


class AccessGuard:
    """Check of every request, after routing and before the body is read."""

    def __init__(self, settings: Settings, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._store = ApiKeyStore(settings.api.keys_path)
        limit = settings.security.rate_limit
        self._limited = limit.enabled
        self._requests = SlidingWindowRateLimiter(
            max_requests=limit.max_requests, window_seconds=limit.window_seconds, clock=clock
        )
        self._failures = SlidingWindowRateLimiter(
            max_requests=limit.max_requests,
            window_seconds=limit.window_seconds,
            max_keys=MAX_TRACKED_ADDRESSES,
            clock=clock,
        )

    async def __call__(self, request: Request) -> None:
        if not request.scope["path"].startswith(PROTECTED_PREFIX):
            return
        # Read on each request, so that a new or revoked key needs no restart. It comes before
        # the header, because a damaged file closes the service for every request.
        keys = await run_in_threadpool(self._store.load)
        key = _find_key(keys, _read_credentials(request))
        if key is None:
            if self._limited:
                # The address of the connection: a client can forge `X-Forwarded-For`.
                self._failures.check(request.client.host if request.client else "")
            raise ApiError("unauthorized")
        context = request_context(request)
        context.role, context.key_id, context.client = key.role, key.key_id, key.client
        if self._limited:
            self._requests.check(key.key_id)
        route: APIRoute = request.scope["route"]
        if key.role is not Role.ADMIN and route.path_format not in ROUTES_FOR_ANY_ROLE:
            raise ApiError("forbidden")
        if not _query_names(route).issuperset(request.query_params):
            raise ApiError(
                "invalid_request", location=("query", UNKNOWN_NAME), reason="extra_forbidden"
            )


def _read_credentials(request: Request) -> str | None:
    values = request.headers.getlist("authorization")
    # The framework decodes headers as Latin-1, so each character is one byte.
    if len(values) != 1 or len(values[0]) > MAX_HEADER_BYTES:
        return None
    match = _CREDENTIALS.fullmatch(values[0])
    return match[1] if match else None


def _find_key(keys: tuple[ApiKey, ...], credentials: str | None) -> ApiKey | None:
    """Return the active key of the credentials. It compares them with every stored digest."""
    if credentials is None:
        return None
    presented = digest(credentials)
    found = [key for key in keys if compare_digest(key.sha256, presented)]
    return next((key for key in found if key.active), None)


def _query_names(route: APIRoute) -> set[str]:
    """Return the query parameters that a route declares in its own signature.

    The framework ignores unknown ones, unless the route has a model that forbids them.
    """
    declared = Dependant(query_params=route.dependant.query_params)
    return {get_validation_alias(field) for field in get_flat_params(declared)}
