"""Builds the adapters of the query pipeline from the settings."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from rag_system.config import Settings
from rag_system.domain.errors import PricingError
from rag_system.domain.ports import Embedder, LLMClient, Reranker, Tokenizer, VectorStore
from rag_system.generation.anthropic_client import AnthropicClient
from rag_system.generation.anthropic_transport import CallReservations
from rag_system.resilience.cost_guard import CostGuard
from rag_system.resilience.policies import CircuitBreaker, RetryPolicy
from rag_system.resilience.pricing import PricingTable, load_pricing
from rag_system.retrieval import dense, qdrant_store
from rag_system.retrieval.model_files import DEFAULT_MODEL_KEY
from rag_system.retrieval.qdrant_store import QdrantStore
from rag_system.retrieval.reranker import OnnxCrossEncoderReranker


class Closeable(Protocol):
    """A connection that its owner must close."""

    def close(self) -> None: ...


def load_model_pricing(settings: Settings) -> PricingTable:
    """Return the pricing table, which must define the configured model."""
    pricing = load_pricing(settings.budget.pricing_file)
    if not pricing.has_model(settings.generation.model):
        raise PricingError(f"generation.model is not defined in {settings.budget.pricing_file}")
    return pricing


def read_api_key(settings: Settings) -> str:
    """Return the Anthropic API key, or an empty text if it is not set."""
    if settings.anthropic_api_key is None:
        return ""
    return settings.anthropic_api_key.get_secret_value().strip()


def create_cost_guard(settings: Settings, pricing: PricingTable) -> CostGuard:
    return CostGuard(
        pricing=pricing,
        ledger_path=settings.budget.ledger_path,
        max_budget_usd=settings.budget.max_budget_usd,
        max_cost_per_query_usd=settings.budget.max_cost_per_query_usd,
        warn_threshold_ratio=settings.budget.warn_threshold_ratio,
    )


def open_store(
    settings: Settings, *, store_class: Callable[..., VectorStore] = QdrantStore
) -> tuple[Closeable, VectorStore]:
    """Return the client and the store of the configured model, without loading the model."""
    encoder = dense.get_encoder_config(settings.embedding.model)
    client = qdrant_store.create_client(settings.qdrant)
    try:
        store = store_class(
            client,
            settings.qdrant,
            dimension=encoder.dimension,
            collection_slug=encoder.collection_slug,
        )
    except BaseException:
        client.close()
        raise
    return client, store


def create_encoder(
    cache_dir: Path, model_key: str = DEFAULT_MODEL_KEY
) -> tuple[Tokenizer, Embedder]:
    return dense.create_encoder(cache_dir, model_key)


def create_reranker(cache_dir: Path, model_key: str) -> Reranker:
    return OnnxCrossEncoderReranker(cache_dir, model_key)


def create_llm_client(
    *,
    settings: Settings,
    api_key: str,
    cost_guard: CostGuard,
    reservations: CallReservations | None = None,
) -> LLMClient:
    return AnthropicClient(
        api_key=api_key,
        model=settings.generation.model,
        api_base_url=str(settings.generation.api_base_url),
        api_version=settings.generation.api_version,
        timeout_seconds=settings.generation.timeout_seconds,
        max_output_tokens=settings.generation.max_output_tokens,
        cost_guard=cost_guard,
        prompt_version=settings.generation.prompt_version,
        retry_policy=create_retry_policy(settings),
        circuit_breaker=create_circuit_breaker(settings),
        reservations=reservations,
    )


def create_retry_policy(settings: Settings) -> RetryPolicy:
    retry = settings.resilience.retry
    return RetryPolicy(
        max_attempts=retry.max_attempts,
        base_delay_seconds=retry.base_delay_seconds,
        max_delay_seconds=retry.max_delay_seconds,
        jitter_ratio=retry.jitter_ratio,
    )


def create_circuit_breaker(settings: Settings) -> CircuitBreaker:
    breaker = settings.resilience.circuit_breaker
    return CircuitBreaker(
        component="anthropic",
        failure_threshold=breaker.failure_threshold,
        recovery_timeout_seconds=breaker.recovery_timeout_seconds,
        half_open_max_calls=breaker.half_open_max_calls,
    )
