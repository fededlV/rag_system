"""Input cost of the baseline if the corpus grows. It is a calculation, not a measurement."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from rag_system.domain.models import TokenUsage
from rag_system.resilience.pricing import PricingTable

GROWTH_FACTORS = (1, 2, 5, 10)
CONTEXT_LIMIT_TOKENS = 1_000_000


@dataclass(frozen=True)
class ProjectionRow:
    """The cost of one query. Without costs, the prompt exceeds the context of the model."""

    role: str
    factor: int
    tokens: int
    cache_read_usd: float | None
    cache_write_usd: float | None


def project_growth(
    prefix_tokens: Mapping[str, int], *, model: str, pricing: PricingTable
) -> tuple[ProjectionRow, ...]:
    """Multiply the prefix of each role, and price it at the tier of its new size."""
    rows = []
    for role, measured in prefix_tokens.items():
        for factor in GROWTH_FACTORS:
            tokens = measured * factor
            read = write = None
            if tokens <= CONTEXT_LIMIT_TOKENS:
                read = pricing.calculate_cost(
                    model, TokenUsage(0, 0, cache_read_input_tokens=tokens)
                )
                write = pricing.calculate_cost(
                    model, TokenUsage(0, 0, cache_creation_input_tokens=tokens)
                )
            rows.append(ProjectionRow(role, factor, tokens, read, write))
    return tuple(rows)
