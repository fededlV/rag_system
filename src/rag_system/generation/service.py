"""Grounded answering service with RBAC retrieval, guardrails, cache, and citation check."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Sequence
from datetime import date

from rag_system.domain.errors import GenerationError
from rag_system.domain.models import (
    AccessLevel,
    AnswerResult,
    CachedAnswer,
    Chunk,
    Citation,
    RawCitation,
    Role,
)
from rag_system.domain.ports import Embedder, LLMClient, ResponseCache, VectorStore
from rag_system.generation.prompts import abstention_message, chunk_blocks, detect_language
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
    prompt_version = llm.prompt_version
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
        language = retrieval.language
        hits = retrieval.hits
        evidence_score = retrieval.evidence_score
        threshold = reranker_min_score if retrieval.reranked else min_score
        degraded = retrieval.degraded or cache_failed
    else:
        assert embedder is not None and store is not None
        language = detect_language(cleaned)
        query_vector = embedder.embed_query(cleaned)
        hits = tuple(store.search(query_vector, role, top_k))
        evidence_score = max((hit.score for hit in hits), default=0.0)
        threshold = min_score
        degraded = cache_failed
    retrieval_ms = (time.perf_counter() - t0) * 1000.0

    has_confidential = any(
        hit.chunk.metadata.access_level is AccessLevel.HR_CONFIDENTIAL for hit in hits
    )
    warn_limit = budget_limit_usd * budget_warn_threshold_ratio

    if not hits or evidence_score < threshold:
        abstention_text = abstention_message(language)
        if _try_cache_write(
            cache,
            cache_key,
            CachedAnswer(
                answer=abstention_text,
                abstained=True,
                citations=(),
                model=llm.model,
                prompt_version=prompt_version,
                degraded=False,
            ),
            ttl_seconds=cache_ttl_seconds,
            can_cache=(not degraded and not cache_failed and not has_confidential),
        ):
            degraded = True
        warning = budget_spent_usd >= warn_limit
        _LOGGER.info(
            "ask.abstained",
            role=role.value,
            model=llm.model,
            prompt_version=prompt_version,
            retrieved_count=len(hits),
            abstained=True,
            degraded=degraded,
            cached=False,
            budget_warning=warning,
            duration_ms=retrieval_ms,
        )
        return AnswerResult(
            answer=abstention_text,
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
            prompt_version=prompt_version,
            cached=False,
            budget_warning=warning,
        )

    chunks = tuple(hit.chunk for hit in hits)
    scan_chunks_for_injection(chunks)
    t1 = time.perf_counter()
    response = llm.generate(cleaned, chunks, as_of_date=as_of_date)
    generation_ms = (time.perf_counter() - t1) * 1000.0
    post_warning = response.budget_spent_usd >= warn_limit

    if response.stop_reason == "refusal":
        _LOGGER.info(
            "ask.abstained",
            role=role.value,
            model=response.model,
            prompt_version=prompt_version,
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
            cost_usd=response.cost_usd,
            retrieved_count=len(chunks),
            abstained=True,
            degraded=degraded,
            cached=False,
            budget_warning=post_warning,
            duration_ms=generation_ms,
        )
        return AnswerResult(
            answer=abstention_message(language),
            abstained=True,
            citations=(),
            role=role,
            model=response.model,
            usage=response.usage,
            cost_usd=response.cost_usd,
            budget_spent_usd=response.budget_spent_usd,
            budget_limit_usd=budget_limit_usd,
            retrieval_ms=retrieval_ms,
            generation_ms=generation_ms,
            degraded=degraded,
            prompt_version=prompt_version,
            cached=False,
            budget_warning=post_warning,
        )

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
        _LOGGER.info(
            "ask.abstained",
            role=role.value,
            model=response.model,
            prompt_version=prompt_version,
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
            cost_usd=response.cost_usd,
            retrieved_count=len(chunks),
            abstained=True,
            degraded=degraded,
            cached=False,
            budget_warning=post_warning,
            duration_ms=generation_ms,
        )
        return AnswerResult(
            answer=abstention_message(language),
            abstained=True,
            citations=(),
            role=role,
            model=response.model,
            usage=response.usage,
            cost_usd=response.cost_usd,
            budget_spent_usd=response.budget_spent_usd,
            budget_limit_usd=budget_limit_usd,
            retrieval_ms=retrieval_ms,
            generation_ms=generation_ms,
            degraded=degraded,
            prompt_version=prompt_version,
            cached=False,
            budget_warning=post_warning,
        )

    if _try_cache_write(
        cache,
        cache_key,
        CachedAnswer(
            answer=response.text,
            abstained=False,
            citations=citations,
            model=response.model,
            prompt_version=prompt_version,
            degraded=False,
        ),
        ttl_seconds=cache_ttl_seconds,
        can_cache=(not degraded and not cache_failed and not has_confidential),
    ):
        degraded = True

    _LOGGER.info(
        "ask.completed",
        role=role.value,
        model=response.model,
        prompt_version=prompt_version,
        input_tokens=response.usage.input_tokens,
        output_tokens=response.usage.output_tokens,
        cost_usd=response.cost_usd,
        citation_count=len(citations),
        retrieved_count=len(chunks),
        abstained=False,
        degraded=degraded,
        cached=False,
        budget_warning=post_warning,
        duration_ms=generation_ms,
    )
    return AnswerResult(
        answer=response.text,
        abstained=False,
        citations=citations,
        role=role,
        model=response.model,
        usage=response.usage,
        cost_usd=response.cost_usd,
        budget_spent_usd=response.budget_spent_usd,
        budget_limit_usd=budget_limit_usd,
        retrieval_ms=retrieval_ms,
        generation_ms=generation_ms,
        degraded=degraded,
        prompt_version=prompt_version,
        cached=False,
        budget_warning=post_warning,
    )
