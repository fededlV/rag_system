"""Thresholds and the comparison between both systems (S7.2, S7.4)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from rag_system.evaluation.aggregates import JudgeMean, RunMetrics
from rag_system.evaluation.generation_metrics import (
    ANSWER_CORRECTNESS,
    ANSWER_RELEVANCY,
    FAITHFULNESS,
)

type ThresholdResult = Literal["PASS", "MISS", "INCOMPLETE", "informational"]


@dataclass(frozen=True)
class Threshold:
    """A target. Only a blocking one decides the exit code."""

    name: str
    rule: str
    blocking: bool
    value: float | None
    result: ThresholdResult
    final_judge_value: float | None = None


@dataclass(frozen=True)
class ComparisonRow:
    """One metric of both systems. `better` depends only on the two numbers."""

    metric: str
    rag: float | None
    baseline: float | None
    better: Literal["rag", "baseline", "tie", "n/a", "INCOMPLETE"]


def evaluate_thresholds(
    rag: RunMetrics,
    *,
    split: str,
    routine_judge: str | None,
    final_rag: RunMetrics | None = None,
    final_judge: str | None = None,
) -> tuple[Threshold, ...]:
    """Check the main RAG run. The goals are only informative on `calibration`."""
    retrieval = rag.retrieval
    faithfulness = judge_mean(rag, routine_judge, FAITHFULNESS)
    final = judge_mean(final_rag, final_judge, FAITHFULNESS) if final_rag is not None else None

    def goal(
        name: str,
        rule: str,
        value: float | None,
        reached: Callable[[float], bool],
        *,
        final_judge_value: float | None = None,
    ) -> Threshold:
        result: ThresholdResult = _check(value, reached)
        if split == "calibration":
            result = "informational"
        return Threshold(name, rule, False, value, result, final_judge_value)

    unauthorized = float(rag.unauthorized_count) if rag.case_count else None
    citations = rag.valid_citations.value
    return (
        Threshold(
            "unauthorized_chunks", "= 0", True, unauthorized, _check(unauthorized, lambda v: v == 0)
        ),
        Threshold(
            "citation_validity", "= 100%", True, citations, _check(citations, lambda v: v == 1)
        ),
        goal(
            "recall_at_5",
            ">= 0.85",
            retrieval.recall if retrieval is not None else None,
            lambda v: v >= 0.85,
        ),
        goal(
            "recall_gap",
            "<= 0.10",
            retrieval.recall_gap if retrieval is not None else None,
            # Two means that differ in 0.10 can have a difference of 0.1000000001.
            lambda v: v <= 0.10 + 1e-9,
        ),
        goal("correct_abstention", ">= 0.90", rag.correct_abstentions.value, lambda v: v >= 0.90),
        goal(
            "faithfulness",
            ">= 0.85",
            faithfulness.mean if faithfulness is not None and faithfulness.complete else None,
            lambda v: v >= 0.85,
            final_judge_value=final.mean if final is not None and final.complete else None,
        ),
    )


def compare(
    rag: RunMetrics, baseline: RunMetrics, *, judge: str | None
) -> tuple[ComparisonRow, ...]:
    """Name the better system for each metric, without an overall winner."""

    def row(
        metric: str, left: float | None, right: float | None, *, higher_is_better: bool
    ) -> ComparisonRow:
        if left is None or right is None:
            return ComparisonRow(metric, left, right, "n/a")
        if left == right:
            return ComparisonRow(metric, left, right, "tie")
        better = "rag" if (left > right) == higher_is_better else "baseline"
        return ComparisonRow(metric, left, right, better)  # type: ignore[arg-type]

    def judged(metric: str, left: JudgeMean | None, right: JudgeMean | None) -> ComparisonRow:
        values = (
            left.mean if left is not None else None,
            right.mean if right is not None else None,
        )
        if any(item is not None and not item.complete for item in (left, right)):
            return ComparisonRow(metric, *values, "INCOMPLETE")
        return row(metric, *values, higher_is_better=True)

    return (
        judged(
            ANSWER_CORRECTNESS,
            judge_mean(rag, judge, ANSWER_CORRECTNESS),
            judge_mean(baseline, judge, ANSWER_CORRECTNESS),
        ),
        judged(
            "answer_correctness_when_answered",
            rag.correctness_when_answered.get(judge or ""),
            baseline.correctness_when_answered.get(judge or ""),
        ),
        judged(
            ANSWER_RELEVANCY,
            judge_mean(rag, judge, ANSWER_RELEVANCY),
            judge_mean(baseline, judge, ANSWER_RELEVANCY),
        ),
        row(
            "correct_abstention_rate",
            rag.correct_abstentions.value,
            baseline.correct_abstentions.value,
            higher_is_better=True,
        ),
        row(
            "false_abstention_rate",
            rag.false_abstentions.value,
            baseline.false_abstentions.value,
            higher_is_better=False,
        ),
        row("error_rate", rag.errors.value, baseline.errors.value, higher_is_better=False),
        row(
            "mean_generation_cost_usd",
            rag.mean_generation_cost_usd,
            baseline.mean_generation_cost_usd,
            higher_is_better=False,
        ),
        row(
            "mean_generation_cost_without_first_usd",
            rag.mean_generation_cost_without_first_usd,
            baseline.mean_generation_cost_without_first_usd,
            higher_is_better=False,
        ),
        row(
            "total_p50_ms",
            rag.total_latency.p50_ms,
            baseline.total_latency.p50_ms,
            higher_is_better=False,
        ),
        row(
            "total_p95_ms",
            rag.total_latency.p95_ms,
            baseline.total_latency.p95_ms,
            higher_is_better=False,
        ),
    )


def judge_mean(metrics: RunMetrics, model: str | None, metric: str) -> JudgeMean | None:
    """Return the mean over all languages, or `None` if the metric was not measured."""
    found = metrics.judges.get(model or "", {}).get(metric)
    return found["all"] if found is not None else None


def blocks_release(thresholds: tuple[Threshold, ...]) -> bool:
    return any(item.blocking and item.result != "PASS" for item in thresholds)


def _check(value: float | None, reached: Callable[[float], bool]) -> ThresholdResult:
    if value is None:
        return "INCOMPLETE"
    return "PASS" if reached(value) else "MISS"
