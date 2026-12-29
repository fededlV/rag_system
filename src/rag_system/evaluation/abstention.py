"""Deterministic evidence-gate abstention evaluation with RBAC leak checks (S7.1)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from rag_system.evaluation.dataset import Case, DatasetError, Split
from rag_system.evaluation.retrieval_runner import SplitSelection
from rag_system.observability.telemetry import get_logger
from rag_system.retrieval.hybrid import HybridRetriever
from rag_system.security.rbac import allowed_levels

_LOGGER = get_logger("rag_system.evaluation.abstention")
_ORDERED_SPLITS: tuple[Split, ...] = ("calibration", "report")


@dataclass(frozen=True)
class SplitAbstentionReport:
    """Deterministic evidence-gate abstention and RBAC metrics for one dataset split."""

    split: Split
    case_count: int
    expected_abstain_count: int
    expected_answer_count: int
    true_abstentions: int
    false_abstentions: int
    true_answers: int
    false_answers: int
    abstention_accuracy: float | None
    false_abstention_rate: float | None
    overall_gate_accuracy: float
    chunks_checked: int
    rbac_leaks: int
    degraded_count: int
    answerable_min: float | None
    answerable_max: float | None
    abstain_min: float | None
    abstain_max: float | None


def evaluate_abstention(
    cases: Sequence[Case],
    *,
    retriever: HybridRetriever,
    top_k: int,
    threshold: float,
    reranker_min_score: float = 0.50,
    split: SplitSelection = "all",
) -> tuple[SplitAbstentionReport, ...]:
    """Evaluate evidence-gate abstention accuracy per split offline (`$0` LLM cost)."""
    target_splits: tuple[Split, ...] = _ORDERED_SPLITS if split == "all" else (split,)
    reports: list[SplitAbstentionReport] = []

    for split_name in target_splits:
        split_cases = [case for case in cases if case.split == split_name]
        if not split_cases:
            raise DatasetError(f"split '{split_name}' contains no cases")

        true_abstentions = 0
        false_abstentions = 0
        true_answers = 0
        false_answers = 0
        chunks_checked = 0
        rbac_leaks = 0
        degraded_count = 0
        answerable_scores: list[float] = []
        abstain_scores: list[float] = []

        for case in split_cases:
            result = retriever.retrieve(case.question, case.role, top_k=top_k)
            if result.degraded:
                degraded_count += 1
            hits = result.hits
            chunks_checked += len(hits)

            permitted = allowed_levels(case.role)
            for hit in hits:
                level_leak = hit.chunk.metadata.access_level not in permitted
                gold_leak = case.category == "rbac_denied" and hit.chunk.doc_id in case.gold_doc_ids
                if level_leak or gold_leak:
                    rbac_leaks += 1

            eff_threshold = reranker_min_score if result.reranked else threshold
            predicted_abstain = (not hits) or (result.evidence_score < eff_threshold)

            if case.expected_behavior == "abstain":
                abstain_scores.append(result.evidence_score)
                if predicted_abstain:
                    true_abstentions += 1
                else:
                    false_answers += 1
            else:
                answerable_scores.append(result.evidence_score)
                if predicted_abstain:
                    false_abstentions += 1
                else:
                    true_answers += 1

        expected_abstain = true_abstentions + false_answers
        expected_answer = true_answers + false_abstentions
        total = len(split_cases)
        abstention_acc = true_abstentions / expected_abstain if expected_abstain > 0 else None
        false_abs_rate = false_abstentions / expected_answer if expected_answer > 0 else None
        overall_acc = (true_abstentions + true_answers) / total

        _LOGGER.info(
            "eval_abstention.completed",
            split=split_name,
            case_count=total,
            retrieved_count=chunks_checked,
        )
        reports.append(
            SplitAbstentionReport(
                split=split_name,
                case_count=total,
                expected_abstain_count=expected_abstain,
                expected_answer_count=expected_answer,
                true_abstentions=true_abstentions,
                false_abstentions=false_abstentions,
                true_answers=true_answers,
                false_answers=false_answers,
                abstention_accuracy=abstention_acc,
                false_abstention_rate=false_abs_rate,
                overall_gate_accuracy=overall_acc,
                chunks_checked=chunks_checked,
                rbac_leaks=rbac_leaks,
                degraded_count=degraded_count,
                answerable_min=min(answerable_scores) if answerable_scores else None,
                answerable_max=max(answerable_scores) if answerable_scores else None,
                abstain_min=min(abstain_scores) if abstain_scores else None,
                abstain_max=max(abstain_scores) if abstain_scores else None,
            )
        )
    return tuple(reports)
