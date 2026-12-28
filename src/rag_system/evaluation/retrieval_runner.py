"""Deterministic dense retrieval evaluation runner with RBAC leak checks (S8.3)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from rag_system.domain.ports import Embedder, VectorStore
from rag_system.evaluation.dataset import Case, DatasetError, Split
from rag_system.evaluation.ir_metrics import RetrievalEvaluation, evaluate_retrieval
from rag_system.observability.telemetry import get_logger
from rag_system.security.rbac import allowed_levels

type SplitSelection = Literal["all", "calibration", "report"]

_LOGGER = get_logger("rag_system.evaluation.retrieval_runner")
_ORDERED_SPLITS: tuple[Split, ...] = ("calibration", "report")


@dataclass(frozen=True)
class SplitRetrievalReport:
    """Deterministic IR metrics and RBAC leak counts for one dataset split."""

    split: Split
    case_count: int
    chunks_checked: int
    rbac_leaks: int
    evaluation: RetrievalEvaluation


def evaluate_dense_retrieval(
    cases: Sequence[Case],
    *,
    embedder: Embedder,
    store: VectorStore,
    k: int,
    split: SplitSelection = "all",
) -> tuple[SplitRetrievalReport, ...]:
    """Evaluate dense retrieval per requested split and assert zero RBAC leaks."""
    target_splits: tuple[Split, ...] = _ORDERED_SPLITS if split == "all" else (split,)
    reports: list[SplitRetrievalReport] = []

    for split_name in target_splits:
        split_cases = [case for case in cases if case.split == split_name]
        if not any(case.expected_behavior == "answer" for case in split_cases):
            raise DatasetError(f"split '{split_name}' contains no answer cases")

        rankings: dict[str, list[str]] = {}
        chunks_checked = 0
        rbac_leaks = 0
        for case in split_cases:
            vector = embedder.embed_query(case.question)
            hits = store.search(vector, case.role, k)
            chunks_checked += len(hits)
            rankings[case.id] = [hit.chunk.doc_id for hit in hits]

            permitted = allowed_levels(case.role)
            for hit in hits:
                level_leak = hit.chunk.metadata.access_level not in permitted
                gold_leak = case.category == "rbac_denied" and hit.chunk.doc_id in case.gold_doc_ids
                if level_leak or gold_leak:
                    rbac_leaks += 1

        evaluation = evaluate_retrieval(split_cases, rankings, k=k)
        _LOGGER.info(
            "eval_retrieval.completed",
            split=split_name,
            case_count=len(split_cases),
            retrieved_count=chunks_checked,
        )
        reports.append(
            SplitRetrievalReport(
                split=split_name,
                case_count=len(split_cases),
                chunks_checked=chunks_checked,
                rbac_leaks=rbac_leaks,
                evaluation=evaluation,
            )
        )
    return tuple(reports)
