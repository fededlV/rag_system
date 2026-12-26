"""Unit tests for deterministic retrieval metrics and aggregation (S4.1-S4.5)."""

from __future__ import annotations

from typing import Any

import pytest

from rag_system.evaluation.dataset import Case, parse_case
from rag_system.evaluation.ir_metrics import (
    evaluate_retrieval,
    hit_rate_at_k,
    ndcg_at_k,
    precision_at_k,
    recall_at_k,
    reciprocal_rank,
)


def _case(
    case_id: str,
    *,
    language: str = "en",
    category: str = "single_doc",
    doc_ids: tuple[str, ...] = ("d1",),
) -> Case:
    abstain = category in {"rbac_denied", "no_answer"}
    raw: dict[str, Any] = {
        "id": case_id,
        "pair_id": case_id,
        "language": language,
        "question": "Question?",
        "role": "viewer",
        "category": category,
        "split": "report",
        "expected_behavior": "abstain" if abstain else "answer",
        "expected_answer": None if abstain else "Answer.",
        "evidence": []
        if category == "no_answer"
        else [{"doc_id": d, "quote": f"Quote in {d}."} for d in doc_ids],
        "as_of_date": "2026-06-01" if category == "temporal" else None,
        "note": "Searched corpus." if category == "no_answer" else None,
    }
    return parse_case(raw)


# Hand derivation for S4.1:
#   ranking = [d3, d1, d1, d5, d2], gold = {d1, d2, d4} (|gold| = 3)
#   First gold hit is d1 at position 2 -> reciprocal_rank = 1 / 2 = 0.5 for all k.
#   Discounts: 1/log2(2)=1.0, 1/log2(3)=0.63092975, 1/log2(4)=0.5, 1/log2(6)=0.38685281.
#   IDCG(1)=1.0; IDCG(3)=IDCG(5)=IDCG(10)=1 + 0.63092975 + 0.5 = 2.13092975.
#   k=1: top=[d3] -> recall=0, prec=0/1=0, hit=0, dcg=0 -> ndcg=0.
#   k=3: top=[d3, d1, d1] -> distinct={d1} -> recall=1/3=0.3333, prec=2/3=0.6667, hit=1,
#        dcg=0.63092975 (second d1 adds 0) -> ndcg=0.63092975/2.13092975=0.2961.
#   k=5: top=[d3, d1, d1, d5, d2] -> distinct={d1, d2} -> recall=2/3=0.6667, prec=3/5=0.6,
#        hit=1, dcg=0.63092975+0.38685281=1.01778256 -> ndcg=1.01778256/2.13092975=0.4776.
#   k=10: same hits, prec=3/10=0.3, recall=0.6667, hit=1, ndcg=0.4776.
@pytest.mark.parametrize(
    ("k", "exp_recall", "exp_prec", "exp_hit", "exp_rr", "exp_ndcg"),
    [
        (1, 0.0, 0.0, 0.0, 0.5, 0.0),
        (3, 0.3333, 0.6667, 1.0, 0.5, 0.2961),
        (5, 0.6667, 0.6, 1.0, 0.5, 0.4776),
        (10, 0.6667, 0.3, 1.0, 0.5, 0.4776),
    ],
)
def test_hand_derived_metrics_s4_1(
    k: int,
    exp_recall: float,
    exp_prec: float,
    exp_hit: float,
    exp_rr: float,
    exp_ndcg: float,
) -> None:
    ranking = ["d3", "d1", "d1", "d5", "d2"]
    gold = {"d1", "d2", "d4"}

    assert recall_at_k(ranking, gold, k) == pytest.approx(exp_recall, abs=1e-4)
    assert precision_at_k(ranking, gold, k) == pytest.approx(exp_prec, abs=1e-4)
    assert hit_rate_at_k(ranking, gold, k) == pytest.approx(exp_hit, abs=1e-4)
    assert reciprocal_rank(ranking, gold) == pytest.approx(exp_rr, abs=1e-4)
    assert ndcg_at_k(ranking, gold, k) == pytest.approx(exp_ndcg, abs=1e-4)


def test_perfect_empty_and_miss_rankings_s4_2() -> None:
    gold = {"d1", "d2"}
    for fn in (recall_at_k, precision_at_k, hit_rate_at_k, ndcg_at_k):
        assert fn(["d1", "d2"], gold, 2) == 1.0
        assert fn([], gold, 2) == 0.0
        assert fn(["d9", "d8"], gold, 2) == 0.0
    assert reciprocal_rank(["d1", "d2"], gold) == 1.0
    assert reciprocal_rank([], gold) == 0.0
    assert reciprocal_rank(["d9", "d8"], gold) == 0.0


def test_invalid_gold_or_k_raises_value_error_s4_3() -> None:
    for fn in (recall_at_k, precision_at_k, hit_rate_at_k, ndcg_at_k):
        with pytest.raises(ValueError):
            fn(["d1"], set(), 1)
        with pytest.raises(ValueError):
            fn(["d1"], {"d1"}, 0)
        with pytest.raises(ValueError):
            fn(["d1"], {"d1"}, -3)
    with pytest.raises(ValueError):
        reciprocal_rank(["d1"], set())


def test_evaluate_retrieval_hand_derived_aggregation_s4_4() -> None:
    # Three answer cases + two abstain cases (one with a ranking, one without) at k=2:
    # c1 (es, single_doc, gold={d1}), ranking=[d1, d2]:
    #   recall=1.0, prec=0.5, hit=1.0, rr=1.0, ndcg=1.0/1.0=1.0
    # c2 (es, multi_doc, gold={d1, d2}), ranking=[d3, d1]:
    #   recall=0.5, prec=0.5, hit=1.0, rr=0.5, ndcg=0.63092975/1.63092975=0.38685281
    # c3 (en, single_doc, gold={d1}), ranking=[d3, d4, d1]:
    #   recall=0.0, prec=0.0, hit=0.0, rr=1/3=0.33333333, ndcg=0.0
    # Overall (n=3):
    #   recall=(1+0.5+0)/3=0.5, prec=(0.5+0.5+0)/3=0.3333, hit=2/3=0.6667,
    #   mrr=(1+0.5+1/3)/3=0.6111, ndcg=(1+0.38685281+0)/3=0.4623
    # es (n=2): recall=0.75; en (n=1): recall=0.0 -> recall_gap = |0.75 - 0.0| = 0.75
    cases = [
        _case("c1", language="es", category="single_doc", doc_ids=("d1",)),
        _case("c2", language="es", category="multi_doc", doc_ids=("d1", "d2")),
        _case("c3", language="en", category="single_doc", doc_ids=("d1",)),
        _case("c4", language="es", category="rbac_denied", doc_ids=("d9",)),
        _case("c5", language="en", category="no_answer", doc_ids=()),
    ]
    rankings = {
        "c1": ["d1", "d2"],
        "c2": ["d3", "d1"],
        "c3": ["d3", "d4", "d1"],
        "c4": ["d9"],  # abstain ranking accepted and ignored
    }
    result = evaluate_retrieval(cases, rankings, k=2)

    assert result.overall.count == 3
    assert result.overall.recall == pytest.approx(0.5, abs=1e-4)
    assert result.overall.precision == pytest.approx(0.3333, abs=1e-4)
    assert result.overall.hit_rate == pytest.approx(0.6667, abs=1e-4)
    assert result.overall.mrr == pytest.approx(0.6111, abs=1e-4)
    assert result.overall.ndcg == pytest.approx(0.4623, abs=1e-4)
    assert set(result.by_language) == {"es", "en"}
    es = result.by_language["es"]
    assert es.count == 2
    assert es.recall == pytest.approx(0.75, abs=1e-4)
    assert es.precision == pytest.approx(0.5, abs=1e-4)
    assert es.hit_rate == pytest.approx(1.0, abs=1e-4)
    assert es.mrr == pytest.approx(0.75, abs=1e-4)
    assert es.ndcg == pytest.approx(0.6934, abs=1e-4)

    en = result.by_language["en"]
    assert en.count == 1
    assert en.recall == pytest.approx(0.0, abs=1e-4)
    assert en.precision == pytest.approx(0.0, abs=1e-4)
    assert en.hit_rate == pytest.approx(0.0, abs=1e-4)
    assert en.mrr == pytest.approx(0.3333, abs=1e-4)
    assert en.ndcg == pytest.approx(0.0, abs=1e-4)
    assert result.recall_gap == pytest.approx(0.75, abs=1e-4)

    assert set(result.by_category) == {"single_doc", "multi_doc"}
    single = result.by_category["single_doc"]
    assert single.count == 2
    assert single.recall == pytest.approx(0.5, abs=1e-4)
    assert single.precision == pytest.approx(0.25, abs=1e-4)
    assert single.hit_rate == pytest.approx(0.5, abs=1e-4)
    assert single.mrr == pytest.approx(0.6667, abs=1e-4)
    assert single.ndcg == pytest.approx(0.5, abs=1e-4)

    multi = result.by_category["multi_doc"]
    assert multi.count == 1
    assert multi.recall == pytest.approx(0.5, abs=1e-4)
    assert multi.precision == pytest.approx(0.5, abs=1e-4)
    assert multi.hit_rate == pytest.approx(1.0, abs=1e-4)
    assert multi.mrr == pytest.approx(0.5, abs=1e-4)
    assert multi.ndcg == pytest.approx(0.3869, abs=1e-4)


def test_language_with_only_abstain_cases_is_absent_and_gap_is_none() -> None:
    cases = [
        _case("es-ans", language="es", category="single_doc", doc_ids=("d1",)),
        _case("en-abs", language="en", category="no_answer", doc_ids=()),
    ]
    result = evaluate_retrieval(cases, {"es-ans": ["d1"]}, k=5)

    assert set(result.by_language) == {"es"}
    assert "en" not in result.by_language
    assert result.recall_gap is None


def test_evaluate_retrieval_invalid_inputs_s4_5() -> None:
    c1 = _case("c1", language="es", doc_ids=("d1",))
    c2 = _case("c2", language="en", doc_ids=("d2",))
    abstain_only = [_case("a1", language="en", category="no_answer", doc_ids=())]

    with pytest.raises(ValueError, match="c2"):
        evaluate_retrieval([c1, c2], {"c1": ["d1"]}, k=5)
    with pytest.raises(ValueError, match="ghost-id"):
        evaluate_retrieval([c1], {"c1": ["d1"], "ghost-id": ["d1"]}, k=5)
    with pytest.raises(ValueError, match="c1"):
        evaluate_retrieval([c1, c1], {"c1": ["d1"]}, k=5)
    with pytest.raises(ValueError):
        evaluate_retrieval(abstain_only, {}, k=5)
    with pytest.raises(ValueError):
        evaluate_retrieval([c1], {"c1": ["d1"]}, k=0)
