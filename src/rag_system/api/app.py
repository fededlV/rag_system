"""Composition of the HTTP service."""

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import cache

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from rag_system.api.auth import AccessGuard
from rag_system.api.errors import install_error_handlers
from rag_system.api.middleware import RequestMiddleware, ServiceRoute
from rag_system.api.openapi import build_schema
from rag_system.api.routes import health, ingest, me, operations, query, web
from rag_system.api.routes.health import ReadinessProbe
from rag_system.api.routes.query import QueryService
from rag_system.application.factories import create_cost_guard
from rag_system.application.ingestion import IngestionRunner
from rag_system.application.query import QueryPipeline
from rag_system.config import Settings
from rag_system.observability.store import EvaluationStore
from rag_system.resilience.pricing import load_pricing
from rag_system.security.api_keys import ApiKeyStore

API_VERSION = "1.1.0"
# It leaves time to exit within the 10 seconds that a shutdown can take.
SHUTDOWN_GRACE_SECONDS = 8.0


def create_app(
    settings: Settings,
    pipeline: QueryPipeline | None = None,
    *,
    shutdown_grace_seconds: float = SHUTDOWN_GRACE_SECONDS,
) -> FastAPI:
    """Return the service. The caller owns `pipeline`, and closes it after the last request.

    Without a pipeline, the service has only `/openapi.json`. With one, an invalid pricing table
    raises `PricingError`. The shutdown waits at most `shutdown_grace_seconds` for the running
    queries and ingestion, from `app.state.shutdown_started` if the server sets that time.
    """

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Before the first request, because it is slow and would block the other ones.
        app.openapi()
        yield
        if pipeline is not None:
            # The server already waited for its connections, and both waits share one limit.
            started = app.state.shutdown_started
            deadline = (time.monotonic() if started is None else started) + shutdown_grace_seconds
            await asyncio.to_thread(
                _wait_for_work, app.state.queries, app.state.ingestion, deadline
            )

    app = FastAPI(
        title="RAG System API",
        version=API_VERSION,
        lifespan=lifespan,
        # Without the routes of the framework, which also turns off the documentation pages.
        openapi_url=None,
        redirect_slashes=False,
        # It exports exception messages, and an environment variable can turn it on.
        telemetry={
            "tracing": False,
            "metrics": False,
            "logs": False,
            "operation_spans": False,
            "auto_configure": False,
        },
    )
    app.router.route_class = ServiceRoute
    app.state.shutdown_started = None
    # Authentication, rate limit, and authorization: it runs after routing and before the body.
    app.state.guard = AccessGuard(settings)
    install_error_handlers(app)
    app.add_middleware(RequestMiddleware, max_body_bytes=settings.api.max_body_bytes)

    if pipeline is not None:
        app.state.queries = QueryService(settings, pipeline)
        app.state.ingestion = IngestionRunner(pipeline.ingest, pipeline.index_activity)
        app.state.cost_guard = create_cost_guard(
            settings, load_pricing(settings.budget.pricing_file)
        )
        app.state.evaluation_store = EvaluationStore(settings.evaluation.store_path)
        app.state.readiness = ReadinessProbe(
            pipeline, app.state.cost_guard, ApiKeyStore(settings.api.keys_path)
        )
        app.state.site = web.load_site(settings.api.web_dir)
        app.include_router(web.router)
        app.include_router(health.router)
        app.include_router(query.router)
        app.include_router(me.router)
        app.include_router(ingest.router)
        app.include_router(operations.router)

    app.openapi = cache(lambda: build_schema(app))  # type: ignore[method-assign]

    @app.get("/openapi.json", include_in_schema=False)
    async def openapi() -> JSONResponse:
        return JSONResponse(app.openapi())

    return app


def _wait_for_work(queries: QueryService, ingestion: IngestionRunner, deadline: float) -> None:
    """Wait for the work whose client may be gone, with one limit for all of it."""
    queries.wait(max(0.0, deadline - time.monotonic()))
    ingestion.wait(max(0.0, deadline - time.monotonic()))
