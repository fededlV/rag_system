"""Composition of the HTTP service."""

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from rag_system.api.auth import AccessGuard
from rag_system.api.errors import install_error_handlers
from rag_system.api.middleware import RequestMiddleware, ServiceRoute
from rag_system.config import Settings

API_VERSION = "1.0.0"


def create_app(settings: Settings) -> FastAPI:
    app = FastAPI(
        title="RAG System API",
        version=API_VERSION,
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
    # Authentication, rate limit, and authorization: it runs after routing and before the body.
    app.state.guard = AccessGuard(settings)
    install_error_handlers(app)
    app.add_middleware(RequestMiddleware, max_body_bytes=settings.api.max_body_bytes)

    @app.get("/openapi.json", include_in_schema=False)
    async def openapi() -> JSONResponse:
        return JSONResponse(app.openapi())

    return app
