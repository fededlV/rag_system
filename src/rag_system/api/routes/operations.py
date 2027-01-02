"""`/v1/metrics`: read-only data about the operation.

The handlers are not coroutines, so the framework reads the files in a worker thread.
"""

from dataclasses import asdict
from typing import Annotated

from fastapi import APIRouter, Query, Request

from rag_system.api.middleware import ServiceRoute
from rag_system.api.schemas import (
    MetricsResponse,
)
from rag_system.application.stats import MAXIMUM_DAYS, load_stats
from rag_system.observability.store import EvaluationStore
from rag_system.resilience.cost_guard import CostGuard

router = APIRouter(prefix="/v1", route_class=ServiceRoute)


@router.get("/metrics")
def read_metrics(
    request: Request, days: Annotated[int | None, Query(ge=1, le=MAXIMUM_DAYS)] = None
) -> MetricsResponse:
    """Return the values of `rag stats --json` for the last `days`, or for all the traces."""
    cost_guard: CostGuard = request.app.state.cost_guard
    budget = cost_guard.budget_summary()
    stats = load_stats(_store(request), days)
    return MetricsResponse.model_validate({**asdict(stats), "budget": asdict(budget)})


def _store(request: Request) -> EvaluationStore:
    store: EvaluationStore = request.app.state.evaluation_store
    return store
