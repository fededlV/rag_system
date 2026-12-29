"""HybridRetriever orchestration and graceful degradation tests (S7.1)."""

from __future__ import annotations

import pytest

from rag_system.domain.errors import RerankerError
from rag_system.domain.models import Role
from rag_system.retrieval.hybrid import HybridRetriever
from rag_system.retrieval.model_files import ModelFilesError
from tests.fakes import FakeEmbedder, FakeReranker, MemoryStore, make_chunk, unit_vector


def _populated_store() -> tuple[MemoryStore, list[object]]:
    store = MemoryStore()
    c1 = make_chunk("products/Carllm.md", 0, "Carllm pricing")
    c2 = make_chunk("company/overview.md", 0, "Company overview")
    store.add([c1, c2], [unit_vector(0), unit_vector(1)])
    store.scores[c1.chunk_id] = 0.032
    store.scores[c2.chunk_id] = 0.025
    store.dense_scores[c1.chunk_id] = 0.89
    store.dense_scores[c2.chunk_id] = 0.82
    return store, [c1, c2]


def test_dense_mode_rejects_reranker_and_uses_dense_score() -> None:
    store, _ = _populated_store()
    with pytest.raises(ValueError, match="dense"):
        HybridRetriever(FakeEmbedder(), store, mode="dense", reranker=FakeReranker())

    retriever = HybridRetriever(FakeEmbedder(), store, mode="dense")
    result = retriever.retrieve("What is the price of Carllm?", Role.VIEWER, top_k=2)
    assert result.mode == "dense"
    assert result.language == "en"
    assert result.degraded is False
    assert result.reranked is False
    assert result.evidence_score == pytest.approx(0.032)
    assert store.hybrid_calls == []


def test_hybrid_mode_expands_spanish_and_uses_dense_score_not_rrf() -> None:
    store, _ = _populated_store()
    retriever = HybridRetriever(FakeEmbedder(), store, mode="hybrid", rrf_k=60, prefetch_limit=20)

    result = retriever.retrieve("¿Cuánto cuesta Carllm?", Role.VIEWER, top_k=25)

    assert result.mode == "hybrid"
    assert result.language == "es"
    assert result.degraded is False
    assert result.reranked is False
    # Evidence score is dense cosine (0.89), NOT the RRF rank score (0.032).
    assert result.evidence_score == pytest.approx(0.89)
    [(sparse_query, role, limit, rrf_k, prefetch)] = store.hybrid_calls
    assert "price cost" in sparse_query
    assert (role, limit, rrf_k, prefetch) == (Role.VIEWER, 25, 60, 25)


def test_hybrid_with_reranker_uses_reranker_score_and_order() -> None:
    store, chunks = _populated_store()
    c1, c2 = chunks[0], chunks[1]
    reranker = FakeReranker(scores={c1.chunk_id: 0.40, c2.chunk_id: 0.92})  # type: ignore[attr-defined]
    retriever = HybridRetriever(
        FakeEmbedder(),
        store,
        mode="hybrid",
        rrf_k=60,
        prefetch_limit=20,
        reranker=reranker,
        reranker_candidates=15,
        reranker_timeout_seconds=1.5,
    )

    result = retriever.retrieve("Carllm pricing", Role.VIEWER, top_k=1)

    assert result.reranked is True
    assert result.degraded is False
    assert result.evidence_score == pytest.approx(0.92)
    assert [hit.chunk for hit in result.hits] == [c2]
    assert store.hybrid_calls[0][2] == 15


@pytest.mark.parametrize("error", [RerankerError("reranker timed out"), ModelFilesError("missing")])
def test_reranker_failure_degrades_gracefully_to_rrf_with_dense_evidence_score(
    error: Exception, capsys: pytest.CaptureFixture[str]
) -> None:
    import json

    from rag_system.observability.telemetry import configure_logging

    configure_logging("DEBUG")
    store, chunks = _populated_store()
    c1 = chunks[0]
    reranker = FakeReranker(rerank_error=error)
    retriever = HybridRetriever(
        FakeEmbedder(), store, mode="hybrid", rrf_k=60, prefetch_limit=20, reranker=reranker
    )

    sentinel = "sentinel-3f9a1c"
    result = retriever.retrieve(f"¿Cuál es el salario {sentinel}?", Role.VIEWER, top_k=1)

    assert result.degraded is True
    assert result.reranked is False
    assert [hit.chunk for hit in result.hits] == [c1]
    assert result.evidence_score == pytest.approx(0.89)

    err = capsys.readouterr().err
    records = [json.loads(line) for line in err.splitlines() if line.strip()]
    degraded_events = [r for r in records if r.get("event") == "retrieval.reranker_degraded"]
    assert len(degraded_events) == 1
    assert degraded_events[0]["level"] == "WARNING"
    assert sentinel not in err
    assert "salary" not in err


def test_force_degraded_propagates_when_reranker_load_failed_earlier() -> None:
    store, _ = _populated_store()
    retriever = HybridRetriever(FakeEmbedder(), store, mode="hybrid", force_degraded=True)
    result = retriever.retrieve("Carllm pricing", Role.VIEWER, top_k=1)
    assert result.degraded is True
    assert result.reranked is False
    assert result.evidence_score == pytest.approx(0.89)
