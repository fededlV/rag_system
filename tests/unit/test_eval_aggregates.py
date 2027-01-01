"""Aggregates of one run against hand calculations (S7.2)."""

import dataclasses
from typing import Any

import pytest

from rag_system.evaluation.aggregates import (
    JudgeMean,
    Latency,
    Ratio,
    RoleTokens,
    RunMetrics,
    mean_absolute_difference,
    summarize_run,
)
from rag_system.evaluation.comparison import RunData
from rag_system.observability.store import CaseResult, JudgeScore, PaidCall, StoredRun
from tests.unit.test_eval_comparison import BASELINE
from tests.unit.test_evaluation_store import IDENTITY

approx: Any = pytest.approx


def case(case_id: str, **changes: Any) -> CaseResult:
    values: dict[str, Any] = {
        "position": 0,
        "language": "es",
        "role": "viewer",
        "category": "single_doc",
        "expected_behavior": "answer",
        "abstained": False,
        "supplied_count": 5,
        "citation_count": 2,
        "valid_citation_count": 2,
        "recall": 1.0,
        "precision": 0.2,
        "hit_rate": 1.0,
        "mrr": 1.0,
        "ndcg": 1.0,
        "retrieval_ms": 10.0,
        "generation_ms": 100.0,
        **changes,
    }
    return CaseResult(case_id=case_id, **values)


NO_METRICS = dict.fromkeys(("recall", "precision", "hit_rate", "mrr", "ndcg"))
CASES = (
    case("a"),
    case("b", language="en", recall=0.5, mrr=0.5, retrieval_ms=20.0, generation_ms=300.0),
    # A false abstention, whose citations were rejected.
    case("c", abstained=True, citation_count=0, valid_citation_count=0, rejected_citation_count=3),
    case(
        "d",
        language="en",
        role="hr",
        abstained=None,
        error_type="GenerationError",
        recall=0.0,
        citation_count=0,
        valid_citation_count=0,
        generation_ms=None,
    ),
    case(
        "e",
        role="hr",
        expected_behavior="abstain",
        abstained=True,
        citation_count=0,
        valid_citation_count=0,
        generation_ms=None,
        **NO_METRICS,
    ),
    case("f", language="en", role="hr", expected_behavior="abstain", **NO_METRICS),
)


def call(case_id: str, role: str, cost: float, kind: str = "generation") -> PaidCall:
    return PaidCall(kind, "haiku", case_id, role, "settled", cost, False, 1, 2, 30, 40)


CALLS = (
    call("a", "viewer", 0.010),
    call("a", "viewer", 0.5, "judge"),
    call("b", "viewer", 0.002),
    call("c", "viewer", 0.003),
    # The case was repeated after an error.
    call("d", "hr", 0.020),
    call("d", "hr", 0.001),
    call("f", "hr", 0.006),
)
SCORES = (
    JudgeScore("a", "haiku", "faithfulness", 0.9),
    JudgeScore("b", "haiku", "faithfulness", 0.7),
    JudgeScore("a", "haiku", "answer_correctness", 1.0),
    JudgeScore("b", "haiku", "answer_correctness", None, "refusal"),
    JudgeScore("c", "haiku", "answer_correctness", 0.0, source="deterministic"),
    JudgeScore("a", "sonnet", "answer_correctness", 0.6),
    JudgeScore("b", "sonnet", "answer_correctness", 0.5),
    JudgeScore("c", "sonnet", "answer_correctness", 0.0, source="deterministic"),
)
DATA = RunData(
    StoredRun("run", "2026-12-30T00:00:00+00:00", "completed", IDENTITY, None, False),
    CASES,
    SCORES,
    CALLS,
)


def metrics(**changes: Any) -> RunMetrics:
    return dataclasses.replace(summarize_run(DATA), **changes)


def test_retrieval_means_include_a_case_whose_generation_failed() -> None:
    retrieval = metrics().retrieval

    assert retrieval is not None
    assert retrieval.case_count == 4
    assert retrieval.recall == approx((1 + 0.5 + 1 + 0) / 4)
    assert retrieval.mrr == approx((1 + 0.5 + 1 + 1) / 4)
    # Spanish: 1 and 1. English: 0.5 and 0.
    assert retrieval.recall_gap == approx(0.75)
    baseline = dataclasses.replace(DATA, run=dataclasses.replace(DATA.run, identity=BASELINE))
    assert summarize_run(baseline).retrieval is None


def test_judge_means_exclude_failures_and_count_them() -> None:
    haiku = metrics().judges["haiku"]

    assert haiku["faithfulness"]["all"] == JudgeMean(approx(0.8), 2, 2)
    assert haiku["faithfulness"]["en"] == JudgeMean(0.7, 1, 1)
    # The false abstention has the score 0, and the failed metric has none.
    assert haiku["answer_correctness"]["all"] == JudgeMean(0.5, 2, 3)
    assert not haiku["answer_correctness"]["all"].complete
    assert haiku["answer_correctness"]["en"] == JudgeMean(None, 0, 1)
    assert "answer_relevancy" not in haiku
    assert metrics().correctness_when_answered["haiku"] == JudgeMean(1.0, 1, 2)
    assert metrics().correctness_when_answered["sonnet"] == JudgeMean(approx(0.55), 2, 2)


@pytest.mark.parametrize(
    ("scored", "eligible", "complete"), [(9, 10, True), (8, 9, False), (0, 0, False)]
)
def test_metric_is_complete_from_90_percent(scored: int, eligible: int, complete: bool) -> None:
    assert JudgeMean(0.5, scored, eligible).complete is complete


def test_abstention_safety_and_errors() -> None:
    result = metrics()

    assert result.correct_abstentions == Ratio(1, 2)
    assert result.false_abstentions == Ratio(1, 4)
    assert (result.valid_citations, result.rejected_citations) == (Ratio(6, 6), 3)
    assert result.errors == Ratio(1, 6)
    assert Ratio(0, 0).value is None


def test_unbilled_first_call_does_not_hide_the_cache_write() -> None:
    # The first call of `hr` was rejected at no cost, so `d` still pays the cache write.
    data = dataclasses.replace(DATA, calls=(call("e", "hr", 0.0), *CALLS))

    assert summarize_run(data).mean_generation_cost_without_first_usd == approx(0.011 / 4)


def test_estimated_first_call_does_not_hide_the_cache_write() -> None:
    # The first call of `hr` failed after it was sent. Its estimate and the real write both go.
    failed = dataclasses.replace(call("e", "hr", 0.1), estimated=True)
    data = dataclasses.replace(DATA, calls=(failed, *CALLS))

    # Without `a`, `e`, and `d`: b, c, f.
    assert summarize_run(data).mean_generation_cost_without_first_usd == approx(0.011 / 3)


def test_estimated_tokens_are_counted_apart() -> None:
    failed = dataclasses.replace(call("e", "hr", 0.1), estimated=True)
    data = dataclasses.replace(DATA, calls=(failed, *CALLS))

    # Four calls of `hr`. Only the three measured ones have tokens: 1, 2, 30, and 40 each.
    assert summarize_run(data).tokens_by_role["hr"] == RoleTokens(4, 1, 3, 6, 90, 120)


def test_estimated_costs_are_shown_apart() -> None:
    failed = tuple(
        dataclasses.replace(call("e", "hr", cost, kind), estimated=True)
        for cost, kind in ((0.1, "generation"), (0.2, "judge"))
    )
    result = summarize_run(dataclasses.replace(DATA, calls=(*failed, *CALLS)))

    # The totals keep the estimates, because they are possible spend.
    assert (result.generation_cost_usd, result.judge_cost_usd) == (approx(0.142), approx(0.7))
    assert result.estimated_generation_cost_usd == approx(0.1)
    assert result.estimated_judge_cost_usd == approx(0.2)
    assert (metrics().estimated_generation_cost_usd, metrics().estimated_judge_cost_usd) == (0, 0)


def test_latency_and_cost() -> None:
    result = metrics()

    # Generation: 100, 300, 100, 100.
    assert result.generation_latency == Latency(100.0, approx(270.0))
    # Totals: 110, 320, 110, 10, 110. The failed case has none.
    assert result.total_latency == Latency(110.0, approx(278.0))
    # The case `e` made no call, and its cost is 0.
    assert result.mean_generation_cost_usd == approx(0.042 / 6)
    # Without `a` and `d`, the first calls of each role: b, c, e, f.
    assert result.mean_generation_cost_without_first_usd == approx(0.011 / 4)
    assert result.generation_cost_usd == approx(0.042)
    assert result.judge_cost_usd == 0.5
    assert list(result.tokens_by_role) == ["viewer", "hr"]
    viewer = result.tokens_by_role["viewer"]
    assert (viewer.calls, viewer.cache_write_tokens, viewer.cache_read_tokens) == (3, 90, 120)


def test_judges_are_compared_only_over_answers_that_both_scored() -> None:
    difference, count = mean_absolute_difference(DATA, "answer_correctness", "haiku", "sonnet")

    assert (difference, count) == (approx(0.4), 1)
    assert mean_absolute_difference(DATA, "faithfulness", "haiku", "sonnet") == (None, 0)
