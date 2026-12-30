"""Grounded answering service with RBAC retrieval, guardrails, cache, and citation check."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import date

from rag_system.domain.errors import GenerationError
from rag_system.domain.models import (
    AccessLevel,
    AnswerResult,
    CachedAnswer,
    Chunk,
    Citation,
    GenerationResponse,
    RawCitation,
    RetrievalResult,
    Role,
)
from rag_system.domain.ports import Embedder, LLMClient, ResponseCache, VectorStore
from rag_system.generation.prompts import (
    Language,
    abstention_message,
    chunk_blocks,
    detect_language,
)
from rag_system.observability.telemetry import get_logger
from rag_system.retrieval.hybrid import HybridRetriever
from rag_system.security.guardrails import scan_chunks_for_injection, validate_query

_LOGGER = get_logger("rag_system.generation.service")


def _strip_ws(text: str) -> str:
    return "".join(text.split())


def verify_citations(
    raw_citations: Sequence[RawCitation],
    chunks: Sequence[Chunk],
) -> tuple[tuple[Citation, ...], int]:
    """Validate every raw citation against the retrieved chunks and deduplicate in order."""
    valid: list[Citation] = []
    seen: set[tuple[object, str]] = set()
    rejected = 0

    for raw in raw_citations:
        if not (0 <= raw.search_result_index < len(chunks)):
            rejected += 1
            continue
        chunk = chunks[raw.search_result_index]
        if raw.source != chunk.doc_id:
            rejected += 1
            continue
        blocks = chunk_blocks(chunk)
        if not (0 <= raw.start_block_index < raw.end_block_index <= len(blocks)):
            rejected += 1
            continue
        cited_norm = _strip_ws(raw.cited_text)
        source_blocks = blocks[raw.start_block_index : raw.end_block_index]
        source_norm = _strip_ws("".join(source_blocks))
        if not cited_norm or cited_norm not in source_norm:
            rejected += 1
            continue

        display_quote = "\n".join(source_blocks)
        key = (chunk.chunk_id, display_quote)
        if key not in seen:
            seen.add(key)
            valid.append(
                Citation(
                    chunk_id=chunk.chunk_id,
                    doc_id=chunk.doc_id,
                    section=chunk.section,
                    cited_text=display_quote,
                )
            )
    return tuple(valid), rejected


def build_cached_answer_result(
    cached: CachedAnswer,
    *,
    role: Role,
    budget_spent_usd: float,
    budget_limit_usd: float,
    budget_warn_threshold_ratio: float = 0.80,
    duration_ms: float = 0.0,
) -> AnswerResult:
    """Convert a `CachedAnswer` hit into an `AnswerResult` and emit `ask.cache_hit`."""
    warning = budget_spent_usd >= budget_limit_usd * budget_warn_threshold_ratio
    _LOGGER.info(
        "ask.cache_hit",
        role=role.value,
        model=cached.model,
        prompt_version=cached.prompt_version,
        abstained=cached.abstained,
        citation_count=len(cached.citations),
        cached=True,
        budget_warning=warning,
        duration_ms=duration_ms,
    )
    return AnswerResult(
        answer=cached.answer,
        abstained=cached.abstained,
        citations=cached.citations,
        role=role,
        model=cached.model,
        usage=None,
        cost_usd=0.0,
        budget_spent_usd=budget_spent_usd,
        budget_limit_usd=budget_limit_usd,
        retrieval_ms=0.0,
        generation_ms=None,
        degraded=cached.degraded,
        prompt_version=cached.prompt_version,
        cached=True,
        budget_warning=warning,
    )


def _try_cache_write(
    cache: ResponseCache | None,
    cache_key: str | None,
    entry: CachedAnswer,
    *,
    ttl_seconds: int,
    can_cache: bool,
) -> bool:
    """Write `entry` to `cache` if eligible; return `True` if a cache error occurred."""
    if not can_cache or cache is None or cache_key is None:
        return False
    try:
        cache.set(cache_key, entry, ttl_seconds=ttl_seconds)
    except (sqlite3.Error, OSError) as error:
        _LOGGER.warning("cache.error", error_type=type(error).__name__)
        return True
    return False


def answer_question(
    question: str,
    role: Role,
    *,
    embedder: Embedder | None = None,
    store: VectorStore | None = None,
    retriever: HybridRetriever | None = None,
    llm: LLMClient,
    top_k: int,
    min_score: float,
    reranker_min_score: float = 0.50,
    budget_spent_usd: float,
    budget_limit_usd: float,
    budget_warn_threshold_ratio: float = 0.80,
    as_of_date: date | None = None,
    cache: ResponseCache | None = None,
    cache_key: str | None = None,
    cache_ttl_seconds: int = 86400,
    cache_degraded: bool = False,
    max_query_chars: int = 2000,
) -> AnswerResult:
    """Answer `question` for `role` using guardrails, cache, RBAC retrieval, and citations."""
    has_retriever = retriever is not None
    has_any_pair = embedder is not None or store is not None
    has_full_pair = embedder is not None and store is not None
    if has_retriever == has_any_pair or (has_any_pair and not has_full_pair):
        raise ValueError("pass either `retriever` or both `embedder` and `store`")

    cleaned = validate_query(question, max_chars=max_query_chars)
    cache_failed = cache_degraded

    if cache is not None and cache_key is not None and not cache_failed:
        t_cache = time.perf_counter()
        try:
            cached_hit = cache.get(cache_key)
        except (sqlite3.Error, OSError) as error:
            _LOGGER.warning("cache.error", error_type=type(error).__name__)
            cache_failed = True
            cached_hit = None
        if cached_hit is not None:
            return build_cached_answer_result(
                cached_hit,
                role=role,
                budget_spent_usd=budget_spent_usd,
                budget_limit_usd=budget_limit_usd,
                budget_warn_threshold_ratio=budget_warn_threshold_ratio,
                duration_ms=(time.perf_counter() - t_cache) * 1000.0,
            )

    t0 = time.perf_counter()
    if retriever is not None:
        retrieval = retriever.retrieve(cleaned, role, top_k=top_k)
    else:
        assert embedder is not None and store is not None
        hits = tuple(store.search(embedder.embed_query(cleaned), role, top_k))
        retrieval = RetrievalResult(
            hits=hits,
            evidence_score=max((hit.score for hit in hits), default=0.0),
            language=detect_language(cleaned),
            mode="dense",
        )
    return answer_from_retrieval(
        cleaned,
        role,
        retrieval,
        retrieval_ms=(time.perf_counter() - t0) * 1000.0,
        llm=llm,
        min_score=min_score,
        reranker_min_score=reranker_min_score,
        budget_spent_usd=budget_spent_usd,
        budget_limit_usd=budget_limit_usd,
        budget_warn_threshold_ratio=budget_warn_threshold_ratio,
        as_of_date=as_of_date,
        cache=cache,
        cache_key=cache_key,
        cache_ttl_seconds=cache_ttl_seconds,
        cache_failed=cache_failed,
    )


def answer_from_retrieval(
    question: str,
    role: Role,
    retrieval: RetrievalResult,
    *,
    retrieval_ms: float,
    llm: LLMClient,
    min_score: float,
    reranker_min_score: float,
    budget_spent_usd: float,
    budget_limit_usd: float,
    budget_warn_threshold_ratio: float = 0.80,
    as_of_date: date | None = None,
    cache: ResponseCache | None = None,
    cache_key: str | None = None,
    cache_ttl_seconds: int = 86400,
    cache_failed: bool = False,
) -> AnswerResult:
    """Answer an already validated `question` from chunks that `role` can read."""
    hits = retrieval.hits
    threshold = reranker_min_score if retrieval.reranked else min_score
    degraded = retrieval.degraded or cache_failed
    can_cache = not degraded and not any(
        hit.chunk.metadata.access_level is AccessLevel.HR_CONFIDENTIAL for hit in hits
    )
    warn_limit = budget_limit_usd * budget_warn_threshold_ratio

    if not hits or retrieval.evidence_score < threshold:
        result = AnswerResult(
            answer=abstention_message(retrieval.language),
            abstained=True,
            citations=(),
            role=role,
            model=llm.model,
            usage=None,
            cost_usd=0.0,
            budget_spent_usd=budget_spent_usd,
            budget_limit_usd=budget_limit_usd,
            retrieval_ms=retrieval_ms,
            generation_ms=None,
            degraded=degraded,
            prompt_version=llm.prompt_version,
            cached=False,
            budget_warning=budget_spent_usd >= warn_limit,
            language=retrieval.language,
            retrieved_count=len(hits),
        )
    else:
        chunks = tuple(hit.chunk for hit in hits)
        scan_chunks_for_injection(chunks)
        t1 = time.perf_counter()
        response = llm.generate(question, chunks, as_of_date=as_of_date)
        generation_ms = (time.perf_counter() - t1) * 1000.0
        grounded = ground_response(response, chunks, role=role, language=retrieval.language)
        # An abstention after the call is not cached, because it can be a one-off.
        can_cache = can_cache and not grounded.abstained
        result = AnswerResult(
            answer=grounded.answer,
            abstained=grounded.abstained,
            citations=grounded.citations,
            role=role,
            model=response.model,
            usage=response.usage,
            cost_usd=response.cost_usd,
            budget_spent_usd=response.budget_spent_usd,
            budget_limit_usd=budget_limit_usd,
            retrieval_ms=retrieval_ms,
            generation_ms=generation_ms,
            degraded=degraded,
            prompt_version=llm.prompt_version,
            cached=False,
            budget_warning=response.budget_spent_usd >= warn_limit,
            language=retrieval.language,
            retrieved_count=len(chunks),
            rejected_citation_count=grounded.rejected_citation_count,
        )

    if _try_cache_write(
        cache,
        cache_key,
        CachedAnswer(
            answer=result.answer,
            abstained=result.abstained,
            citations=result.citations,
            model=result.model,
            prompt_version=result.prompt_version,
            degraded=False,
        ),
        ttl_seconds=cache_ttl_seconds,
        can_cache=can_cache,
    ):
        result = replace(result, degraded=True)
    _log_answer(result)
    return result


@dataclass(frozen=True)
class GroundedAnswer:
    """A model response after the citation rules that every system shares."""

    answer: str = field(repr=False)
    abstained: bool
    citations: tuple[Citation, ...]
    rejected_citation_count: int


def ground_response(
    response: GenerationResponse, chunks: Sequence[Chunk], *, role: Role, language: Language
) -> GroundedAnswer:
    """Return the answer, or an abstention if a citation is invalid or there is none."""
    if response.stop_reason == "refusal":
        return _abstention(language)
    if response.stop_reason != "end_turn":
        raise GenerationError(f"incomplete model response: stop_reason={response.stop_reason}")

    citations, rejected = verify_citations(response.raw_citations, chunks)
    if rejected > 0:
        _LOGGER.warning(
            "citation.rejected",
            role=role.value,
            model=response.model,
            citation_count=rejected,
        )
    if rejected > 0 or not citations:
        return _abstention(language, rejected)
    return GroundedAnswer(
        answer=response.text, abstained=False, citations=citations, rejected_citation_count=0
    )


def _abstention(language: Language, rejected: int = 0) -> GroundedAnswer:
    return GroundedAnswer(
        answer=abstention_message(language),
        abstained=True,
        citations=(),
        rejected_citation_count=rejected,
    )


def _log_answer(result: AnswerResult) -> None:
    fields: dict[str, object] = {
        "role": result.role.value,
        "model": result.model,
        "prompt_version": result.prompt_version,
        "retrieved_count": result.retrieved_count,
        "abstained": result.abstained,
        "degraded": result.degraded,
        "cached": False,
        "budget_warning": result.budget_warning,
        "duration_ms": (
            result.retrieval_ms if result.generation_ms is None else result.generation_ms
        ),
    }
    if result.usage is not None:
        fields["input_tokens"] = result.usage.input_tokens
        fields["output_tokens"] = result.usage.output_tokens
        fields["cost_usd"] = result.cost_usd
    if not result.abstained:
        fields["citation_count"] = len(result.citations)
    _LOGGER.info("ask.abstained" if result.abstained else "ask.completed", **fields)
