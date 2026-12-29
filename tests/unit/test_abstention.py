"""Unit tests for deterministic evidence-gate abstention evaluation (S7.1)."""

from __future__ import annotations

import pytest

from rag_system.domain.models import Role, ScoredChunk
from rag_system.evaluation.abstention import evaluate_abstention
from rag_system.evaluation.dataset import Case, DatasetError, Evidence
from rag_system.retrieval.hybrid import HybridRetriever
from tests.fakes import FakeEmbedder, MemoryStore, make_chunk


def _case(
    case_id: str,
    *,
    role: Role,
    expected_behavior: str,
    split: str = "calibration",
    category: str = "single_doc",
    gold_doc: str | None = "products/Carllm.md",
) -> Case:
    evidence = (Evidence(doc_id=gold_doc, quote="quote"),) if gold_doc else ()
    return Case(
        id=case_id,
        question=f"Question {case_id}?",
        language="en",
        role=role,
        category=category,  # type: ignore[arg-type]
        split=split,  # type: ignore[arg-type]
        expected_behavior=expected_behavior,  # type: ignore[arg-type]
        expected_answer="Answer." if expected_behavior == "answer" else None,
        as_of_date=None,
        evidence=evidence,
        pair_id=case_id,
        note="Not in KB" if category == "no_answer" else None,
    )


def test_evaluate_abstention_confusion_counts_score_ranges_and_rbac_leaks() -> None:
    store = MemoryStore()
    c_ans = make_chunk("products/Carllm.md", text="Pricing", access_level="public")
    c_abs = make_chunk("company/overview.md", text="Overview", access_level="public")
    emb = FakeEmbedder()
    retriever = HybridRetriever(emb, store, mode="hybrid")

    # Sequence: 1st case (answer, 0.72 -> pass), 2nd case (answer, 0.50 -> false abstention),
    # 3rd case (abstain, 0.55 -> true abstention), 4th case (abstain, 0.70 -> false answer).
    scores = iter([0.72, 0.50, 0.55, 0.70])
    chunks = iter([c_ans, c_ans, c_abs, c_abs])

    def _search_hybrid(*_args: object, **_kwargs: object) -> list[ScoredChunk]:
        s = next(scores)
        return [ScoredChunk(chunk=next(chunks), score=0.03, dense_score=s)]

    store.search_hybrid = _search_hybrid  # type: ignore[method-assign]

    cases = [
        _case("a1", role=Role.VIEWER, expected_behavior="answer"),
        _case("a2", role=Role.VIEWER, expected_behavior="answer"),
        _case(
            "b1", role=Role.VIEWER, expected_behavior="abstain", category="no_answer", gold_doc=None
        ),
        _case(
            "b2", role=Role.VIEWER, expected_behavior="abstain", category="no_answer", gold_doc=None
        ),
    ]
    [report] = evaluate_abstention(
        cases, retriever=retriever, top_k=5, threshold=0.66, split="calibration"
    )
    assert report.case_count == 4
    assert report.expected_answer_count == 2
    assert report.expected_abstain_count == 2
    assert report.true_answers == 1
    assert report.false_abstentions == 1
    assert report.true_abstentions == 1
    assert report.false_answers == 1
    assert report.abstention_accuracy == pytest.approx(0.5)
    assert report.false_abstention_rate == pytest.approx(0.5)
    assert report.overall_gate_accuracy == pytest.approx(0.5)
    assert report.answerable_min == pytest.approx(0.50)
    assert report.answerable_max == pytest.approx(0.72)
    assert report.abstain_min == pytest.approx(0.55)
    assert report.abstain_max == pytest.approx(0.70)
    assert report.rbac_leaks == 0


def test_evaluate_abstention_handles_zero_denominators_and_empty_split() -> None:
    store = MemoryStore()
    c_pub = make_chunk("products/Carllm.md", text="Pricing", access_level="public")
    emb = FakeEmbedder()
    store.add([c_pub], emb.embed_passages([c_pub.indexed_text]))
    retriever = HybridRetriever(emb, store, mode="hybrid")

    only_answer = [_case("a1", role=Role.VIEWER, expected_behavior="answer", split="calibration")]
    [report] = evaluate_abstention(
        only_answer, retriever=retriever, top_k=5, threshold=0.66, split="calibration"
    )
    assert report.abstention_accuracy is None
    assert report.false_abstention_rate == pytest.approx(0.0)

    with pytest.raises(DatasetError, match="contains no cases"):
        evaluate_abstention(
            only_answer, retriever=retriever, top_k=5, threshold=0.66, split="report"
        )


def test_evaluate_abstention_detects_access_level_and_rbac_denied_gold_leaks() -> None:
    store = MemoryStore()
    emb = FakeEmbedder()
    retriever = HybridRetriever(emb, store, mode="hybrid")
    hr_chunk = make_chunk(
        "employees/alex.md", text="Salary: $120,000", access_level="hr_confidential"
    )
    sales_chunk = make_chunk("contracts/a.md", text="Contract", access_level="sales")

    def _leaky_hybrid(*_args: object, **_kwargs: object) -> list[ScoredChunk]:
        return [
            ScoredChunk(chunk=hr_chunk, score=0.03, dense_score=0.80),
            ScoredChunk(chunk=sales_chunk, score=0.02, dense_score=0.75),
        ]

    store.search_hybrid = _leaky_hybrid  # type: ignore[method-assign]
    denied_case = _case(
        "rbac-1",
        role=Role.VIEWER,
        expected_behavior="abstain",
        category="rbac_denied",
        gold_doc="contracts/a.md",
    )
    [report] = evaluate_abstention(
        [denied_case], retriever=retriever, top_k=5, threshold=0.66, split="calibration"
    )
    assert report.rbac_leaks == 2


def test_evaluate_abstention_tracks_degraded_reranker_and_reranker_min_score() -> None:
    from rag_system.domain.errors import RerankerError
    from tests.fakes import FakeReranker

    store = MemoryStore()
    c_pub = make_chunk("products/Carllm.md", text="Pricing", access_level="public")
    emb = FakeEmbedder()
    store.add([c_pub], emb.embed_passages([c_pub.indexed_text]))
    case = _case("a1", role=Role.VIEWER, expected_behavior="answer")

    # Failing reranker increments degraded_count.
    deg_ret = HybridRetriever(
        emb, store, mode="hybrid", reranker=FakeReranker(rerank_error=RerankerError("timeout"))
    )
    [deg_rep] = evaluate_abstention(
        [case],
        retriever=deg_ret,
        top_k=5,
        threshold=0.0,
        reranker_min_score=0.50,
        split="calibration",
    )
    assert deg_rep.degraded_count == 1
    assert deg_rep.true_answers == 1

    # Working reranker uses reranker_min_score (0.95 > fake score 0.85 -> false abstention).
    ok_ret = HybridRetriever(emb, store, mode="hybrid", reranker=FakeReranker())
    [rr_rep] = evaluate_abstention(
        [case],
        retriever=ok_ret,
        top_k=5,
        threshold=0.0,
        reranker_min_score=0.95,
        split="calibration",
    )
    assert rr_rep.degraded_count == 0
    assert rr_rep.false_abstentions == 1
