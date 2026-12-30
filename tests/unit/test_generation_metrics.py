"""Judge metrics with the real DeepEval classes and a fake API (S4.2, S4.4)."""

from pathlib import Path
from typing import Any

import httpx
import pytest

from rag_system.domain.errors import (
    BudgetExceededError,
    CircuitOpenError,
    CostLedgerError,
    GenerationError,
)
from rag_system.evaluation.generation_metrics import (
    ANSWER_CORRECTNESS,
    ANSWER_RELEVANCY,
    CALLS_PER_METRIC,
    CORRECTNESS_STEPS,
    FAITHFULNESS,
    MetricOutcome,
    MetricScorer,
    correctness_steps_sha256,
    planned_metrics,
    stops_run,
)
from tests.fakes import make_chunk
from tests.unit.test_judge import FakeJudgeApi, make_judge, reply

CHUNK = make_chunk("products/Carllm.md", text="# Basic\n\n  $1,000 per month  ")
YES = {"verdict": "yes", "reason": None}
NO = {"verdict": "no", "reason": "r"}
BORDERLINE = {"verdict": "borderline", "reason": "r"}
FAITHFUL = ({"truths": ["t"]}, {"claims": ["a", "b"]}, {"verdicts": [YES, NO]})
RELEVANT = ({"statements": ["a", "b"]}, {"verdicts": [YES, YES]})
CORRECT = ({"reason": "r", "score": 7},)


def score(tmp_path: Path, api: Any, *metrics: str) -> tuple[MetricOutcome, ...]:
    return MetricScorer(make_judge(tmp_path, api)).score(
        metrics,
        question="What does it cost?",
        answer="It costs $1,000.",
        expected_answer="$1,000 per month.",
        chunks=(CHUNK,),
    )


def test_rag_answer_gets_three_metrics_in_six_calls(tmp_path: Path) -> None:
    api = FakeJudgeApi(*FAITHFUL, *RELEVANT, *CORRECT)
    metrics = planned_metrics("rag", final_judge=False)

    assert score(tmp_path, api, *metrics) == (
        MetricOutcome(FAITHFULNESS, 0.5),
        MetricOutcome(ANSWER_RELEVANCY, 1.0),
        MetricOutcome(ANSWER_CORRECTNESS, 0.7),
    )
    assert len(api.bodies) == 6 == sum(CALLS_PER_METRIC[name] for name in metrics)
    prompts = [body["messages"][0]["content"] for body in api.bodies]
    # The first call receives the chunk with its title, as the model did.
    assert "products/Carllm.md | Terms > Duration\n# Basic\n$1,000 per month" in prompts[0]
    assert all(step in prompts[5] for step in CORRECTNESS_STEPS)
    assert "$1,000 per month." in prompts[5]


@pytest.mark.parametrize(
    ("final_judge", "answers", "metrics"),
    [
        (False, (*RELEVANT, *CORRECT), (ANSWER_RELEVANCY, ANSWER_CORRECTNESS)),
        (True, CORRECT, (ANSWER_CORRECTNESS,)),
    ],
)
def test_baseline_answer_gets_fewer_metrics(
    tmp_path: Path, final_judge: bool, answers: tuple[Any, ...], metrics: tuple[str, ...]
) -> None:
    api = FakeJudgeApi(*answers)
    assert planned_metrics("baseline", final_judge=final_judge) == metrics

    outcomes = score(tmp_path, api, *metrics)

    assert [outcome.metric for outcome in outcomes] == list(metrics)
    assert all(outcome.score is not None for outcome in outcomes)
    assert len(api.bodies) == len(answers)
    # The baseline never sends its corpus to the judge.
    assert all("Basic" not in body["messages"][0]["content"] for body in api.bodies)


def test_claim_that_the_context_does_not_mention_is_not_supported(tmp_path: Path) -> None:
    api = FakeJudgeApi(*FAITHFUL[:2], {"verdicts": [YES, BORDERLINE]})

    assert score(tmp_path, api, FAITHFULNESS) == (MetricOutcome(FAITHFULNESS, 0.5),)


@pytest.mark.parametrize(
    ("metric", "answers", "error_type"),
    [
        (FAITHFULNESS, ({"truths": []}, *FAITHFUL[1:]), "empty_truths"),
        (FAITHFULNESS, (FAITHFUL[0], {"claims": []}, {"verdicts": []}), "empty_claims"),
        (FAITHFULNESS, (*FAITHFUL[:2], {"verdicts": []}), "empty_verdicts"),
        (FAITHFULNESS, (*FAITHFUL[:2], {"verdicts": [YES]}), "verdict_count_mismatch"),
        (FAITHFULNESS, (*FAITHFUL[:2], {"verdicts": [YES] * 3}), "verdict_count_mismatch"),
        (ANSWER_RELEVANCY, ({"statements": []}, {"verdicts": []}), "empty_statements"),
        (ANSWER_RELEVANCY, (RELEVANT[0], {"verdicts": []}), "empty_verdicts"),
        (ANSWER_RELEVANCY, (RELEVANT[0], {"verdicts": [YES]}), "verdict_count_mismatch"),
        (ANSWER_CORRECTNESS, ({"reason": "r", "score": 11},), "score_out_of_range"),
        (ANSWER_CORRECTNESS, ({"reason": "r", "score": -1},), "score_out_of_range"),
        (ANSWER_CORRECTNESS, (reply('{"reason": "r", "score": NaN}'),), None),
        (ANSWER_CORRECTNESS, (reply("{", "max_tokens"),), "max_tokens"),
        (ANSWER_CORRECTNESS, (httpx.Response(502),), "GenerationError"),
    ],
)
def test_judge_failure_is_stored_without_a_score(
    tmp_path: Path, metric: str, answers: tuple[Any, ...], error_type: str | None
) -> None:
    (outcome,) = score(tmp_path, FakeJudgeApi(*answers), metric)

    assert outcome.score is None
    assert outcome.error_type is not None
    if error_type is not None:
        assert outcome.error_type == error_type


def test_failed_metric_does_not_stop_the_next_one(tmp_path: Path) -> None:
    api = FakeJudgeApi(reply("{}", "refusal"), *CORRECT)

    outcomes = score(tmp_path, api, FAITHFULNESS, ANSWER_CORRECTNESS)

    assert outcomes == (
        MetricOutcome(FAITHFULNESS, None, "refusal"),
        MetricOutcome(ANSWER_CORRECTNESS, 0.7),
    )


@pytest.mark.parametrize("status", [400, 401, 403, 404])
def test_error_that_every_case_would_repeat_is_raised(tmp_path: Path, status: int) -> None:
    with pytest.raises(GenerationError):
        score(tmp_path, FakeJudgeApi(httpx.Response(status)), ANSWER_CORRECTNESS)


@pytest.mark.parametrize("error", [BudgetExceededError("x"), CostLedgerError("x")])
def test_cost_errors_are_raised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    judge = make_judge(tmp_path, FakeJudgeApi({}))

    def fail(prompt: str, schema: object) -> Any:
        raise error

    monkeypatch.setattr(judge, "complete", fail)
    with pytest.raises(type(error)):
        MetricScorer(judge).score(
            (ANSWER_CORRECTNESS,), question="q", answer="a", expected_answer="e", chunks=()
        )


def test_circuit_and_client_errors_stop_a_run_and_the_others_do_not() -> None:
    assert stops_run(CircuitOpenError("x"))
    assert stops_run(GenerationError("x", status_code=401))
    assert not stops_run(GenerationError("x", status_code=429))
    assert not stops_run(GenerationError("x"))


def test_steps_hash_is_stable() -> None:
    assert correctness_steps_sha256() == correctness_steps_sha256()
    assert len(correctness_steps_sha256()) == 64
