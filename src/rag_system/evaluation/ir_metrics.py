"""Deterministic document-level retrieval metrics and dataset aggregation (S4)."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from types import MappingProxyType

from rag_system.evaluation.dataset import Case, Category, Language


def _require_gold(gold: AbstractSet[str]) -> None:
    if not gold:
        raise ValueError("gold must not be empty")


def _require_k(k: int) -> None:
    if k < 1:
        raise ValueError("k must be at least 1")


def recall_at_k(ranking: Sequence[str], gold: AbstractSet[str], k: int) -> float:
    """Distinct gold documents in the first `k` positions, divided by `|gold|`."""
    _require_gold(gold)
    _require_k(k)
    found = {doc_id for doc_id in ranking[:k] if doc_id in gold}
    return len(found) / len(gold)


def precision_at_k(ranking: Sequence[str], gold: AbstractSet[str], k: int) -> float:
    """Relevant positions in the first `k` slots, divided by `k`."""
    _require_gold(gold)
    _require_k(k)
    hits = sum(1 for doc_id in ranking[:k] if doc_id in gold)
    return hits / k


def hit_rate_at_k(ranking: Sequence[str], gold: AbstractSet[str], k: int) -> float:
    """`1.0` if any of the first `k` positions is in `gold`, else `0.0`."""
    _require_gold(gold)
    _require_k(k)
    return 1.0 if any(doc_id in gold for doc_id in ranking[:k]) else 0.0


def reciprocal_rank(ranking: Sequence[str], gold: AbstractSet[str]) -> float:
    """`1 / position` of the first gold document in the whole ranking, else `0.0`."""
    _require_gold(gold)
    for position, doc_id in enumerate(ranking, start=1):
        if doc_id in gold:
            return 1.0 / position
    return 0.0


def ndcg_at_k(ranking: Sequence[str], gold: AbstractSet[str], k: int) -> float:
    """Binary nDCG@k counting only the first occurrence of each gold document."""
    _require_gold(gold)
    _require_k(k)
    seen: set[str] = set()
    dcg = 0.0
    for position, doc_id in enumerate(ranking[:k], start=1):
        if doc_id in gold and doc_id not in seen:
            seen.add(doc_id)
            dcg += 1.0 / math.log2(position + 1)
    idcg = sum(1.0 / math.log2(position + 1) for position in range(1, min(len(gold), k) + 1))
    return dcg / idcg


@dataclass(frozen=True)
class MetricSummary:
    """Unweighted mean retrieval metrics over a group of `answer` cases."""

    count: int
    recall: float
    precision: float
    hit_rate: float
    mrr: float
    ndcg: float


@dataclass(frozen=True)
class RetrievalEvaluation:
    """Aggregated retrieval evaluation across overall, language, and category."""

    k: int
    overall: MetricSummary
    by_language: Mapping[Language, MetricSummary]
    by_category: Mapping[Category, MetricSummary]
    recall_gap: float | None


def _summarize(scores: Sequence[tuple[float, float, float, float, float]]) -> MetricSummary:
    count = len(scores)
    return MetricSummary(
        count=count,
        recall=sum(s[0] for s in scores) / count,
        precision=sum(s[1] for s in scores) / count,
        hit_rate=sum(s[2] for s in scores) / count,
        mrr=sum(s[3] for s in scores) / count,
        ndcg=sum(s[4] for s in scores) / count,
    )


def evaluate_retrieval(
    cases: Sequence[Case],
    rankings: Mapping[str, Sequence[str]],
    k: int,
) -> RetrievalEvaluation:
    """Evaluate rankings over `answer` cases and group by language and category."""
    _require_k(k)

    seen_ids: set[str] = set()
    duplicate_ids: list[str] = []
    for case in cases:
        if case.id in seen_ids:
            duplicate_ids.append(case.id)
        seen_ids.add(case.id)
    if duplicate_ids:
        raise ValueError(f"duplicate case ids: {', '.join(sorted(set(duplicate_ids)))}")

    unknown_ids = sorted(case_id for case_id in rankings if case_id not in seen_ids)
    if unknown_ids:
        raise ValueError(f"rankings contain unknown case ids: {', '.join(unknown_ids)}")

    answer_cases = [case for case in cases if case.expected_behavior == "answer"]
    if not answer_cases:
        raise ValueError("cases must include at least one answer case")

    missing_ids = sorted(case.id for case in answer_cases if case.id not in rankings)
    if missing_ids:
        raise ValueError(f"rankings missing answer case ids: {', '.join(missing_ids)}")

    overall_scores: list[tuple[float, float, float, float, float]] = []
    lang_scores: dict[Language, list[tuple[float, float, float, float, float]]] = defaultdict(list)
    cat_scores: dict[Category, list[tuple[float, float, float, float, float]]] = defaultdict(list)

    for case in answer_cases:
        ranking = rankings[case.id]
        gold = case.gold_doc_ids
        score = (
            recall_at_k(ranking, gold, k),
            precision_at_k(ranking, gold, k),
            hit_rate_at_k(ranking, gold, k),
            reciprocal_rank(ranking, gold),
            ndcg_at_k(ranking, gold, k),
        )
        overall_scores.append(score)
        lang_scores[case.language].append(score)
        cat_scores[case.category].append(score)

    by_language: dict[Language, MetricSummary] = {
        lang: _summarize(scores) for lang, scores in lang_scores.items()
    }
    by_category: dict[Category, MetricSummary] = {
        cat: _summarize(scores) for cat, scores in cat_scores.items()
    }
    recall_gap: float | None = None
    if "es" in by_language and "en" in by_language:
        recall_gap = abs(by_language["es"].recall - by_language["en"].recall)

    return RetrievalEvaluation(
        k=k,
        overall=_summarize(overall_scores),
        by_language=MappingProxyType(by_language),
        by_category=MappingProxyType(by_category),
        recall_gap=recall_gap,
    )
