"""Thresholds and comparison of a report (S7.2, S7.4)."""

import dataclasses
from typing import Any

import pytest

from rag_system.evaluation.aggregates import JudgeMean, Ratio, RunMetrics
from rag_system.evaluation.report import (
    Threshold,
    blocks_release,
    compare,
    evaluate_thresholds,
)
from tests.unit.test_eval_aggregates import metrics


def thresholds(result: RunMetrics, split: str = "report") -> dict[str, Threshold]:
    found = evaluate_thresholds(result, split=split, routine_judge="haiku")
    return {item.name: item for item in found}


def with_values(**values: Any) -> RunMetrics:
    base = metrics()
    assert base.retrieval is not None
    retrieval = dataclasses.replace(
        base.retrieval, recall=values.get("recall", 0.85), recall_gap=values.get("gap", 0.10)
    )
    faithfulness = JudgeMean(values.get("faithfulness", 0.85), values.get("scored", 10), 10)
    return metrics(
        retrieval=retrieval,
        judges={"haiku": {"faithfulness": {"all": faithfulness}}},
        correct_abstentions=Ratio(values.get("abstentions", 9), 10),
        valid_citations=Ratio(values.get("valid", 7), values.get("citations", 7)),
        unauthorized_count=values.get("unauthorized", 0),
    )


def test_thresholds_are_inclusive() -> None:
    found = thresholds(with_values())

    assert {item.result for item in found.values()} == {"PASS"}
    assert [item.name for item in found.values() if item.blocking] == [
        "unauthorized_chunks",
        "citation_validity",
    ]
    assert not blocks_release(tuple(found.values()))


@pytest.mark.parametrize(
    ("change", "name", "result", "blocks"),
    [
        ({"unauthorized": 1}, "unauthorized_chunks", "MISS", True),
        ({"valid": 6}, "citation_validity", "MISS", True),
        ({"valid": 0, "citations": 0}, "citation_validity", "INCOMPLETE", True),
        ({"recall": 0.84}, "recall_at_5", "MISS", False),
        ({"recall": None}, "recall_at_5", "INCOMPLETE", False),
        ({"gap": 0.11}, "recall_gap", "MISS", False),
        ({"gap": None}, "recall_gap", "INCOMPLETE", False),
        ({"abstentions": 8}, "correct_abstention", "MISS", False),
        ({"faithfulness": 0.84}, "faithfulness", "MISS", False),
        ({"scored": 8}, "faithfulness", "INCOMPLETE", False),
    ],
)
def test_only_a_blocking_threshold_blocks(
    change: dict[str, Any], name: str, result: str, blocks: bool
) -> None:
    found = thresholds(with_values(**change))

    assert found[name].result == result
    assert [item.name for item in found.values() if item.result != "PASS"] == [name]
    assert blocks_release(tuple(found.values())) is blocks


def test_goals_are_informational_on_calibration() -> None:
    found = thresholds(with_values(recall=0.1, valid=6), split="calibration")

    assert (found["recall_at_5"].result, found["recall_at_5"].value) == ("informational", 0.1)
    assert found["citation_validity"].result == "MISS"
    assert blocks_release(tuple(found.values()))


def test_final_judge_is_shown_and_does_not_decide() -> None:
    final = metrics(judges={"sonnet": {"faithfulness": {"all": JudgeMean(0.2, 5, 5)}}})

    found = evaluate_thresholds(
        with_values(),
        split="report",
        routine_judge="haiku",
        final_rag=final,
        final_judge="sonnet",
    )

    assert (found[-1].result, found[-1].final_judge_value) == ("PASS", 0.2)


def test_comparison_follows_only_the_numbers() -> None:
    scored = {"haiku": {"answer_correctness": {"all": JudgeMean(0.5, 9, 9)}}}
    better = {"haiku": {"answer_correctness": {"all": JudgeMean(0.9, 9, 9)}}}
    rag = metrics(judges=scored, mean_generation_cost_usd=0.001)
    baseline = metrics(judges=better, mean_generation_cost_usd=0.002)

    rows = {row.metric: row for row in compare(rag, baseline, judge="haiku")}

    assert (rows["answer_correctness"].rag, rows["answer_correctness"].baseline) == (0.5, 0.9)
    assert rows["answer_correctness"].better == "baseline"
    assert rows["mean_generation_cost_usd"].better == "rag"
    assert rows["false_abstention_rate"].better == "tie"
    assert rows["answer_relevancy"].better == "n/a"
    # The routine judge scored 1 of 2 answered cases.
    assert rows["answer_correctness_when_answered"].better == "INCOMPLETE"


def test_incomplete_final_judge_shows_no_value() -> None:
    final = metrics(judges={"sonnet": {"faithfulness": {"all": JudgeMean(0.9, 1, 5)}}})

    found = evaluate_thresholds(
        with_values(),
        split="report",
        routine_judge="haiku",
        final_rag=final,
        final_judge="sonnet",
    )

    assert (found[-1].result, found[-1].final_judge_value) == ("PASS", None)
