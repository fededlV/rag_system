"""Judge metrics of a generated answer. A failure of the judge is never a score (S4)."""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from rag_system.domain.errors import CircuitOpenError, GenerationError
from rag_system.domain.models import Chunk
from rag_system.evaluation.judge import AnthropicJudge, JudgeError, load_deepeval
from rag_system.generation.prompts import chunk_blocks

FAITHFULNESS = "faithfulness"
ANSWER_RELEVANCY = "answer_relevancy"
ANSWER_CORRECTNESS = "answer_correctness"
JUDGE_METRICS = (FAITHFULNESS, ANSWER_RELEVANCY, ANSWER_CORRECTNESS)

CALLS_PER_METRIC = {FAITHFULNESS: 3, ANSWER_RELEVANCY: 2, ANSWER_CORRECTNESS: 1}

CORRECTNESS_STEPS = (
    "Compare the facts of the actual output with the facts of the expected output.",
    "Ignore differences of language, wording, format, and order.",
    "Give the highest score when every fact of the expected output is present and none is "
    "contradicted.",
    "Lower the score for each missing fact, and lower it more for each contradicted name, "
    "number, amount, or date.",
    "Do not lower the score for additional details that do not contradict the expected output.",
)

# A retry of these requests would fail in the same way for every case.
_FATAL_STATUS_CODES = frozenset({400, 401, 403, 404})


@dataclass(frozen=True)
class MetricOutcome:
    """The score of a metric, or the static code of the failure that prevented it."""

    metric: str
    score: float | None
    error_type: str | None = None


def planned_metrics(system: str, *, final_judge: bool) -> tuple[str, ...]:
    """Return the metrics that a judge scores for an answer of `system`."""
    if system == "rag":
        return JUDGE_METRICS
    return (ANSWER_CORRECTNESS,) if final_judge else (ANSWER_RELEVANCY, ANSWER_CORRECTNESS)


def correctness_steps_sha256() -> str:
    return hashlib.sha256(json.dumps(CORRECTNESS_STEPS).encode("utf-8")).hexdigest()


def stops_run(error: GenerationError) -> bool:
    """Return whether the error would repeat for every other case."""
    return isinstance(error, CircuitOpenError) or error.status_code in _FATAL_STATUS_CODES


def supplied_passages(chunks: Sequence[Chunk]) -> list[str]:
    """Return the title and the lines of each chunk, as the model received them."""
    return [
        "\n".join((f"{chunk.doc_id} | {chunk.section}", *chunk_blocks(chunk))) for chunk in chunks
    ]


class MetricScorer:
    """Scores answers with the DeepEval metrics and one judge."""

    def __init__(self, judge: AnthropicJudge) -> None:
        self._deepeval = load_deepeval()
        self._judge = judge
        self._model = judge.as_deepeval_model()

    @property
    def model(self) -> str:
        return self._judge.model

    def score(
        self,
        metrics: Sequence[str],
        *,
        question: str,
        answer: str,
        expected_answer: str,
        chunks: Sequence[Chunk],
    ) -> tuple[MetricOutcome, ...]:
        """Score each metric. An error that `stops_run` accepts is raised instead."""
        test_case = self._deepeval.test_case(
            input=question,
            actual_output=answer,
            expected_output=expected_answer,
            retrieval_context=supplied_passages(chunks) if FAITHFULNESS in metrics else None,
        )
        measures = {
            FAITHFULNESS: self._faithfulness,
            ANSWER_RELEVANCY: self._answer_relevancy,
            ANSWER_CORRECTNESS: self._answer_correctness,
        }
        return tuple(self._measure(name, measures[name], test_case) for name in metrics)

    def _measure(self, name: str, measure: Callable[[Any], Any], test_case: Any) -> MetricOutcome:
        try:
            with contextlib.redirect_stdout(sys.stderr):
                score = measure(test_case)
        except JudgeError as error:
            return MetricOutcome(name, None, error.error_type)
        except GenerationError as error:
            if stops_run(error):
                raise
            return MetricOutcome(name, None, type(error).__name__)
        if (
            isinstance(score, bool)
            or not isinstance(score, int | float)
            or not math.isfinite(score)
            or not 0.0 <= score <= 1.0
        ):
            return MetricOutcome(name, None, "score_out_of_range")
        return MetricOutcome(name, float(score))

    def _faithfulness(self, test_case: Any) -> Any:
        metric = self._deepeval.faithfulness(
            model=self._model,
            eval_mode="llm",
            penalize_ambiguous_claims=True,
            include_reason=False,
            async_mode=False,
        )
        score = metric.measure(test_case, _show_indicator=False)
        # DeepEval returns a perfect score for any of these empty lists.
        if not metric.truths:
            raise JudgeError("empty_truths")
        if not metric.claims:
            raise JudgeError("empty_claims")
        _check_verdicts(metric.verdicts, metric.claims)
        return score

    def _answer_relevancy(self, test_case: Any) -> Any:
        metric = self._deepeval.answer_relevancy(
            model=self._model, eval_mode="llm", include_reason=False, async_mode=False
        )
        score = metric.measure(test_case, _show_indicator=False)
        if not metric.statements:
            raise JudgeError("empty_statements")
        _check_verdicts(metric.verdicts, metric.statements)
        return score

    def _answer_correctness(self, test_case: Any) -> Any:
        params = self._deepeval.params
        metric = self._deepeval.g_eval(
            name="Answer Correctness",
            evaluation_params=[params.INPUT, params.ACTUAL_OUTPUT, params.EXPECTED_OUTPUT],
            evaluation_steps=list(CORRECTNESS_STEPS),
            model=self._model,
            async_mode=False,
        )
        return metric.measure(test_case, _show_indicator=False)


def _check_verdicts(verdicts: Sequence[Any], judged: Sequence[Any]) -> None:
    if not verdicts:
        raise JudgeError("empty_verdicts")
    if len(verdicts) != len(judged):
        raise JudgeError("verdict_count_mismatch")
