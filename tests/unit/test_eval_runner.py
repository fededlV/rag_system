"""Cases, errors, and resume of an evaluation run (S4.3, S5.4, S6.1, S6.3, S1.5)."""

import logging
from collections.abc import Sequence
from typing import Any

import pytest

from rag_system.domain.models import (
    AnswerResult,
    Chunk,
    Citation,
    RetrievalResult,
    ScoredChunk,
    TokenUsage,
)
from rag_system.evaluation.dataset import Case
from rag_system.evaluation.generation_metrics import (
    ANSWER_CORRECTNESS,
    ANSWER_RELEVANCY,
    FAITHFULNESS,
    MetricOutcome,
)
from rag_system.evaluation.run_budget import RunBudget
from rag_system.evaluation.runner import EvaluationRunner
from rag_system.evaluation.systems import SuppliedContext
from rag_system.observability.store import EvaluationStore, JudgeScore
from tests.fakes import make_chunk
from tests.unit.test_eval_guard import make_case

CHUNKS = (make_chunk("products/b.md"), make_chunk("products/a.md", text="Basic: $1,000"))
CASES = (
    make_case("one"),
    make_case("two"),
    make_case("three", category="no_answer", evidence=[], note="n"),
)


def make_answer(case: Case, **changes: Any) -> AnswerResult:
    values: dict[str, Any] = {
        "answer": "Mil.",
        "abstained": False,
        "citations": (Citation(CHUNKS[0].chunk_id, "products/b.md", "s", "Text"),),
        "role": case.role,
        "model": "m",
        "usage": TokenUsage(10, 20, 30, 40),
        "cost_usd": 0.001,
        "budget_spent_usd": 0.0,
        "budget_limit_usd": 5.0,
        "retrieval_ms": 3.0,
        "generation_ms": 9.0,
        **changes,
    }
    return AnswerResult(**values)


class FakeSystem:
    """Answers every case, except the ones with a queued error or change."""

    name = "rag"

    def __init__(self, chunks: tuple[Chunk, ...] = CHUNKS) -> None:
        self.chunks = chunks
        self.supply_errors: dict[str, BaseException] = {}
        self.errors: dict[str, BaseException] = {}
        self.changes: dict[str, dict[str, Any]] = {"three": {"abstained": True, "citations": ()}}
        self.answered: list[str] = []

    def supply(self, case: Case) -> SuppliedContext:
        if case.id in self.supply_errors:
            raise self.supply_errors[case.id]
        hits = tuple(ScoredChunk(chunk, 0.9) for chunk in self.chunks)
        return SuppliedContext(self.chunks, RetrievalResult(hits, 0.9, "es", "dense"), 3.0)

    def answer(self, case: Case, context: SuppliedContext) -> AnswerResult:
        self.answered.append(case.id)
        if case.id in self.errors:
            raise self.errors[case.id]
        return make_answer(case, **self.changes.get(case.id, {}))


class FakeScorer:
    def __init__(self, model: str = "haiku") -> None:
        self.model = model
        self.calls: list[tuple[str, ...]] = []
        self.arguments: list[dict[str, Any]] = []
        self.failed: set[str] = set()
        self.error: Exception | None = None

    def score(self, metrics: Sequence[str], **arguments: Any) -> tuple[MetricOutcome, ...]:
        self.calls.append(tuple(metrics))
        self.arguments.append(arguments)
        if self.error is not None:
            raise self.error
        return tuple(
            MetricOutcome(name, None, "refusal")
            if name in self.failed
            else MetricOutcome(name, 0.8)
            for name in metrics
        )


def make_runner(store: EvaluationStore, system: Any, *scorers: Any) -> EvaluationRunner:
    return EvaluationRunner(
        store=store,
        run_id="run",
        system=system,
        scorers=scorers,
        budget=RunBudget(store, "run", 1.0),
    )


def status(store: EvaluationStore) -> str:
    run = store.get_run("run")
    assert run is not None
    return run.status


def test_run_stores_each_case_with_its_measurements(store: EvaluationStore) -> None:
    scorer = FakeScorer()

    assert make_runner(store, FakeSystem(), scorer).run(CASES) == "completed"

    assert status(store) == "completed"
    one, two, three = store.case_results("run")
    assert (one.case_id, one.position, two.position, three.position) == ("one", 0, 1, 2)
    assert (one.role, one.language, one.category) == ("viewer", "es", "single_doc")
    assert (one.supplied_count, one.citation_count, one.valid_citation_count) == (2, 1, 1)
    # The gold document is the second of two chunks.
    assert (one.recall, one.precision, one.hit_rate, one.mrr) == (1.0, 0.2, 1.0, 0.5)
    assert one.ndcg == pytest.approx(0.6309, abs=1e-4)
    assert (one.retrieval_ms, one.generation_ms, one.generation_cost_usd) == (3.0, 9.0, 0.001)
    assert (one.input_tokens, one.output_tokens) == (10, 20)
    assert (one.cache_write_tokens, one.cache_read_tokens) == (30, 40)
    # An expected abstention has neither retrieval metrics nor judge calls.
    assert (three.abstained, three.recall, three.ndcg) == (True, None, None)
    assert scorer.calls == [(FAITHFULNESS, ANSWER_RELEVANCY, ANSWER_CORRECTNESS)] * 2
    assert {score.case_id for score in store.judge_scores("run")} == {"one", "two"}


def test_judge_receives_the_supplied_chunks_and_the_reference_date(store: EvaluationStore) -> None:
    scorer = FakeScorer()
    case = make_case("dated", category="temporal", as_of_date="2026-06-01")

    make_runner(store, FakeSystem(), scorer).run([case])

    assert scorer.arguments == [
        {
            "question": "Reference date: 2026-06-01\n¿Cuánto cuesta el plan?",
            "answer": "Mil.",
            "expected_answer": "Mil dólares.",
            "chunks": CHUNKS,
        }
    ]


def test_final_judge_scores_the_same_answer(store: EvaluationStore) -> None:
    routine, final = FakeScorer("haiku"), FakeScorer("sonnet")
    system = FakeSystem()

    make_runner(store, system, routine, final).run(CASES[:1])
    assert system.answered == ["one"]
    assert routine.arguments == final.arguments
    assert len(routine.calls[0]) == len(final.calls[0]) == 3

    system.name = "baseline"
    make_runner(store, system, routine, final).run([make_case("four")])
    assert routine.calls[1] == (ANSWER_RELEVANCY, ANSWER_CORRECTNESS)
    assert final.calls[1] == (ANSWER_CORRECTNESS,)


def test_false_abstention_has_zero_correctness_without_a_call(store: EvaluationStore) -> None:
    system = FakeSystem()
    system.changes["one"] = {"abstained": True, "citations": (), "rejected_citation_count": 2}
    scorers = FakeScorer("haiku"), FakeScorer("sonnet")

    assert make_runner(store, system, *scorers).run(CASES[:1]) == "completed"

    assert store.judge_scores("run") == tuple(
        JudgeScore("one", model, ANSWER_CORRECTNESS, 0.0, source="deterministic")
        for model in ("haiku", "sonnet")
    )
    assert scorers[0].calls == scorers[1].calls == []
    assert store.case_results("run")[0].rejected_citation_count == 2


def test_answer_to_a_question_without_an_answer_is_not_judged(store: EvaluationStore) -> None:
    system = FakeSystem()
    system.changes = {}
    scorer = FakeScorer()

    assert make_runner(store, system, scorer).run(CASES[2:]) == "completed"

    assert scorer.calls == []
    assert store.case_results("run")[0].abstained is False


def test_citation_outside_the_context_is_counted(store: EvaluationStore) -> None:
    system = FakeSystem()
    other = Citation(make_chunk("products/z.md").chunk_id, "products/z.md", "s", "Text")
    system.changes["one"] = {"citations": (other,)}

    make_runner(store, system).run(CASES[:1])

    (result,) = store.case_results("run")
    assert (result.citation_count, result.valid_citation_count) == (1, 0)


def test_logs_hold_no_text_of_the_case(
    store: EvaluationStore, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    scorer = FakeScorer()
    scorer.failed = {FAITHFULNESS}

    make_runner(store, FakeSystem(), scorer).run(CASES[:1])

    assert "eval.judge_failed" in caplog.text
    for text in (CASES[0].question, "Mil", "products/"):
        assert text not in caplog.text
