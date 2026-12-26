"""Unit tests for the golden dataset case schema (S1.4, S1.5)."""

from __future__ import annotations

import traceback
from datetime import date
from typing import Any

import pytest
from pydantic import ValidationError

from rag_system.domain import Role
from rag_system.evaluation.dataset import Case, DatasetError, Evidence, parse_case

SENTINEL = "SECRET_SALARY_999999_SENTINEL"


def _ev(doc_id: str = "company/about.md", quote: str = "Insurellm transforms.") -> dict[str, Any]:
    return {"doc_id": doc_id, "quote": quote}


def _case(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": "company-mission-es",
        "pair_id": "company-mission",
        "language": "es",
        "question": "Cual es la mision de Insurellm?",
        "role": "viewer",
        "category": "single_doc",
        "split": "report",
        "expected_behavior": "answer",
        "expected_answer": "Transformar la industria de seguros.",
        "evidence": [_ev()],
        "as_of_date": None,
        "note": None,
    }
    return {**base, **overrides}


def _abstain(**overrides: Any) -> dict[str, Any]:
    defaults: dict[str, Any] = {
        "category": "rbac_denied",
        "expected_behavior": "abstain",
        "expected_answer": None,
    }
    return _case(**{**defaults, **overrides})


def _no_answer(**overrides: Any) -> dict[str, Any]:
    defaults: dict[str, Any] = {
        "category": "no_answer",
        "evidence": [],
        "note": "Searched 'office pets' in company/about.md; absent.",
    }
    return _abstain(**{**defaults, **overrides})


def test_valid_case_is_immutable_and_derives_gold_doc_ids() -> None:
    case = parse_case(
        _case(
            category="multi_doc",
            evidence=[_ev("company/about.md", "A."), _ev("company/about.md", "B."), _ev("p.md")],
        )
    )
    assert isinstance(case, Case) and case.role is Role.VIEWER
    assert case.gold_doc_ids == frozenset({"company/about.md", "p.md"})
    assert isinstance(case.evidence, tuple) and all(isinstance(e, Evidence) for e in case.evidence)
    with pytest.raises(ValidationError):
        case.question = "changed"
    with pytest.raises(ValidationError):
        case.evidence[0].quote = "changed"


def test_valid_temporal_abstain_and_unverified_doc_id() -> None:
    d = date(2026, 6, 1)
    assert parse_case(_case(category="temporal", as_of_date="2026-06-01")).as_of_date == d
    assert parse_case(_case(category="temporal", as_of_date=d)).as_of_date == d
    assert parse_case(_abstain()).expected_answer is None
    assert parse_case(_no_answer()).gold_doc_ids == frozenset()
    unverified = parse_case(_case(evidence=[_ev("../outside/missing.md", "Ok.")]))
    assert unverified.gold_doc_ids == frozenset({"../outside/missing.md"})


@pytest.mark.parametrize(
    ("raw", "expected_field"),
    [
        (_case(id="Bad_ID"), "id"),
        (_case(id="trailing\n"), "id"),
        (_case(id=""), "id"),
        (_case(pair_id="Bad_Pair"), "pair_id"),
        (_case(language="fr"), "language"),
        (_case(question="   "), "question"),
        (_case(question=123), "question"),
        (_case(role="superuser"), "role"),
        (_case(category="unknown_cat"), "category"),
        (_case(split="test"), "split"),
        (_case(expected_behavior="refuse"), "expected_behavior"),
        (_case(category="rbac_denied", expected_behavior="answer"), "expected_behavior"),
        (_case(category="no_answer", expected_behavior="answer"), "expected_behavior"),
        (_case(expected_behavior="abstain", expected_answer=None), "expected_behavior"),
        (_case(expected_answer=None), "expected_answer"),
        (_case(expected_answer="   "), "expected_answer"),
        (_abstain(expected_answer="Should be null"), "expected_answer"),
        (_case(evidence=[]), "evidence"),
        (_no_answer(evidence=[_ev()]), "evidence"),
        (_case(evidence=[_ev(), _ev()]), "evidence"),
        (_case(evidence=[_ev("   ")]), "doc_id"),
        (_case(evidence=[_ev("company\\about.md")]), "doc_id"),
        (_case(evidence=[_ev("company/about\x00.md")]), "doc_id"),
        (_case(evidence=[_ev("company/about\n.md")]), "doc_id"),
        (_case(evidence=[_ev(quote="   ")]), "quote"),
        (_case(evidence=[_ev(quote="a" * 301)]), "quote"),
        (_case(evidence=[_ev(quote="line1\nline2")]), "quote"),
        (_case(evidence=[_ev(quote="line1\u2028line2")]), "quote"),
        (_case(evidence=[_ev(quote="line1\x85line2")]), "quote"),
        (_case(category="temporal", as_of_date=None), "as_of_date"),
        (_case(category="temporal", as_of_date="2026-02-30"), "as_of_date"),
        (_case(category="temporal", as_of_date="2026-01-01T00:00:00"), "as_of_date"),
        (_case(category="temporal", as_of_date=20260101), "as_of_date"),
        (_case(as_of_date="2026-06-01"), "as_of_date"),
        (_case(note="   "), "note"),
        (_no_answer(note=None), "note"),
        (_case(gold_doc_ids=["company/about.md"]), "unknown"),
    ],
)
def test_invalid_cases_are_rejected(raw: dict[str, Any], expected_field: str) -> None:
    with pytest.raises(DatasetError) as exc_info:
        parse_case(raw)
    assert expected_field in str(exc_info.value)


def test_sentinel_never_leaks_and_missing_field_rejected() -> None:
    fields = ("id", "pair_id", "language", "role", "category", "split", "expected_behavior")
    samples: list[dict[str, Any]] = [
        *(_case(**{f: SENTINEL}) for f in fields),
        _case(question=[SENTINEL]),
        _abstain(expected_answer=SENTINEL),
        _case(evidence=SENTINEL),
        _case(evidence=[_ev(f"bad\\{SENTINEL}")]),
        _case(evidence=[_ev(quote=f"{SENTINEL}\nline2")]),
        _case(evidence=[_ev(quote=SENTINEL * 20)]),
        _case(category="temporal", as_of_date=SENTINEL),
        _case(note=[SENTINEL]),
        _case(**{SENTINEL: SENTINEL}),
        _case(evidence=[{SENTINEL: SENTINEL, **_ev()}]),
    ]
    for raw in samples:
        with pytest.raises(DatasetError) as exc_info:
            parse_case(raw)
        exc = exc_info.value
        assert SENTINEL not in "".join(
            traceback.format_exception(type(exc), exc, exc.__traceback__)
        )
        assert exc.__cause__ is None and exc.__context__ is None

    missing = _case()
    del missing["note"]
    with pytest.raises(DatasetError, match="note"):
        parse_case(missing)
