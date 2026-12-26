"""Contract tests for the committed golden dataset (S3.1-S3.6)."""

from __future__ import annotations

from pathlib import Path

from rag_system.evaluation.dataset import find_evidence_problems, load_dataset
from tests.contract.dataset_rules import (
    check_answer_coverage,
    check_counts,
    check_pairs,
    check_rbac_access,
    check_rbac_counterparts,
    check_review_record,
)

ROOT = Path(__file__).resolve().parents[2]
DATASET_PATH = ROOT / "evals" / "dataset.jsonl"
REVIEW_PATH = ROOT / "evals" / "dataset.review.yaml"
CORPUS_DIR = ROOT / "knowledge-base"


def test_golden_dataset_loads_and_matches_corpus() -> None:
    cases = load_dataset(DATASET_PATH)
    evidence_problems = [str(p) for p in find_evidence_problems(cases, CORPUS_DIR)]
    assert evidence_problems == []


def test_golden_dataset_satisfies_structural_and_rbac_rules() -> None:
    cases = load_dataset(DATASET_PATH)
    assert check_pairs(cases) == []
    assert check_counts(cases) == []
    assert check_rbac_access(cases) == []
    assert check_rbac_counterparts(cases) == []
    assert check_answer_coverage(cases) == []


def test_golden_dataset_has_valid_human_review_record() -> None:
    assert check_review_record(REVIEW_PATH, DATASET_PATH) == []
