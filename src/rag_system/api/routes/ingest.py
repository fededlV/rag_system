"""`/v1/ingest`: start an ingestion in the background, and read its status."""

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool

from rag_system.api.errors import ApiError
from rag_system.api.middleware import ServiceRoute
from rag_system.api.openapi import ADMIN_PROBLEMS, problem_responses
from rag_system.api.schemas import IngestionResponse
from rag_system.application.ingestion import IngestionRunner

router = APIRouter(prefix="/v1", route_class=ServiceRoute)


@router.post(
    "/ingest",
    status_code=202,
    responses=problem_responses(*ADMIN_PROBLEMS, "ingestion_running"),
)
async def start_ingestion(request: Request) -> IngestionResponse:
    """Index the configured corpus. Documents that did not change are skipped."""
    if await request.body():
        raise ApiError("invalid_request", reason="body_not_allowed")
    runner: IngestionRunner = request.app.state.ingestion
    # It can wait for an answer that is being stored in the cache.
    status = await run_in_threadpool(runner.start)
    if status is None:
        raise ApiError("ingestion_running")
    return IngestionResponse.model_validate(status)


@router.get("/ingest", responses=problem_responses(*ADMIN_PROBLEMS))
async def read_ingestion(request: Request) -> IngestionResponse:
    """Return the state of the last ingestion since the service started."""
    runner: IngestionRunner = request.app.state.ingestion
    return IngestionResponse.model_validate(await run_in_threadpool(runner.status))
