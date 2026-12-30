"""Selects the cases of an evaluation run (S6.2)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from rag_system.domain.models import Role
from rag_system.evaluation.dataset import Case, DatasetError, Split

type CaseSelection = Literal["all", "pilot", "final"]

PILOT_IDS = (
    "cal-markellm-pricing-es",
    "cal-evergreen-contract-number-en",
    "cal-temporal-roadway-renewal-es",
    "cal-contradiction-carllm-count-en",
    "cal-company-restructuring-es",
)
_REQUIRED_SPLIT: dict[str, Split] = {"pilot": "calibration", "final": "report"}


def check_selection(split: Split, selection: CaseSelection) -> None:
    """Raise `ValueError` if the selection belongs to the other split."""
    required = _REQUIRED_SPLIT.get(selection, split)
    if split != required:
        raise ValueError(f"--cases {selection} requires --split {required}")


def select_cases(
    cases: Sequence[Case], *, split: Split, selection: CaseSelection, final_subset: Path
) -> tuple[Case, ...]:
    """Return the cases grouped by role, so that the baseline reuses its cached prefixes."""
    check_selection(split, selection)
    selected = [case for case in cases if case.split == split]
    if selection != "all":
        ids = PILOT_IDS if selection == "pilot" else load_final_ids(final_subset)
        by_id = {case.id: case for case in selected if case.expected_behavior == "answer"}
        unknown = [case_id for case_id in ids if case_id not in by_id]
        if unknown:
            raise DatasetError(
                f"--cases {selection}: not an answer case of '{split}': {', '.join(unknown)}"
            )
        selected = [case for case in selected if case.id in ids]
    if not selected:
        raise DatasetError(f"split '{split}' contains no cases")
    order = list(Role)
    return tuple(sorted(selected, key=lambda case: order.index(case.role)))


def load_final_ids(path: Path) -> tuple[str, ...]:
    """Read the JSON list of the final subset."""
    try:
        ids = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise DatasetError(f"{path}: cannot be read ({type(error).__name__})") from None
    if (
        not isinstance(ids, list)
        or not ids
        or not all(isinstance(case_id, str) for case_id in ids)
        or len(set(ids)) != len(ids)
    ):
        raise DatasetError(f"{path}: expected a JSON list of unique case IDs")
    return tuple(ids)


def case_ids_sha256(cases: Sequence[Case]) -> str:
    """Return the digest of the case IDs in the order of the run."""
    return hashlib.sha256("\n".join(case.id for case in cases).encode("utf-8")).hexdigest()
