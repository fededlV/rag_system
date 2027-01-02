"""`/health` and `/ready`: public, and without any detail of a failure."""

import asyncio
import time
from collections.abc import Callable

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from rag_system.api.middleware import ServiceRoute
from rag_system.api.openapi import PUBLIC_PROBLEMS, problem_responses
from rag_system.application.query import QueryPipeline
from rag_system.observability.telemetry import get_logger
from rag_system.resilience.cost_guard import CostGuard
from rag_system.security.api_keys import ApiKeyStore

REUSE_SECONDS = 2.0

_LOGGER = get_logger(__name__)

router = APIRouter(route_class=ServiceRoute)


class HealthResponse(BaseModel):
    status: str = "ok"


class ReadinessChecks(BaseModel):
    qdrant: bool
    index: bool
    model: bool
    ledger: bool
    keys: bool


class ReadinessResponse(BaseModel):
    """`ready` is `true` only if every check passes."""

    ready: bool
    checks: ReadinessChecks


class ReadinessProbe:
    """Runs the checks, and reuses their result so that many requests do not load Qdrant."""

    def __init__(self, pipeline: QueryPipeline, cost_guard: CostGuard, keys: ApiKeyStore) -> None:
        self._pipeline = pipeline
        self._cost_guard = cost_guard
        self._keys = keys
        # The requests wait here and not in threads, which are limited and shared by every route.
        self._lock = asyncio.Lock()
        self._last: tuple[float, ReadinessResponse] | None = None

    async def read(self) -> ReadinessResponse:
        async with self._lock:
            if self._last is not None and time.monotonic() - self._last[0] < REUSE_SECONDS:
                return self._last[1]
            result = await run_in_threadpool(self._check)
            self._last = time.monotonic(), result
            return result

    def _check(self) -> ReadinessResponse:
        indexed: list[bool] = []
        checks = ReadinessChecks(
            qdrant=_passes("qdrant", lambda: indexed.append(self._pipeline.has_index())),
            index=indexed == [True],
            model=self._pipeline.is_loaded,
            ledger=_passes("ledger", self._cost_guard.check_usable),
            keys=_passes("keys", self._keys.load),
        )
        return ReadinessResponse(ready=all(checks.model_dump().values()), checks=checks)


def _passes(component: str, check: Callable[[], object]) -> bool:
    try:
        check()
    except Exception as error:  # noqa: BLE001 - any failure means that it is not ready
        _LOGGER.warning("api.not_ready", component=component, error_type=type(error).__name__)
        return False
    return True


@router.get("/health", responses=problem_responses(*PUBLIC_PROBLEMS))
async def read_health() -> HealthResponse:
    """Tell that the process answers. It uses no dependency."""
    return HealthResponse()


@router.get(
    "/ready",
    responses={**problem_responses(*PUBLIC_PROBLEMS), 503: {"model": ReadinessResponse}},
)
async def read_readiness(request: Request, response: Response) -> ReadinessResponse:
    """Tell whether the service can answer questions: 503 if any check fails."""
    probe: ReadinessProbe = request.app.state.readiness
    result = await probe.read()
    if not result.ready:
        response.status_code = 503
    return result
