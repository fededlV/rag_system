"""Deterministic retrieval evaluation runner with RBAC leak and latency checks (S8.3)."""

from __future__ import annotations

import math
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from rag_system.domain.ports import Embedder, VectorStore
from rag_system.evaluation.dataset import Case, DatasetError, Split
from rag_system.evaluation.ir_metrics import RetrievalEvaluation, evaluate_retrieval
from rag_system.observability.telemetry import get_logger
from rag_system.retrieval.hybrid import HybridRetriever
from rag_system.security.rbac import allowed_levels

type SplitSelection = Literal["all", "calibration", "report"]

_LOGGER = get_logger("rag_system.evaluation.retrieval_runner")
_ORDERED_SPLITS: tuple[Split, ...] = ("calibration", "report")


@dataclass(frozen=True)
class SplitRetrievalReport:
    """Deterministic IR metrics, latency stats, and RBAC leak counts for one split."""

    split: Split
    case_count: int
    chunks_checked: int
    rbac_leaks: int
    evaluation: RetrievalEvaluation
    p50_ms: float = 0.0
    p95_ms: float = 0.0
    mean_ms: float = 0.0
    degraded_count: int = 0


def linear_percentile(samples: Sequence[float], percentile: float) -> float:
    """Return the linear-interpolated percentile (matching `numpy.percentile`)."""
    if not samples:
        return 0.0
    ordered = sorted(samples)
    pos = (percentile / 100.0) * (len(ordered) - 1)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    return ordered[lo] + (pos - lo) * (ordered[hi] - ordered[lo])


def evaluate_retrieval_pipeline(
    cases: Sequence[Case],
    *,
    retriever: HybridRetriever,
    k: int,
    split: SplitSelection = "all",
) -> tuple[SplitRetrievalReport, ...]:
    """Evaluate a `HybridRetriever` per requested split, measuring latency and RBAC leaks."""
    target_splits: tuple[Split, ...] = _ORDERED_SPLITS if split == "all" else (split,)
    reports: list[SplitRetrievalReport] = []

    for split_name in target_splits:
        split_cases = [case for case in cases if case.split == split_name]
        if not any(case.expected_behavior == "answer" for case in split_cases):
            raise DatasetError(f"split '{split_name}' contains no answer cases")

        rankings: dict[str, list[str]] = {}
        chunks_checked = 0
        rbac_leaks = 0
        degraded_count = 0
        latencies_ms: list[float] = []

        for case in split_cases:
            t0 = time.perf_counter()
            result = retriever.retrieve(case.question, case.role, top_k=k)
            latencies_ms.append((time.perf_counter() - t0) * 1000.0)

            if result.degraded:
                degraded_count += 1

            hits = result.hits
            chunks_checked += len(hits)
            rankings[case.id] = [hit.chunk.doc_id for hit in hits]

            permitted = allowed_levels(case.role)
            for hit in hits:
                level_leak = hit.chunk.metadata.access_level not in permitted
                gold_leak = case.category == "rbac_denied" and hit.chunk.doc_id in case.gold_doc_ids
                if level_leak or gold_leak:
                    rbac_leaks += 1

        evaluation = evaluate_retrieval(split_cases, rankings, k=k)
        p50_ms = linear_percentile(latencies_ms, 50.0)
        p95_ms = linear_percentile(latencies_ms, 95.0)
        mean_ms = sum(latencies_ms) / len(latencies_ms) if latencies_ms else 0.0

        _LOGGER.info(
            "eval_retrieval.completed",
            split=split_name,
            case_count=len(split_cases),
            retrieved_count=chunks_checked,
            p50_ms=round(p50_ms, 3),
            p95_ms=round(p95_ms, 3),
        )
        reports.append(
            SplitRetrievalReport(
                split=split_name,
                case_count=len(split_cases),
                chunks_checked=chunks_checked,
                rbac_leaks=rbac_leaks,
                evaluation=evaluation,
                p50_ms=p50_ms,
                p95_ms=p95_ms,
                mean_ms=mean_ms,
                degraded_count=degraded_count,
            )
        )
    return tuple(reports)


def evaluate_dense_retrieval(
    cases: Sequence[Case],
    *,
    embedder: Embedder,
    store: VectorStore,
    k: int,
    split: SplitSelection = "all",
) -> tuple[SplitRetrievalReport, ...]:
    """Backward-compatible helper evaluating dense-only retrieval."""
    retriever = HybridRetriever(embedder, store, mode="dense")
    return evaluate_retrieval_pipeline(cases, retriever=retriever, k=k, split=split)
