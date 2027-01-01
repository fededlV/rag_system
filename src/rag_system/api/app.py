"""Composition of the HTTP service."""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from rag_system.api.errors import ApiError, install_error_handlers
from rag_system.api.middleware import RequestMiddleware, ServiceRoute
from rag_system.config import Settings

API_VERSION = "1.0.0"
PROTECTED_PREFIX = "/v1/"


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
    app.state.guard = _deny_protected_routes
    install_error_handlers(app)
    app.add_middleware(RequestMiddleware, max_body_bytes=settings.api.max_body_bytes)

    @app.get("/openapi.json", include_in_schema=False)
    async def openapi() -> JSONResponse:
        return JSONResponse(app.openapi())

    return app


async def _deny_protected_routes(request: Request) -> None:
    """Fail closed: without authentication, no protected route can be called."""
    if request.scope["path"].startswith(PROTECTED_PREFIX):
        raise ApiError("unauthorized")
