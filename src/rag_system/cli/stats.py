"""Output of `rag stats`."""

import json
from dataclasses import asdict
from datetime import UTC, datetime, timedelta

from rag_system.evaluation.operations import OperationalStats, summarize_traces
from rag_system.observability.store import EvaluationStore
from rag_system.resilience.cost_guard import BudgetSummary


def load_stats(store: EvaluationStore, days: int | None) -> OperationalStats:
    """Summarize the traces of the last `days`, without creating a missing store."""
    if not store.exists():
        return summarize_traces(())
    since = None if days is None else datetime.now(UTC) - timedelta(days=days)
    return summarize_traces(store.traces(since=since))


def format_json(stats: OperationalStats, budget: BudgetSummary) -> str:
    return json.dumps({**asdict(stats), "budget": asdict(budget)}, allow_nan=False)


def format_text(stats: OperationalStats, budget: BudgetSummary) -> str:
    def ms(value: float | None) -> str:
        return "n/a" if value is None else f"{value:.1f}ms"

    def usd(value: float | None) -> str:
        return "n/a" if value is None else f"${value:.6f}"

    def rate(value: float | None) -> str:
        return "n/a" if value is None else f"{value:.1%}"

    return "\n".join(
        (
            f"requests={stats.requests}",
            f"retrieval p50={ms(stats.retrieval_p50_ms)} p95={ms(stats.retrieval_p95_ms)}",
            f"generation p50={ms(stats.generation_p50_ms)} p95={ms(stats.generation_p95_ms)}",
            f"cost mean={usd(stats.mean_cost_usd)} total={usd(stats.total_cost_usd)}",
            f"rates error={rate(stats.error_rate)} abstention={rate(stats.abstention_rate)} "
            f"degraded={rate(stats.degraded_rate)} cache_hit={rate(stats.cache_hit_rate)}",
            f"ledger spent=${budget.spent_usd:.6f} reserved=${budget.reserved_usd:.6f} "
            f"remaining=${budget.remaining_usd:.6f} limit=${budget.max_budget_usd:.2f} "
            f"calls={budget.call_count} reserved_calls={budget.reserved_call_count}",
        )
    )
