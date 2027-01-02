"""Operational metrics that `rag stats` and the API share."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from rag_system.evaluation.operations import OperationalStats, summarize_traces
from rag_system.observability.store import EvaluationStore

MAXIMUM_DAYS = 36_500


def load_stats(store: EvaluationStore, days: int | None) -> OperationalStats:
    """Summarize the traces of the last `days`, without creating a missing store."""
    if not store.has_data():
        return summarize_traces(())
    since = None if days is None else datetime.now(UTC) - timedelta(days=days)
    return summarize_traces(store.traces(since=since))
