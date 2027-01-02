"""`/v1/metrics`, `/v1/evals`, and `/v1/traces`: read-only data about the operation.

The handlers are not coroutines, so the framework reads the files in a worker thread.
"""

import json
from base64 import urlsafe_b64decode, urlsafe_b64encode
from dataclasses import asdict
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request

from rag_system.api.errors import ApiError
from rag_system.api.middleware import ServiceRoute
from rag_system.api.openapi import ADMIN_PROBLEMS, problem_responses
from rag_system.api.schemas import (
    Flag,
    MetricsResponse,
    RunDetailResponse,
    RunMetricsResponse,
    RunPageResponse,
    RunResponse,
    TracePageResponse,
    TraceResponse,
)
from rag_system.application.stats import MAXIMUM_DAYS, load_stats
from rag_system.domain.models import Role
from rag_system.evaluation.aggregates import summarize_run
from rag_system.evaluation.comparison import find_run
from rag_system.evaluation.report_files import to_json_types
from rag_system.observability.store import EvaluationStore, StoredRun, TraceFilters
from rag_system.resilience.cost_guard import CostGuard

_MAX_CURSOR_CHARS = 512
_MAX_TRACE_ID = 2**63 - 1

type Limit = Annotated[int, Query(ge=1, le=100)]
type Cursor = Annotated[str | None, Query(min_length=1, max_length=_MAX_CURSOR_CHARS)]

router = APIRouter(prefix="/v1", route_class=ServiceRoute)


@router.get(
    "/metrics",
    responses=problem_responses(*ADMIN_PROBLEMS, "ledger_unavailable", "store_unavailable"),
)
def read_metrics(
    request: Request, days: Annotated[int | None, Query(ge=1, le=MAXIMUM_DAYS)] = None
) -> MetricsResponse:
    """Return the values of `rag stats --json` for the last `days`, or for all the traces."""
    cost_guard: CostGuard = request.app.state.cost_guard
    budget = cost_guard.budget_summary()
    stats = load_stats(_store(request), days)
    return MetricsResponse.model_validate({**asdict(stats), "budget": asdict(budget)})


@router.get("/evals", responses=problem_responses(*ADMIN_PROBLEMS, "store_unavailable"))
def list_runs(request: Request, limit: Limit = 50, cursor: Cursor = None) -> RunPageResponse:
    """Return the evaluation runs from newest to oldest."""
    before = None if cursor is None else _run_position(cursor)
    page = _store(request).run_page(limit=limit, before=before)
    return RunPageResponse(
        items=[RunResponse.model_validate(_describe(run)) for run in page.items],
        next_cursor=None if page.next_before is None else _encode(*page.next_before),
    )


@router.get(
    "/evals/{run_id}",
    responses=problem_responses(*ADMIN_PROBLEMS, "not_found", "store_unavailable"),
)
def read_run(request: Request, run_id: str) -> RunDetailResponse:
    """Return a run, with its aggregates if it finished."""
    data = find_run(_store(request), run_id)
    if data is None:
        raise ApiError("not_found")
    metrics = (
        RunMetricsResponse.model_validate(to_json_types(summarize_run(data)))
        if data.finished
        else None
    )
    return RunDetailResponse.model_validate({**_describe(data.run), "metrics": metrics})


@router.get("/traces", responses=problem_responses(*ADMIN_PROBLEMS, "store_unavailable"))
def list_traces(
    request: Request,
    role: Role | None = None,
    language: Literal["es", "en"] | None = None,
    model: Annotated[str | None, Query(min_length=1, max_length=100)] = None,
    abstained: Flag = None,
    failed: Flag = None,
    limit: Limit = 50,
    cursor: Cursor = None,
) -> TracePageResponse:
    """Return the traces that match every filter, from newest to oldest."""
    page = _store(request).trace_page(
        limit=limit,
        before=None if cursor is None else _trace_position(cursor),
        filters=TraceFilters(
            role=None if role is None else role.value,
            language=language,
            model=model,
            abstained=abstained,
            failed=failed,
        ),
    )
    return TracePageResponse(
        items=[
            TraceResponse.model_validate(
                {"trace_id": item.trace_id, "created_at": item.created_at, **asdict(item.trace)}
            )
            for item in page.items
        ],
        next_cursor=None if page.next_before is None else _encode(page.next_before),
    )


def _store(request: Request) -> EvaluationStore:
    store: EvaluationStore = request.app.state.evaluation_store
    return store


def _describe(run: StoredRun) -> dict[str, object]:
    return {"run_id": run.run_id, "started_at": run.started_at, "status": run.status} | asdict(
        run.identity
    )


# A cursor is the position of the last item of a page. A client can forge one, which only moves
# the start of the page, so it has no signature.


def _encode(*position: str | int) -> str:
    content = json.dumps(position, ensure_ascii=False, separators=(",", ":")).encode()
    return urlsafe_b64encode(content).decode().rstrip("=")


def _decode(cursor: str) -> list[object]:
    """Return the values of a cursor, which must be exactly what `_encode` returns for them."""
    try:
        position = json.loads(urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        if isinstance(position, list) and _encode(*position) == cursor:
            return position
    except (ValueError, RecursionError):  # Also for base64 and for text that is not UTF-8.
        pass
    raise _invalid_cursor()


def _trace_position(cursor: str) -> int:
    match _decode(cursor):
        # `True` is an `int`, and a larger number does not fit in SQLite.
        case [int(trace_id)] if trace_id is not True and 1 <= trace_id <= _MAX_TRACE_ID:
            return trace_id
    raise _invalid_cursor()


def _run_position(cursor: str) -> tuple[str, str]:
    match _decode(cursor):
        case [str(started_at), str(run_id)] if _is_time(started_at):
            return started_at, run_id
    raise _invalid_cursor()


def _is_time(text: str) -> bool:
    try:
        return datetime.fromisoformat(text).tzinfo is not None
    except ValueError:
        return False


def _invalid_cursor() -> ApiError:
    return ApiError("invalid_request", location=("query", "cursor"), reason="invalid_cursor")
