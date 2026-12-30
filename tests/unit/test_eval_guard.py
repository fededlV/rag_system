"""Permission guard and errors of the case selection (S6.1, S6.2)."""

from pathlib import Path
from typing import Any

import pytest

from rag_system.evaluation.dataset import Case, DatasetError, parse_case
from rag_system.evaluation.guard import count_unauthorized
from rag_system.evaluation.selection import case_ids_sha256, select_cases
from tests.fakes import make_chunk


def make_case(case_id: str = "case-es", **changes: Any) -> Case:
    data: dict[str, Any] = {
        "id": case_id,
        "pair_id": "pair",
        "language": "es",
        "question": "¿Cuánto cuesta el plan?",
        "role": "viewer",
        "category": "single_doc",
        "split": "report",
        "expected_behavior": "answer",
        "expected_answer": "Mil dólares.",
        "evidence": [{"doc_id": "products/a.md", "quote": "$1,000"}],
        "as_of_date": None,
        "note": None,
        **changes,
    }
    if data["category"] in ("rbac_denied", "no_answer"):
        data.update(expected_behavior="abstain", expected_answer=None)
    return parse_case(data)


@pytest.mark.parametrize(
    ("role", "level", "count"),
    [
        ("viewer", "public", 0),
        ("viewer", "sales", 1),
        ("sales", "hr_confidential", 1),
        ("hr", "sales", 1),
        ("hr", "hr_confidential", 0),
        ("admin", "hr_confidential", 0),
    ],
)
def test_chunk_of_a_forbidden_level_is_unauthorized(role: str, level: str, count: int) -> None:
    chunks = [make_chunk("x/b.md"), make_chunk("x/c.md", access_level=level)]

    assert count_unauthorized(make_case(role=role), chunks) == count


def test_denied_gold_document_is_unauthorized_even_with_a_permitted_level() -> None:
    gold = make_chunk("products/a.md")

    assert count_unauthorized(make_case(category="rbac_denied"), [gold]) == 1
    assert count_unauthorized(make_case(), [gold]) == 0


@pytest.mark.parametrize("content", [None, "no json", "{}", "[]", "[1]", '["a", "a"]'])
def test_invalid_final_subset_is_rejected(tmp_path: Path, content: str | None) -> None:
    path = tmp_path / "final.json"
    if content is not None:
        path.write_text(content, encoding="utf-8")

    with pytest.raises(DatasetError, match="final.json"):
        select_cases([make_case()], split="report", selection="final", final_subset=path)


def test_final_subset_accepts_only_answer_cases_of_the_split(tmp_path: Path) -> None:
    path = tmp_path / "final.json"
    path.write_text('["one", "two"]', encoding="utf-8")
    cases = [make_case("one"), make_case("two", category="rbac_denied")]

    with pytest.raises(DatasetError, match="'report': two"):
        select_cases(cases, split="report", selection="final", final_subset=path)


def test_split_without_cases_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(DatasetError, match="no cases"):
        select_cases([make_case()], split="calibration", selection="all", final_subset=tmp_path)


def test_hash_depends_on_the_order_of_the_cases() -> None:
    one, two = make_case("one"), make_case("two")

    assert case_ids_sha256([one, two]) != case_ids_sha256([two, one])
