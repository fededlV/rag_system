"""Errors, statuses, and resume of an evaluation run (S5.4, S6.1, S6.3)."""

import pytest

from rag_system.domain.errors import (
    BudgetExceededError,
    CircuitOpenError,
    CostLedgerError,
    EvaluationStoreError,
    GenerationError,
    VectorStoreError,
)
from rag_system.evaluation.generation_metrics import FAITHFULNESS
from rag_system.evaluation.runner import UnauthorizedContextError, finished_case_ids
from rag_system.observability.store import EvaluationStore
from tests.fakes import make_chunk
from tests.unit.test_eval_runner import (
    CASES,
    CHUNKS,
    FakeScorer,
    FakeSystem,
    make_runner,
    status,
)


def test_generation_error_is_stored_and_the_run_continues(store: EvaluationStore) -> None:
    system = FakeSystem()
    system.errors["one"] = GenerationError("private detail")
    scorer = FakeScorer()

    assert make_runner(store, system, scorer).run(CASES) == "completed_with_errors"

    one = store.case_results("run")[0]
    assert (one.error_type, one.abstained, one.recall) == ("GenerationError", None, 1.0)
    assert one.generation_ms is None
    assert system.answered == ["one", "two", "three"]
    assert {score.case_id for score in store.judge_scores("run")} == {"two"}


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (CircuitOpenError("x"), "failed"),
        (CostLedgerError("x"), "failed"),
        (EvaluationStoreError("x"), "failed"),
        (KeyboardInterrupt(), "failed"),
        (RuntimeError("x"), "failed"),
        (GenerationError("x", status_code=400), "failed"),
        (GenerationError("x", status_code=401), "failed"),
        (GenerationError("x", status_code=403), "failed"),
        (GenerationError("x", status_code=404), "failed"),
        (BudgetExceededError("x"), "stopped_budget"),
    ],
)
def test_error_that_stops_the_run_keeps_the_finished_cases(
    store: EvaluationStore, error: BaseException, expected: str
) -> None:
    system = FakeSystem()
    system.errors["two"] = error

    with pytest.raises(type(error)):
        make_runner(store, system, FakeScorer()).run(CASES)

    assert status(store) == expected
    assert [result.case_id for result in store.case_results("run")] == ["one"]


def test_errors_of_retrieval_and_of_the_judge_stop_the_run(store: EvaluationStore) -> None:
    system = FakeSystem()
    system.supply_errors["one"] = VectorStoreError("x")
    with pytest.raises(VectorStoreError):
        make_runner(store, system).run(CASES)
    assert status(store) == "failed"

    scorer = FakeScorer()
    scorer.error = GenerationError("x", status_code=401)
    with pytest.raises(GenerationError):
        make_runner(store, FakeSystem(), scorer).run(CASES)
    assert status(store) == "failed"
    assert store.case_results("run") == ()


def test_unauthorized_chunk_stops_the_run_before_any_request(store: EvaluationStore) -> None:
    system = FakeSystem((*CHUNKS, make_chunk("employees/x.md", access_level="hr_confidential")))

    with pytest.raises(UnauthorizedContextError, match="one: the role viewer received 1") as raised:
        make_runner(store, system).run(CASES)

    assert system.answered == []
    assert status(store) == "failed"
    assert "employees" not in str(raised.value)


def test_resume_repeats_only_unfinished_and_failed_cases(store: EvaluationStore) -> None:
    system, scorer = FakeSystem(), FakeScorer()
    system.errors = {"one": GenerationError("x"), "three": KeyboardInterrupt()}
    with pytest.raises(KeyboardInterrupt):
        make_runner(store, system, scorer).run(CASES)
    assert finished_case_ids(store, "run") == {"two"}

    system.errors = {}
    system.answered = []
    assert make_runner(store, system, scorer).run(CASES) == "completed"

    assert system.answered == ["one", "three"]
    assert [result.case_id for result in store.case_results("run")] == ["one", "two", "three"]
    assert store.case_results("run")[0].error_type is None


def test_case_with_a_failed_metric_is_repeated_from_its_start(store: EvaluationStore) -> None:
    system, scorer = FakeSystem(), FakeScorer()
    scorer.failed = {FAITHFULNESS}
    assert make_runner(store, system, scorer).run(CASES[:1]) == "completed_with_errors"

    scorer.failed = set()
    assert make_runner(store, system, scorer).run(CASES[:1]) == "completed"

    assert system.answered == ["one", "one"]
    assert all(score.error_type is None for score in store.judge_scores("run"))
