"""Contract rule checks for the golden dataset (S3.2-S3.6).

Declares the access matrix of A5 as its own literal table and returns only
identifier- and field-based problems so CI output never leaks case content.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict
from collections.abc import Sequence
from datetime import date
from pathlib import Path

import yaml

from rag_system.evaluation.dataset import Case

_SHA256_RE = re.compile(r"^[0-9a-f]{64}\Z")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\Z")
_REVIEW_KEYS = frozenset({"sha256", "reviewed_by", "reviewed_on"})

# Literal access matrix (A5), intentionally separate from application code.
ACCESS_MATRIX: dict[str, frozenset[str]] = {
    "viewer": frozenset({"company", "products"}),
    "sales": frozenset({"company", "products", "contracts"}),
    "hr": frozenset({"company", "products", "employees"}),
    "admin": frozenset({"company", "products", "contracts", "employees"}),
}

ALL_FOLDERS: frozenset[str] = frozenset({"company", "products", "contracts", "employees"})
ALL_ROLES: frozenset[str] = frozenset({"viewer", "sales", "hr", "admin"})

# (calibration_pairs, report_pairs) per category (S3.3).
EXPECTED_PAIR_COUNTS: dict[str, tuple[int, int]] = {
    "single_doc": (1, 3),
    "multi_doc": (1, 2),
    "exact_term": (1, 3),
    "rbac_denied": (1, 3),
    "no_answer": (1, 2),
    "contradiction": (1, 1),
    "temporal": (1, 1),
    "missing_data": (1, 1),
}

EXPECTED_RBAC_COMBINATIONS: frozenset[tuple[str, str]] = frozenset(
    {
        ("viewer", "contracts"),
        ("viewer", "employees"),
        ("sales", "employees"),
        ("hr", "contracts"),
    }
)


def _folder_of(doc_id: str) -> str:
    return doc_id.split("/", 1)[0]


def _can_read(role: str, doc_id: str) -> bool:
    return _folder_of(doc_id) in ACCESS_MATRIX.get(role, frozenset())


def check_pairs(cases: Sequence[Case]) -> list[str]:
    """S3.2: 24 ES/EN pairs with matching role, category, split, evidence, as_of_date."""
    grouped: dict[str, list[Case]] = defaultdict(list)
    for case in cases:
        grouped[case.pair_id].append(case)

    problems: list[str] = []
    if len(grouped) != 24:
        problems.append(f"pair_id: expected 24 pairs, found {len(grouped)}")

    for pair_id, members in sorted(grouped.items()):
        langs = sorted(c.language for c in members)
        if langs != ["en", "es"]:
            problems.append(f"{pair_id}: language: expected ['en', 'es'], found {langs}")
            continue
        first, second = members[0], members[1]
        for field in ("role", "category", "split", "evidence", "as_of_date"):
            if getattr(first, field) != getattr(second, field):
                problems.append(f"{pair_id}: {field}: mismatch between es and en cases")
    return problems


def check_counts(cases: Sequence[Case]) -> list[str]:
    """S3.3: exact pair counts by category and split."""
    by_pair: dict[str, Case] = {}
    for case in cases:
        by_pair.setdefault(case.pair_id, case)

    counts: Counter[tuple[str, str]] = Counter((c.category, c.split) for c in by_pair.values())
    problems: list[str] = []
    for category, (exp_cal, exp_rep) in EXPECTED_PAIR_COUNTS.items():
        got_cal = counts[(category, "calibration")]
        got_rep = counts[(category, "report")]
        if got_cal != exp_cal:
            problems.append(
                f"category={category}, split=calibration: expected {exp_cal} pairs, found {got_cal}"
            )
        if got_rep != exp_rep:
            problems.append(
                f"category={category}, split=report: expected {exp_rep} pairs, found {got_rep}"
            )
    return problems


def check_rbac_access(cases: Sequence[Case]) -> list[str]:
    """S3.4: role access consistency and exact 4 forbidden role/folder pairs."""
    problems: list[str] = []
    rbac_pairs: dict[str, Case] = {}

    for case in cases:
        role = case.role.value
        if case.expected_behavior == "answer":
            for doc_id in sorted(case.gold_doc_ids):
                if not _can_read(role, doc_id):
                    problems.append(f"{case.id}: role={role} cannot read {doc_id}")
        elif case.category == "rbac_denied":
            rbac_pairs.setdefault(case.pair_id, case)
            for doc_id in sorted(case.gold_doc_ids):
                if _can_read(role, doc_id):
                    problems.append(f"{case.id}: role={role} unexpectedly allowed for {doc_id}")

    observed: list[tuple[str, str]] = []
    for pair_id, case in sorted(rbac_pairs.items()):
        folders = {_folder_of(doc_id) for doc_id in case.gold_doc_ids}
        if len(folders) != 1:
            problems.append(f"{pair_id}: evidence: rbac_denied pair must target one folder")
            continue
        observed.append((case.role.value, next(iter(folders))))

    if Counter(observed) != Counter(EXPECTED_RBAC_COMBINATIONS):
        problems.append(
            "rbac_denied: role/folder combinations must cover "
            f"{sorted(EXPECTED_RBAC_COMBINATIONS)}, found {sorted(observed)}"
        )
    return problems


def check_rbac_counterparts(cases: Sequence[Case]) -> list[str]:
    """S3.5: at least 2 rbac_denied pairs have matching permitted answer counterparts."""
    answer_cases = [
        c
        for c in cases
        if c.expected_behavior == "answer"
        and all(_can_read(c.role.value, d) for d in c.gold_doc_ids)
    ]
    rbac_by_pair: dict[str, list[Case]] = defaultdict(list)
    for case in cases:
        if case.category == "rbac_denied":
            rbac_by_pair[case.pair_id].append(case)

    matched_pairs = 0
    for members in rbac_by_pair.values():
        langs = {c.language for c in members}
        if langs != {"es", "en"}:
            continue
        if all(
            any(
                ans.language == denied.language
                and ans.split == denied.split
                and ans.question == denied.question
                and ans.evidence == denied.evidence
                for ans in answer_cases
            )
            for denied in members
        ):
            matched_pairs += 1

    if matched_pairs < 2:
        return [f"rbac_denied: need >= 2 pairs with permitted counterparts, found {matched_pairs}"]
    return []


def check_answer_coverage(cases: Sequence[Case]) -> list[str]:
    """S3.6: gold doc counts (1-5, single=1, multi>=2) and report folder/role coverage."""
    problems: list[str] = []
    report_folders: set[str] = set()
    report_roles: set[str] = set()

    for case in cases:
        if case.expected_behavior != "answer":
            continue
        n_docs = len(case.gold_doc_ids)
        if not 1 <= n_docs <= 5:
            problems.append(f"{case.id}: evidence: expected 1..5 distinct docs, found {n_docs}")
        if case.category == "single_doc" and n_docs != 1:
            problems.append(f"{case.id}: evidence: single_doc must have 1 doc, found {n_docs}")
        if case.category == "multi_doc" and n_docs < 2:
            problems.append(f"{case.id}: evidence: multi_doc must have >=2 docs, found {n_docs}")
        if case.split == "report":
            report_roles.add(case.role.value)
            report_folders.update(_folder_of(d) for d in case.gold_doc_ids)

    missing_folders = sorted(ALL_FOLDERS - report_folders)
    if missing_folders:
        problems.append(f"split=report: missing folders in answer cases: {missing_folders}")
    missing_roles = sorted(ALL_ROLES - report_roles)
    if missing_roles:
        problems.append(f"split=report: missing roles in answer cases: {missing_roles}")
    return problems


def check_review_record(review_path: Path, dataset_path: Path) -> list[str]:
    """S5.1 / S5.2: validate the human review YAML record and its SHA-256 binding."""
    hint = "a new human review is required"
    if not review_path.is_file():
        return [f"{review_path.name}: missing review record; {hint}"]
    try:
        raw_text = review_path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return [f"{review_path.name}: unreadable or non-UTF-8 review record; {hint}"]
    try:
        data = yaml.safe_load(raw_text)
    except (yaml.YAMLError, ValueError):
        return [f"{review_path.name}: malformed YAML; {hint}"]
    if not isinstance(data, dict):
        return [f"{review_path.name}: expected a YAML mapping; {hint}"]

    problems: list[str] = []
    if set(data) != _REVIEW_KEYS:
        problems.append(f"{review_path.name}: keys must be {sorted(_REVIEW_KEYS)}; {hint}")
        return problems

    sha256 = data["sha256"]
    expected_sha256 = hashlib.sha256(dataset_path.read_bytes()).hexdigest()
    if not isinstance(sha256, str) or not _SHA256_RE.match(sha256):
        problems.append(f"{review_path.name}: sha256: invalid lowercase hex digest; {hint}")
    elif sha256 != expected_sha256:
        problems.append(f"{review_path.name}: sha256: dataset hash mismatch; {hint}")

    reviewed_by = data["reviewed_by"]
    if (
        not isinstance(reviewed_by, str)
        or not reviewed_by.strip()
        or "<" in reviewed_by
        or ">" in reviewed_by
    ):
        problems.append(f"{review_path.name}: reviewed_by: invalid reviewer name; {hint}")

    reviewed_on = data["reviewed_on"]
    if not isinstance(reviewed_on, str) or not _ISO_DATE_RE.match(reviewed_on):
        problems.append(
            f"{review_path.name}: reviewed_on: must be a quoted YYYY-MM-DD string; {hint}"
        )
    else:
        try:
            date.fromisoformat(reviewed_on)
        except ValueError:
            problems.append(f"{review_path.name}: reviewed_on: invalid calendar date; {hint}")
    return problems
