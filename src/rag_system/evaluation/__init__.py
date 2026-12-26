"""Evaluation dataset models, loaders, and retrieval metrics."""

from __future__ import annotations

from rag_system.evaluation.dataset import (
    Case,
    Category,
    DatasetError,
    Evidence,
    EvidenceProblem,
    ExpectedBehavior,
    Language,
    Split,
    find_evidence_problems,
    load_dataset,
    parse_case,
)
from rag_system.evaluation.ir_metrics import (
    MetricSummary,
    RetrievalEvaluation,
    evaluate_retrieval,
    hit_rate_at_k,
    ndcg_at_k,
    precision_at_k,
    recall_at_k,
    reciprocal_rank,
)

__all__ = [
    "Case",
    "Category",
    "DatasetError",
    "Evidence",
    "EvidenceProblem",
    "ExpectedBehavior",
    "Language",
    "MetricSummary",
    "RetrievalEvaluation",
    "Split",
    "evaluate_retrieval",
    "find_evidence_problems",
    "hit_rate_at_k",
    "load_dataset",
    "ndcg_at_k",
    "parse_case",
    "precision_at_k",
    "recall_at_k",
    "reciprocal_rank",
]
