"""Unit tests for golden dataset structural and RBAC contract rules (S3.2-S3.6)."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from rag_system.evaluation.dataset import Case, parse_case
from tests.contract.dataset_rules import (
    EXPECTED_PAIR_COUNTS,
    check_answer_coverage,
    check_counts,
    check_pairs,
    check_rbac_access,
    check_rbac_counterparts,
    check_review_record,
)

SENTINEL = "SECRET_HR_COMPENSATION_999999"


def _pair(
    pair_id: str,
    role: str,
    category: str,
    split: str,
    docs: tuple[str, ...],
    q: tuple[str, str] | None = None,
) -> list[Case]:
    abstain = category in {"rbac_denied", "no_answer"}
    ev = [] if category == "no_answer" else [{"doc_id": d, "quote": f"Q {SENTINEL}."} for d in docs]
    q_es, q_en = q or (f"P {pair_id} {SENTINEL}", f"Q {pair_id} {SENTINEL}")
    cases: list[Case] = []
    for lang, text in (("es", q_es), ("en", q_en)):
        raw: dict[str, Any] = {
            "id": f"{pair_id}-{lang}",
            "pair_id": pair_id,
            "language": lang,
            "question": text,
            "role": role,
            "category": category,
            "split": split,
            "expected_behavior": "abstain" if abstain else "answer",
            "expected_answer": None if abstain else f"Ans {SENTINEL}",
            "evidence": ev,
            "as_of_date": "2026-06-01" if category == "temporal" else None,
            "note": f"Searched {SENTINEL}" if category == "no_answer" else None,
        }
        cases.append(parse_case(raw))
    return cases


def _valid_synthetic_dataset() -> list[Case]:
    cases: list[Case] = []
    specs: list[tuple[str, str, str, str, tuple[str, ...], tuple[str, str] | None]] = [
        ("rbac-1", "viewer", "rbac_denied", "calibration", ("contracts/c1.md",), ("c-es", "c-en")),
        ("rbac-2", "viewer", "rbac_denied", "report", ("employees/e1.md",), ("e-es", "e-en")),
        ("rbac-3", "sales", "rbac_denied", "report", ("employees/e2.md",), None),
        ("rbac-4", "hr", "rbac_denied", "report", ("contracts/c2.md",), None),
        ("s-cal", "sales", "single_doc", "calibration", ("contracts/c1.md",), ("c-es", "c-en")),
        ("s-rep-1", "hr", "single_doc", "report", ("employees/e1.md",), ("e-es", "e-en")),
        ("s-rep-2", "viewer", "single_doc", "report", ("company/a.md",), None),
        ("s-rep-3", "admin", "single_doc", "report", ("contracts/c3.md",), None),
        ("m-cal", "viewer", "multi_doc", "calibration", ("company/a.md", "products/p1.md"), None),
        ("m-rep-1", "sales", "multi_doc", "report", ("products/p1.md", "contracts/c4.md"), None),
        ("m-rep-2", "hr", "multi_doc", "report", ("company/b.md", "employees/e3.md"), None),
    ]
    for item in specs:
        cases.extend(_pair(*item))
    for cat, (cal_n, rep_n) in EXPECTED_PAIR_COUNTS.items():
        if cat in {"rbac_denied", "single_doc", "multi_doc"}:
            continue
        for i in range(cal_n):
            docs = () if cat == "no_answer" else ("company/a.md",)
            cases.extend(_pair(f"{cat.replace('_', '-')}-c{i}", "viewer", cat, "calibration", docs))
        for i in range(rep_n):
            docs = () if cat == "no_answer" else ("products/p2.md",)
            cases.extend(_pair(f"{cat.replace('_', '-')}-r{i}", "viewer", cat, "report", docs))
    return cases


def test_valid_synthetic_dataset_passes_all_rules() -> None:
    cases = _valid_synthetic_dataset()
    assert check_pairs(cases) == []
    assert check_counts(cases) == []
    assert check_rbac_access(cases) == []
    assert check_rbac_counterparts(cases) == []
    assert check_answer_coverage(cases) == []


def test_each_rule_rejects_violations_without_leaking_content() -> None:
    base = _valid_synthetic_dataset()

    p_problems = check_pairs(base[:-1])
    assert p_problems and all(SENTINEL not in msg for msg in p_problems)

    # S3.2: mismatched role, category, split, evidence, and as_of_date within a pair
    for field, override in (
        ("role", "admin"),
        ("category", "exact_term"),
        ("split", "calibration"),
        ("evidence", [{"doc_id": "company/other.md", "quote": f"Q {SENTINEL}."}]),
    ):
        es_c, en_c = _pair("mismatch", "viewer", "single_doc", "report", ("company/a.md",))
        mutated = parse_case({**en_c.model_dump(mode="json"), field: override})
        msgs = check_pairs([es_c, mutated])
        assert any(field in m for m in msgs) and all(SENTINEL not in m for m in msgs)
    t_es, t_en = _pair("tmis", "viewer", "temporal", "report", ("company/a.md",))
    t_mut = parse_case({**t_en.model_dump(mode="json"), "as_of_date": "2026-07-01"})
    t_msgs = check_pairs([t_es, t_mut])
    assert any("as_of_date" in m for m in t_msgs) and all(SENTINEL not in m for m in t_msgs)

    c_problems = check_counts(base[:-2])
    assert c_problems and all(SENTINEL not in msg for msg in c_problems)

    bad_access = [
        *_pair("bad-ans", "viewer", "single_doc", "report", ("employees/e9.md",)),
        *_pair("bad-rbac", "sales", "rbac_denied", "report", ("contracts/c9.md",)),
    ]
    a_problems = check_rbac_access(bad_access)
    assert len(a_problems) >= 3 and all(SENTINEL not in msg for msg in a_problems)

    no_counterparts = [c for c in base if c.pair_id not in {"s-cal", "s-rep-1"}]
    cp_problems = check_rbac_counterparts(no_counterparts)
    assert cp_problems and all(SENTINEL not in msg for msg in cp_problems)

    bad_cov = [
        *_pair("s2", "viewer", "single_doc", "report", ("company/a.md", "company/b.md")),
        *_pair("m1", "viewer", "multi_doc", "report", ("company/a.md",)),
        *_pair("t6", "viewer", "exact_term", "report", tuple(f"company/d{i}.md" for i in range(6))),
    ]
    cov_problems = check_answer_coverage(bad_cov)
    assert len(cov_problems) >= 5 and all(SENTINEL not in msg for msg in cov_problems)


def test_review_record_validation_s5_1_and_s5_2(tmp_path: Path) -> None:
    dataset = tmp_path / "dataset.jsonl"
    dataset.write_text('{"ok": true}\n', encoding="utf-8")
    digest = hashlib.sha256(dataset.read_bytes()).hexdigest()
    review = tmp_path / "dataset.review.yaml"

    # Missing record
    missing = check_review_record(review, dataset)
    assert missing and "new human review is required" in missing[0]

    # Valid record
    valid_yaml = f'sha256: "{digest}"\nreviewed_by: "Federico"\nreviewed_on: "2026-12-26"\n'
    review.write_text(valid_yaml, encoding="utf-8")
    assert check_review_record(review, dataset) == []

    # Malformed variants covering every S5.1 rule
    bad_variants = [
        f'sha256: "{digest}"\nreviewed_by: "Federico"\n',  # missing key
        f'sha256: "{digest}"\nreviewed_by: "Federico"\nreviewed_on: "2026-12-26"\nextra: 1\n',
        f'sha256: "{digest}"\nreviewed_by: "   "\nreviewed_on: "2026-12-26"\n',
        f'sha256: "{digest}"\nreviewed_by: "<pending>"\nreviewed_on: "2026-12-26"\n',
        f'sha256: "{digest}"\nreviewed_by: "Federico"\nreviewed_on: 2026-12-26\n',
        f'sha256: "{digest}"\nreviewed_by: "Federico"\nreviewed_on: 2026-02-30\n',
        f'sha256: "{digest}"\nreviewed_by: "Federico"\nreviewed_on: "2026-02-30"\n',
        f'sha256: "{digest.upper()}"\nreviewed_by: "Federico"\nreviewed_on: "2026-12-26"\n',
        'sha256: "not-a-digest"\nreviewed_by: "Federico"\nreviewed_on: "2026-12-26"\n',
        f'sha256: "{"0" * 64}"\nreviewed_by: "Federico"\nreviewed_on: "2026-12-26"\n',
        "- not-a-mapping\n",
        ": [malformed yaml\n",
    ]
    for variant in bad_variants:
        review.write_text(variant, encoding="utf-8")
        problems = check_review_record(review, dataset)
        assert problems and all("new human review is required" in p for p in problems)

    review.write_bytes(b"\xff\xfeinvalid-utf8")
    bad_utf8 = check_review_record(review, dataset)
    assert bad_utf8 and "new human review is required" in bad_utf8[0]
