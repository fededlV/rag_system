"""Pilot and final cases of the real golden dataset (S6.2)."""

from pathlib import Path

import pytest

from rag_system.evaluation.dataset import Split, load_dataset
from rag_system.evaluation.selection import CaseSelection, load_final_ids, select_cases

ROOT = Path(__file__).resolve().parents[2]
FINAL = ROOT / "evals/final_subset.json"
CASES = load_dataset(ROOT / "evals/dataset.jsonl")
PAIRS = (
    "company-offices",
    "priya-compensation",
    "avery-founder-salary",
    "drivesmart-contract-id",
    "contradiction-total-contracts",
    "temporal-techdrive-renewal",
    "missing-belvedere-start-date",
)


def test_final_subset_holds_the_approved_cases_of_every_answer_category() -> None:
    expected = {f"rep-{pair}-{language}" for pair in PAIRS for language in ("es", "en")}
    expected.add("rep-techdrive-carllm-tier-es")

    selected = select_cases(CASES, split="report", selection="final", final_subset=FINAL)

    assert len(load_final_ids(FINAL)) == len(selected) == 15
    assert {case.id for case in selected} == expected
    assert {case.expected_behavior for case in selected} == {"answer"}
    assert {case.category for case in selected} == {
        case.category
        for case in CASES
        if case.split == "report" and case.expected_behavior == "answer"
    }


def test_pilot_holds_the_approved_cases_in_two_languages_and_three_roles() -> None:
    selected = select_cases(CASES, split="calibration", selection="pilot", final_subset=FINAL)

    assert {case.id for case in selected} == {
        "cal-markellm-pricing-es",
        "cal-evergreen-contract-number-en",
        "cal-temporal-roadway-renewal-es",
        "cal-contradiction-carllm-count-en",
        "cal-company-restructuring-es",
    }
    assert {case.language for case in selected} == {"es", "en"}
    assert len({case.role for case in selected}) == 3


@pytest.mark.parametrize(("split", "count"), [("calibration", 16), ("report", 32)])
def test_all_cases_are_grouped_by_role(split: Split, count: int) -> None:
    selected = select_cases(CASES, split=split, selection="all", final_subset=FINAL)

    assert len(selected) == count
    roles = [case.role for case in selected]
    changes = sum(left != right for left, right in zip(roles, roles[1:], strict=False))
    assert changes == len(set(roles)) - 1


@pytest.mark.parametrize(("split", "selection"), [("report", "pilot"), ("calibration", "final")])
def test_selection_of_the_other_split_is_rejected(split: Split, selection: CaseSelection) -> None:
    with pytest.raises(ValueError, match=f"--cases {selection} requires --split"):
        select_cases(CASES, split=split, selection=selection, final_subset=FINAL)
