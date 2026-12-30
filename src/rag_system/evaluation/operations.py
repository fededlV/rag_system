"""Operational metrics of stored `rag ask` traces (S6.5)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from rag_system.evaluation.retrieval_runner import linear_percentile
from rag_system.observability.store import Trace


@dataclass(frozen=True)
class OperationalStats:
    """A value without data is `None`, because zero would look like a measurement."""

    requests: int
    retrieval_p50_ms: float | None
    retrieval_p95_ms: float | None
    generation_p50_ms: float | None
    generation_p95_ms: float | None
    mean_cost_usd: float | None
    total_cost_usd: float | None
    error_rate: float | None
    abstention_rate: float | None
    degraded_rate: float | None
    cache_hit_rate: float | None


def percentile_or_none(values: Sequence[float | None], percentile: float) -> float | None:
    """Return the percentile of the values that are not `None`, or `None` without any."""
    present = [value for value in values if value is not None]
    return linear_percentile(present, percentile) if present else None


def mean_or_none(values: Sequence[float | None]) -> float | None:
    """Return the mean of the values that are not `None`, or `None` without any."""
    present = [value for value in values if value is not None]
    return sum(present) / len(present) if present else None


def summarize_traces(traces: Sequence[Trace]) -> OperationalStats:
    """Aggregate the traces. Failed requests count only in the number and the error rate."""
    retrieval = [trace.retrieval_ms for trace in traces]
    generation = [trace.generation_ms for trace in traces]
    costs = [trace.cost_usd for trace in traces if trace.cost_usd is not None]
    return OperationalStats(
        requests=len(traces),
        retrieval_p50_ms=percentile_or_none(retrieval, 50),
        retrieval_p95_ms=percentile_or_none(retrieval, 95),
        generation_p50_ms=percentile_or_none(generation, 50),
        generation_p95_ms=percentile_or_none(generation, 95),
        mean_cost_usd=mean_or_none(costs),
        total_cost_usd=sum(costs) if costs else None,
        error_rate=mean_or_none([float(trace.error_type is not None) for trace in traces]),
        abstention_rate=_rate([trace.abstained for trace in traces]),
        degraded_rate=_rate([trace.degraded for trace in traces]),
        cache_hit_rate=_rate([trace.cached for trace in traces]),
    )


def _rate(flags: Sequence[bool | None]) -> float | None:
    return mean_or_none([None if flag is None else float(flag) for flag in flags])
