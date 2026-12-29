"""Hybrid retrieval orchestration (dense + BM25 + RRF + optional reranker) (S7.1)."""

from __future__ import annotations

from collections.abc import Sequence

from rag_system.domain.errors import RerankerError
from rag_system.domain.models import RetrievalMode, RetrievalResult, Role, ScoredChunk
from rag_system.domain.ports import Embedder, Reranker, VectorStore
from rag_system.observability.telemetry import get_logger
from rag_system.retrieval.model_files import ModelFilesError
from rag_system.retrieval.query_processor import process_query

_LOGGER = get_logger("rag_system.retrieval.hybrid")


def _dense_evidence(hits: Sequence[ScoredChunk]) -> float:
    scores = [hit.dense_score for hit in hits if hit.dense_score is not None]
    return max(scores) if scores else 0.0


class HybridRetriever:
    """Orchestrates query processing, dense/hybrid Qdrant search, and optional reranking."""

    def __init__(
        self,
        embedder: Embedder,
        store: VectorStore,
        *,
        mode: RetrievalMode = "hybrid",
        rrf_k: int = 60,
        prefetch_limit: int = 20,
        reranker: Reranker | None = None,
        reranker_candidates: int = 15,
        reranker_timeout_seconds: float = 2.0,
        force_degraded: bool = False,
    ) -> None:
        if mode == "dense" and reranker is not None:
            raise ValueError("reranker cannot be used with dense retrieval mode")
        self._embedder = embedder
        self._store = store
        self._mode = mode
        self._rrf_k = rrf_k
        self._prefetch_limit = prefetch_limit
        self._reranker = reranker
        self._reranker_candidates = reranker_candidates
        self._reranker_timeout_seconds = reranker_timeout_seconds
        self._force_degraded = force_degraded

    def retrieve(self, question: str, role: Role, *, top_k: int) -> RetrievalResult:
        """Retrieve ranked chunks for `question` under `role` and compute `evidence_score`."""
        processed = process_query(question)
        dense_vector = self._embedder.embed_query(processed.dense_query)

        if self._mode == "dense":
            hits = tuple(self._store.search(dense_vector, role, top_k))
            evidence = max((hit.score for hit in hits), default=0.0)
            return RetrievalResult(
                hits=hits,
                evidence_score=evidence,
                language=processed.language,
                mode="dense",
                degraded=False,
                reranked=False,
            )

        candidate_limit = (
            max(top_k, self._reranker_candidates) if self._reranker is not None else top_k
        )
        eff_prefetch = max(self._prefetch_limit, candidate_limit)
        hits = tuple(
            self._store.search_hybrid(
                dense_vector,
                processed.sparse_query,
                role,
                candidate_limit,
                rrf_k=self._rrf_k,
                prefetch_limit=eff_prefetch,
            )
        )

        if self._reranker is None or not hits:
            top_hits = hits[:top_k]
            return RetrievalResult(
                hits=top_hits,
                evidence_score=_dense_evidence(top_hits),
                language=processed.language,
                mode="hybrid",
                degraded=self._force_degraded,
                reranked=False,
            )

        try:
            reranked = tuple(
                self._reranker.rerank(
                    question,
                    [hit.chunk for hit in hits],
                    top_k=top_k,
                    timeout_seconds=self._reranker_timeout_seconds,
                )
            )
        except (RerankerError, ModelFilesError) as error:
            _LOGGER.warning(
                "retrieval.reranker_degraded",
                role=role.value,
                mode="hybrid",
                error_type=type(error).__name__,
                degraded=True,
                expanded_term_count=len(processed.expanded_terms),
            )
            fallback = hits[:top_k]
            return RetrievalResult(
                hits=fallback,
                evidence_score=_dense_evidence(fallback),
                language=processed.language,
                mode="hybrid",
                degraded=True,
                reranked=False,
            )

        evidence = max((hit.score for hit in reranked), default=0.0)
        return RetrievalResult(
            hits=reranked,
            evidence_score=evidence,
            language=processed.language,
            mode="hybrid",
            degraded=False,
            reranked=True,
        )
