"""The query pipeline: guardrails, budget, cache, retrieval, generation, and trace."""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path

from rag_system.application import factories as defaults
from rag_system.application.ingestion import IndexActivity, QueryWindow, WindowedCache
from rag_system.config import Settings
from rag_system.domain.errors import (
    BudgetExceededError,
    CostLedgerError,
    EvaluationStoreError,
    GenerationError,
    InvalidQuestionError,
    RerankerError,
    VectorStoreError,
)
from rag_system.domain.models import AnswerResult, Role
from rag_system.domain.ports import (
    Embedder,
    LLMClient,
    Reranker,
    ResponseCache,
    Tokenizer,
    VectorStore,
)
from rag_system.generation.prompts import detect_language, get_prompt
from rag_system.generation.service import answer_question, build_cached_answer_result
from rag_system.ingestion.pipeline import IngestionReport, ingest
from rag_system.observability.store import EvaluationStore, Trace
from rag_system.observability.telemetry import get_logger
from rag_system.resilience.cache import (
    SqliteResponseCache,
    build_cache_key,
    compute_index_state_hash,
)
from rag_system.resilience.cost_guard import CostGuard
from rag_system.retrieval import model_files
from rag_system.retrieval.hybrid import HybridRetriever
from rag_system.retrieval.model_files import ModelFilesError
from rag_system.security.guardrails import hash_query, validate_query

_LOGGER = get_logger("rag_system.application.query")

# Failures of a dependency or of the budget. Their messages are safe to print.
QUERY_ERRORS = (
    ModelFilesError,
    VectorStoreError,
    BudgetExceededError,
    GenerationError,
    CostLedgerError,
)


@dataclass(frozen=True)
class QueryFactories:
    """Builds each resource of the pipeline when a query first needs it."""

    store: Callable[[Settings], tuple[defaults.Closeable, VectorStore]] = defaults.open_store
    encoder: Callable[[Path, str], tuple[Tokenizer, Embedder]] = defaults.create_encoder
    reranker: Callable[[Path, str], Reranker] = defaults.create_reranker
    llm: Callable[..., LLMClient] = defaults.create_llm_client
    answer: Callable[..., AnswerResult] = answer_question


@dataclass(frozen=True)
class QueryOutcome:
    """An answer and its trace, which the caller stores after it delivers the answer."""

    result: AnswerResult
    trace: Trace


class _Shared[T]:
    """A value that the first caller creates and all threads share. A failure is not kept."""

    def __init__(self, create: Callable[[], T]) -> None:
        self._create = create
        self._lock = threading.Lock()
        self._values: list[T] = []

    def get(self) -> T:
        with self._lock:
            if not self._values:
                self._values.append(self._create())
            return self._values[0]

    def created(self) -> T | None:
        with self._lock:
            return self._values[0] if self._values else None


class QueryPipeline:
    """Answers questions with resources that are created once and live until `close`."""

    def __init__(
        self,
        settings: Settings,
        *,
        api_key: str,
        cost_guard: CostGuard,
        factories: QueryFactories | None = None,
    ) -> None:
        self._settings = settings
        self._cost_guard = cost_guard
        self._factories = build = factories or QueryFactories()
        # The owner of an ingestion in the same process reports it here.
        self.index_activity = IndexActivity()
        self._store = _Shared(lambda: build.store(settings))
        self._encoder = _Shared(self._load_encoder)
        self._reranker = _Shared(self._load_reranker)
        self._llm = _Shared(
            lambda: build.llm(settings=settings, api_key=api_key, cost_guard=cost_guard)
        )

    def load(self) -> None:
        """Load the models before the first query. Without the reranker, the queries degrade."""
        self._encoder.get()
        if self._settings.retrieval.reranker.enabled:
            self._reranker.get()

    @property
    def is_loaded(self) -> bool:
        return self._encoder.created() is not None

    def has_index(self) -> bool:
        """Return whether the collection exists and is not empty, or raise `VectorStoreError`."""
        _, store = self._store.get()
        return bool(store.point_ids())

    def answer(
        self,
        question: str,
        role: Role,
        *,
        as_of_date: date | None = None,
        use_cache: bool = True,
    ) -> QueryOutcome:
        """Answer `question` for `role`.

        An invalid or blocked question raises `GuardrailError` and stores no trace. The errors
        of `QUERY_ERRORS` store their trace here. An answer that overlaps with an ingestion of
        `index_activity` is degraded and not cached.
        """
        cleaned = validate_query(question, max_chars=self._settings.security.max_query_chars)
        window = self.index_activity.watch()
        try:
            result = self._answer(cleaned, role, as_of_date, use_cache, window)
        except QUERY_ERRORS as error:
            self.save_trace(failure_trace(self._settings, role, cleaned, error))
            raise
        if window.overlapped():
            _LOGGER.warning("ask.index_changed", role=role.value, degraded=True)
            result = replace(result, degraded=True)
        return QueryOutcome(result, _answer_trace(result, cleaned))

    def ingest(self) -> IngestionReport:
        """Index the corpus as `rag ingest` does, with the store and the model of the queries."""
        _, store = self._store.get()
        tokenizer, embedder = self._encoder.get()
        return ingest(
            self._settings.corpus_dir,
            chunking=self._settings.chunking,
            tokenizer=tokenizer,
            embedder=embedder,
            store=store,
        )

    def save_trace(self, trace: Trace) -> None:
        """Store the trace. A failure is only logged, because the user already has a result."""
        if not self._settings.evaluation.trace_enabled:
            return
        try:
            EvaluationStore(self._settings.evaluation.store_path).save_trace(trace)
        except EvaluationStoreError as error:
            _LOGGER.warning("trace.error", error_type=type(error).__name__)

    def close(self) -> None:
        """Close the connection to the store, if a query opened it."""
        opened = self._store.created()
        if opened is not None:
            opened[0].close()

    def _answer(
        self,
        question: str,
        role: Role,
        as_of_date: date | None,
        use_cache: bool,
        window: QueryWindow,
    ) -> AnswerResult:
        settings = self._settings
        spent = self._cost_guard.total_spent()
        self._cost_guard.check_writable()
        _, store = self._store.get()

        cache: ResponseCache | None = None
        cache_key: str | None = None
        cache_degraded = False
        if settings.resilience.cache.enabled and use_cache:
            stored = SqliteResponseCache(
                settings.resilience.cache.path,
                max_entries=settings.resilience.cache.max_entries,
            )
            cache = WindowedCache(stored, window)
            cache_key = self._cache_key(question, role, as_of_date, store)
            started = time.perf_counter()
            try:
                cached = cache.get(cache_key)
            except (sqlite3.Error, OSError) as error:
                _LOGGER.warning("cache.error", error_type=type(error).__name__)
                cache_degraded = True
                cached = None
            if cached is not None:
                return build_cached_answer_result(
                    cached,
                    role=role,
                    budget_spent_usd=spent,
                    budget_limit_usd=settings.budget.max_budget_usd,
                    budget_warn_threshold_ratio=settings.budget.warn_threshold_ratio,
                    duration_ms=(time.perf_counter() - started) * 1000.0,
                )

        tokenizer, embedder = self._encoder.get()
        if tokenizer.count_query_input(question) > tokenizer.max_input_tokens:
            raise InvalidQuestionError(
                f"question exceeds the limit of {tokenizer.max_input_tokens} tokens"
            )
        return self._factories.answer(
            question,
            role,
            retriever=self._retriever(embedder, store, role),
            llm=self._llm.get(),
            top_k=settings.retrieval.top_k,
            min_score=settings.retrieval.dense_min_score(settings.embedding.model),
            reranker_min_score=settings.retrieval.reranker.min_score,
            budget_spent_usd=spent,
            budget_limit_usd=settings.budget.max_budget_usd,
            budget_warn_threshold_ratio=settings.budget.warn_threshold_ratio,
            as_of_date=as_of_date,
            cache=cache,
            cache_key=cache_key,
            cache_ttl_seconds=settings.resilience.cache.ttl_seconds,
            cache_degraded=cache_degraded,
            max_query_chars=settings.security.max_query_chars,
        )

    def _cache_key(
        self, question: str, role: Role, as_of_date: date | None, store: VectorStore
    ) -> str:
        settings = self._settings
        retrieval = settings.retrieval
        prompt = get_prompt(settings.generation.prompt_version)
        return build_cache_key(
            query_hash=hash_query(question),
            role=role,
            model_id=settings.generation.model,
            prompt_version=prompt.version,
            prompt_sha256=prompt.sha256,
            index_state_hash=compute_index_state_hash(store.point_ids()),
            retrieval_mode=retrieval.mode,
            embedder_model=model_files.get_spec(settings.embedding.model).model_id,
            top_k=retrieval.top_k,
            min_score=retrieval.dense_min_score(settings.embedding.model),
            rrf_k=retrieval.rrf_k,
            prefetch_limit=retrieval.prefetch_limit,
            reranker_enabled=retrieval.reranker.enabled,
            reranker_model=retrieval.reranker.model,
            reranker_candidates=retrieval.reranker.candidates,
            reranker_min_score=retrieval.reranker.min_score,
            as_of_date=as_of_date,
        )

    def _retriever(self, embedder: Embedder, store: VectorStore, role: Role) -> HybridRetriever:
        config = self._settings.retrieval
        reranker: Reranker | None = None
        load_error: str | None = None
        if config.reranker.enabled:
            reranker, load_error = self._reranker.get()
        if load_error is not None:
            _LOGGER.warning(
                "retrieval.reranker_degraded",
                role=role.value,
                mode=config.mode,
                error_type=load_error,
                degraded=True,
            )
        return HybridRetriever(
            embedder,
            store,
            mode=config.mode,
            rrf_k=config.rrf_k,
            prefetch_limit=config.prefetch_limit,
            reranker=reranker,
            reranker_candidates=config.reranker.candidates,
            reranker_timeout_seconds=config.reranker.timeout_seconds,
            force_degraded=load_error is not None,
        )

    def _load_encoder(self) -> tuple[Tokenizer, Embedder]:
        embedding = self._settings.embedding
        tokenizer, embedder = self._factories.encoder(embedding.cache_dir, embedding.model)
        embedder.load()
        return tokenizer, embedder

    def _load_reranker(self) -> tuple[Reranker | None, str | None]:
        """Return the loaded reranker, or the type of the error that degrades every query."""
        try:
            reranker = self._factories.reranker(
                self._settings.embedding.cache_dir, self._settings.retrieval.reranker.model
            )
            reranker.load()
        except (ModelFilesError, RerankerError) as error:
            return None, type(error).__name__
        return reranker, None


def _answer_trace(result: AnswerResult, question: str) -> Trace:
    usage = result.usage
    return Trace(
        role=result.role.value,
        language=result.language or detect_language(question),
        model=result.model,
        prompt_version=result.prompt_version,
        abstained=result.abstained,
        degraded=result.degraded,
        cached=result.cached,
        retrieved_count=result.retrieved_count,
        citation_count=len(result.citations),
        input_tokens=usage.input_tokens if usage is not None else None,
        output_tokens=usage.output_tokens if usage is not None else None,
        cache_write_tokens=usage.cache_creation_input_tokens if usage is not None else None,
        cache_read_tokens=usage.cache_read_input_tokens if usage is not None else None,
        cost_usd=result.cost_usd,
        retrieval_ms=None if result.cached else result.retrieval_ms,
        generation_ms=result.generation_ms,
    )


def failure_trace(settings: Settings, role: Role, question: str, error: Exception) -> Trace:
    """Return the trace of a valid question whose query failed with `error`."""
    return Trace(
        role=role.value,
        language=detect_language(question),
        model=settings.generation.model,
        prompt_version=settings.generation.prompt_version,
        error_type=type(error).__name__,
    )
