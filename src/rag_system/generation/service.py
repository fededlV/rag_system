"""Grounded answering service with RBAC retrieval, evidence gate, and citation check (S6.1-S6.4)."""

from __future__ import annotations

import time
from collections.abc import Sequence
from datetime import date

from rag_system.domain.errors import GenerationError
from rag_system.domain.models import AnswerResult, Chunk, Citation, RawCitation, Role
from rag_system.domain.ports import Embedder, LLMClient, VectorStore
from rag_system.generation.prompts import abstention_message, chunk_blocks, detect_language
from rag_system.observability.telemetry import get_logger
from rag_system.retrieval.hybrid import HybridRetriever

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
    as_of_date: date | None = None,
) -> AnswerResult:
    """Answer `question` for `role` using role-filtered retrieval and verified citations."""
    has_retriever = retriever is not None
    has_any_pair = embedder is not None or store is not None
    has_full_pair = embedder is not None and store is not None
    if has_retriever == has_any_pair or (has_any_pair and not has_full_pair):
        raise ValueError("pass either `retriever` or both `embedder` and `store`")

    t0 = time.perf_counter()
    if retriever is not None:
        retrieval = retriever.retrieve(question, role, top_k=top_k)
        language = retrieval.language
        hits = retrieval.hits
        evidence_score = retrieval.evidence_score
        threshold = reranker_min_score if retrieval.reranked else min_score
        degraded = retrieval.degraded
    else:
        assert embedder is not None and store is not None
        language = detect_language(question)
        query_vector = embedder.embed_query(question)
        hits = tuple(store.search(query_vector, role, top_k))
        evidence_score = max((hit.score for hit in hits), default=0.0)
        threshold = min_score
        degraded = False
    retrieval_ms = (time.perf_counter() - t0) * 1000.0

    if not hits or evidence_score < threshold:
        _LOGGER.info(
            "ask.abstained",
            role=role.value,
            model=llm.model,
            retrieved_count=len(hits),
            abstained=True,
            degraded=degraded,
            duration_ms=retrieval_ms,
        )
        return AnswerResult(
            answer=abstention_message(language),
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
        )

    chunks = tuple(hit.chunk for hit in hits)
    t1 = time.perf_counter()
    response = llm.generate(question, chunks, as_of_date=as_of_date)
    generation_ms = (time.perf_counter() - t1) * 1000.0

    if response.stop_reason == "refusal":
        _LOGGER.info(
            "ask.abstained",
            role=role.value,
            model=response.model,
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
            cost_usd=response.cost_usd,
            retrieved_count=len(chunks),
            abstained=True,
            degraded=degraded,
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
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
            cost_usd=response.cost_usd,
            retrieved_count=len(chunks),
            abstained=True,
            degraded=degraded,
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
        )

    _LOGGER.info(
        "ask.completed",
        role=role.value,
        model=response.model,
        input_tokens=response.usage.input_tokens,
        output_tokens=response.usage.output_tokens,
        cost_usd=response.cost_usd,
        citation_count=len(citations),
        retrieved_count=len(chunks),
        abstained=False,
        degraded=degraded,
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
    )
