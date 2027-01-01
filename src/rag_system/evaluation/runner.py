"""Runs the cases of one evaluation, one at a time, and stores each one when it ends (S6)."""

from __future__ import annotations

import contextlib
from collections.abc import Sequence

from rag_system.domain.errors import BudgetExceededError, EvaluationStoreError, GenerationError
from rag_system.domain.models import AnswerResult
from rag_system.evaluation.dataset import Case
from rag_system.evaluation.generation_metrics import (
    ANSWER_CORRECTNESS,
    MetricScorer,
    planned_metrics,
    stops_run,
)
from rag_system.evaluation.guard import count_unauthorized
from rag_system.evaluation.ir_metrics import evaluate_retrieval
from rag_system.evaluation.run_budget import RunBudget
from rag_system.evaluation.systems import EvaluatedSystem, SuppliedContext
from rag_system.generation.prompts import build_user_content
from rag_system.observability.store import (
    CaseResult,
    EvaluationStore,
    JudgeScore,
    RunStatus,
)
from rag_system.observability.telemetry import get_logger

RETRIEVAL_K = 5

_LOGGER = get_logger("rag_system.evaluation.runner")


class UnauthorizedContextError(Exception):
    """The context of a case holds a chunk that its role cannot read."""


def finished_case_ids(store: EvaluationStore, run_id: str) -> frozenset[str]:
    """Return the cases that a resumed run keeps: those without any error."""
    failed = {score.case_id for score in store.judge_scores(run_id) if score.error_type}
    return frozenset(
        result.case_id
        for result in store.case_results(run_id)
        if result.error_type is None and result.case_id not in failed
    )


class EvaluationRunner:
    """Executes a run. The first scorer is the routine judge, and the second is the final one."""

    def __init__(
        self,
        *,
        store: EvaluationStore,
        run_id: str,
        system: EvaluatedSystem,
        scorers: Sequence[MetricScorer],
        budget: RunBudget,
    ) -> None:
        self._store = store
        self._run_id = run_id
        self._system = system
        self._scorers = scorers
        self._budget = budget

    def run(self, cases: Sequence[Case]) -> RunStatus:
        """Process the unfinished cases. An error that stops the run is stored and raised."""
        self._store.set_status(self._run_id, "running")
        try:
            finished = finished_case_ids(self._store, self._run_id)
            for position, case in enumerate(cases):
                if case.id not in finished:
                    self._run_case(position, case)
            finished = finished_case_ids(self._store, self._run_id)
            status: RunStatus = (
                "completed"
                if all(case.id in finished for case in cases)
                else "completed_with_errors"
            )
            self._store.set_status(self._run_id, status)
        except BaseException as error:
            stopped = isinstance(error, BudgetExceededError)
            # The first error explains the stop better than a failed update of the status.
            with contextlib.suppress(EvaluationStoreError):
                self._store.set_status(self._run_id, "stopped_budget" if stopped else "failed")
            raise
        _LOGGER.info(
            "eval.completed",
            run_id=self._run_id,
            system=self._system.name,
            status=status,
            case_count=len(cases),
        )
        return status

    def _run_case(self, position: int, case: Case) -> None:
        self._budget.begin_case(case.id, case.role)
        context = self._system.supply(case)
        unauthorized = count_unauthorized(case, context.chunks)
        if unauthorized:
            raise UnauthorizedContextError(
                f"{case.id}: the role {case.role.value} received "
                f"{unauthorized} unauthorized chunk(s); nothing was sent"
            )
        try:
            answer = self._system.answer(case, context)
        except GenerationError as error:
            if stops_run(error):
                raise
            self._save(position, case, context, error_type=type(error).__name__)
            return
        self._save(
            position, case, context, answer=answer, scores=self._score(case, context, answer)
        )

    def _score(
        self, case: Case, context: SuppliedContext, answer: AnswerResult
    ) -> tuple[JudgeScore, ...]:
        if case.expected_answer is None:
            return ()
        if answer.abstained:
            return tuple(
                JudgeScore(case.id, scorer.model, ANSWER_CORRECTNESS, 0.0, source="deterministic")
                for scorer in self._scorers
            )
        question = str(build_user_content(case.question, (), case.as_of_date)[-1]["text"])
        scores = []
        for index, scorer in enumerate(self._scorers):
            outcomes = scorer.score(
                planned_metrics(self._system.name, final_judge=index == 1),
                question=question,
                answer=answer.answer,
                expected_answer=case.expected_answer,
                chunks=context.chunks,
            )
            for outcome in outcomes:
                scores.append(
                    JudgeScore(
                        case.id, scorer.model, outcome.metric, outcome.score, outcome.error_type
                    )
                )
                if outcome.error_type is not None:
                    _LOGGER.warning(
                        "eval.judge_failed",
                        run_id=self._run_id,
                        system=self._system.name,
                        judge_model=scorer.model,
                        metric=outcome.metric,
                        error_type=outcome.error_type,
                    )
        return tuple(scores)

    def _save(
        self,
        position: int,
        case: Case,
        context: SuppliedContext,
        *,
        answer: AnswerResult | None = None,
        error_type: str | None = None,
        scores: tuple[JudgeScore, ...] = (),
    ) -> None:
        fields: dict[str, object] = {}
        if context.retrieval is not None:
            fields["degraded"] = context.retrieval.degraded
            if case.expected_behavior == "answer":
                ranking = [chunk.doc_id for chunk in context.chunks]
                metrics = evaluate_retrieval([case], {case.id: ranking}, k=RETRIEVAL_K).overall
                fields |= {
                    "recall": metrics.recall,
                    "precision": metrics.precision,
                    "hit_rate": metrics.hit_rate,
                    "mrr": metrics.mrr,
                    "ndcg": metrics.ndcg,
                }
        if answer is not None:
            supplied = {chunk.chunk_id for chunk in context.chunks}
            fields |= {
                "abstained": answer.abstained,
                "citation_count": len(answer.citations),
                "valid_citation_count": sum(
                    citation.chunk_id in supplied for citation in answer.citations
                ),
                "rejected_citation_count": answer.rejected_citation_count,
                "generation_ms": answer.generation_ms,
                "generation_cost_usd": answer.cost_usd,
            }
            if answer.usage is not None:
                fields |= {
                    "input_tokens": answer.usage.input_tokens,
                    "output_tokens": answer.usage.output_tokens,
                    "cache_write_tokens": answer.usage.cache_creation_input_tokens,
                    "cache_read_tokens": answer.usage.cache_read_input_tokens,
                }
        result = CaseResult(
            case_id=case.id,
            position=position,
            language=case.language,
            role=case.role.value,
            category=case.category,
            expected_behavior=case.expected_behavior,
            error_type=error_type,
            supplied_count=len(context.chunks),
            retrieval_ms=context.retrieval_ms,
            **fields,  # type: ignore[arg-type]
        )
        self._store.save_case(self._run_id, result, scores)
        _LOGGER.info(
            "eval.case_completed",
            run_id=self._run_id,
            system=self._system.name,
            role=case.role.value,
            error_type=error_type,
            cost_usd=result.generation_cost_usd,
        )
