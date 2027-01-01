"""Atomic case results that a later attempt can replace (S5.4)."""

import dataclasses
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from rag_system.domain.errors import EvaluationStoreError
from rag_system.observability.store import CaseResult, EvaluationStore, JudgeScore
from tests.unit.test_evaluation_store import IDENTITY

RESULT = CaseResult(
    case_id="b",
    position=1,
    language="es",
    role="hr",
    category="single_doc",
    expected_behavior="answer",
    abstained=False,
    degraded=True,
    supplied_count=5,
    citation_count=2,
    valid_citation_count=2,
    rejected_citation_count=1,
    recall=1.0,
    precision=0.2,
    hit_rate=1.0,
    mrr=0.5,
    ndcg=0.6,
    retrieval_ms=12.5,
    generation_ms=900.0,
    generation_cost_usd=0.001,
    input_tokens=10,
    output_tokens=20,
    cache_write_tokens=30,
    cache_read_tokens=40,
)
SCORES = (
    JudgeScore("b", "haiku", "answer_relevancy", 0.75),
    JudgeScore("b", "haiku", "faithfulness", None, "refusal"),
    JudgeScore("b", "sonnet", "answer_correctness", 0.0, source="deterministic"),
)


@pytest.fixture
def store(tmp_path: Path) -> EvaluationStore:
    store = EvaluationStore(tmp_path / "eval.sqlite3")
    for run_id in ("run", "other"):
        store.create_run(run_id, IDENTITY, git_commit=None, git_dirty=False)
    return store


def test_case_round_trip_keeps_every_value_and_the_case_order(store: EvaluationStore) -> None:
    first = dataclasses.replace(RESULT, case_id="z", position=0, abstained=None, error_type="E")
    store.save_case("run", RESULT, SCORES)
    store.save_case("run", first, ())
    store.save_case("other", RESULT, ())

    assert store.case_results("run") == (first, RESULT)
    assert store.judge_scores("run") == SCORES
    assert store.judge_scores("other") == ()


def test_later_attempt_replaces_the_case_and_its_scores(store: EvaluationStore) -> None:
    store.save_case("run", dataclasses.replace(RESULT, error_type="GenerationError"), SCORES)
    store.save_case("run", RESULT, SCORES[:1])

    assert store.case_results("run") == (RESULT,)
    assert store.judge_scores("run") == SCORES[:1]


def test_failed_save_keeps_the_earlier_attempt(store: EvaluationStore) -> None:
    store.save_case("run", RESULT, SCORES)

    with pytest.raises(EvaluationStoreError):
        store.save_case("run", dataclasses.replace(RESULT, recall=0.0), (SCORES[0], SCORES[0]))

    assert store.case_results("run") == (RESULT,)
    assert store.judge_scores("run") == SCORES


def test_result_of_an_unknown_run_is_rejected(store: EvaluationStore) -> None:
    with pytest.raises(EvaluationStoreError):
        store.save_case("missing", RESULT, ())


def test_columns_follow_the_order_of_the_dataclass(store: EvaluationStore) -> None:
    with closing(sqlite3.connect(store.path)) as connection:
        columns = [row[1] for row in connection.execute("PRAGMA table_info(case_results)")]

    assert columns == ["run_id", *(field.name for field in dataclasses.fields(CaseResult))]
