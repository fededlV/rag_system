"""Unit tests for the JSONL golden dataset loader (S1.1-S1.4)."""

from __future__ import annotations

import json
import traceback
from pathlib import Path
from typing import Any

import pytest

from rag_system.evaluation.dataset import Case, DatasetError, load_dataset

SENTINEL = "SECRET_SALARY_999999_SENTINEL"


def _row(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": "case-one-es",
        "pair_id": "case-one",
        "language": "es",
        "question": "Pregunta?",
        "role": "viewer",
        "category": "single_doc",
        "split": "report",
        "expected_behavior": "answer",
        "expected_answer": "Respuesta.",
        "evidence": [{"doc_id": "company/about.md", "quote": "Insurellm transforms."}],
        "as_of_date": None,
        "note": None,
    }
    return {**base, **overrides}


def _jsonl(*lines: str) -> str:
    return "\n".join(lines) + "\n"


def test_load_valid_dataset_preserves_order_and_immutability(tmp_path: Path) -> None:
    path = tmp_path / "dataset.jsonl"
    first = _row(id="alpha-es", pair_id="alpha", language="es")
    second = _row(id="alpha-en", pair_id="alpha", language="en")
    path.write_text(_jsonl(json.dumps(first), json.dumps(second)), encoding="utf-8")

    cases = load_dataset(path)
    assert isinstance(cases, tuple)
    assert [c.id for c in cases] == ["alpha-es", "alpha-en"]
    assert all(isinstance(c, Case) for c in cases)


def test_missing_empty_and_non_utf8_files_raise_dataset_error(tmp_path: Path) -> None:
    missing = tmp_path / "missing.jsonl"
    with pytest.raises(DatasetError) as exc_info:
        load_dataset(missing)
    assert "missing.jsonl" in str(exc_info.value)
    assert "No such file" in str(exc_info.value)

    empty = tmp_path / "empty.jsonl"
    empty.write_text("", encoding="utf-8")
    with pytest.raises(DatasetError) as exc_info:
        load_dataset(empty)
    assert "empty.jsonl" in str(exc_info.value)
    assert "empty" in str(exc_info.value)

    bad_utf8 = tmp_path / "bad.jsonl"
    bad_utf8.write_bytes(b"\xff\xfe\x00invalid")
    with pytest.raises(DatasetError) as exc_info:
        load_dataset(bad_utf8)
    assert "bad.jsonl" in str(exc_info.value)
    assert "UTF-8" in str(exc_info.value)


def test_single_error_reports_every_defective_line_and_field(tmp_path: Path) -> None:
    path = tmp_path / "defects.jsonl"
    valid = json.dumps(_row(id="ok-es", pair_id="ok"))
    dup_key = valid[:-1] + ', "note": null}'
    unknown_field = json.dumps(_row(id="unk-es", pair_id="unk", extra_x=1))
    missing_field_obj = _row(id="miss-es", pair_id="miss")
    del missing_field_obj["question"]
    bad_rule = json.dumps(_row(id="rule-es", pair_id="rule", role="boss"))
    dup_id = json.dumps(_row(id="ok-es", pair_id="ok-2"))

    path.write_text(
        _jsonl(
            valid,  # line 1: ok
            "{not valid json",  # line 2: malformed JSON
            '["not", "an", "object"]',  # line 3: not an object
            dup_key,  # line 4: repeated key (known: note)
            "   ",  # line 5: blank line
            unknown_field,  # line 6: unknown field
            json.dumps(missing_field_obj),  # line 7: missing field (question)
            bad_rule,  # line 8: bad value (role)
            dup_id,  # line 9: repeated id
        ),
        encoding="utf-8",
    )

    with pytest.raises(DatasetError) as exc_info:
        load_dataset(path)
    msg = str(exc_info.value)
    for line_no in (2, 3, 4, 5, 6, 7, 8, 9):
        assert f"line {line_no}:" in msg
    assert "line 1:" not in msg
    assert "note" in msg
    assert "question" in msg
    assert "role" in msg
    assert "id" in msg


@pytest.mark.parametrize(
    "bad_line",
    [
        f'{{"broken": "{SENTINEL}"',
        json.dumps([SENTINEL]),
        json.dumps(SENTINEL),
        '{"' + SENTINEL + '": 1, "' + SENTINEL + '": 2}',
        json.dumps(_row(**{SENTINEL: SENTINEL})),
        json.dumps(_row(id=SENTINEL)),
        json.dumps(_row(role=SENTINEL)),
        json.dumps(_row(category=SENTINEL)),
        json.dumps(_row(category="temporal", as_of_date=SENTINEL)),
        json.dumps(_row(evidence=[{"doc_id": f"bad\\{SENTINEL}", "quote": "Ok."}])),
        json.dumps(_row(evidence=[{"doc_id": "company/about.md", "quote": f"{SENTINEL}\nbreak"}])),
    ],
)
def test_sentinel_never_leaks_across_all_loader_defects(tmp_path: Path, bad_line: str) -> None:
    path = tmp_path / "sentinel.jsonl"
    path.write_text(_jsonl(bad_line), encoding="utf-8")

    with pytest.raises(DatasetError) as exc_info:
        load_dataset(path)
    exc = exc_info.value
    formatted = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    assert SENTINEL not in formatted
    assert exc.__cause__ is None
    assert exc.__context__ is None


def test_duplicate_id_sentinel_does_not_leak(tmp_path: Path) -> None:
    slug_sentinel = "secret-salary-999999-sentinel"
    path = tmp_path / "dup.jsonl"
    line = json.dumps(_row(id=slug_sentinel))
    path.write_text(_jsonl(line, line), encoding="utf-8")

    with pytest.raises(DatasetError) as exc_info:
        load_dataset(path)
    assert "line 2:" in str(exc_info.value)
    assert "id" in str(exc_info.value)
    assert slug_sentinel not in str(exc_info.value)


def test_duplicate_id_after_defective_line_and_unparseable_json_limits(tmp_path: Path) -> None:
    path = tmp_path / "edge.jsonl"
    bad_first = json.dumps(_row(id="shared-id", role="boss"))
    valid_second = json.dumps(_row(id="shared-id"))
    dup_key_first = json.dumps(_row(id="dup-key-id"))[:-1] + ', "note": null}'
    valid_dup_key_second = json.dumps(_row(id="dup-key-id"))
    huge_int = '{"a": ' + ("9" * 4500) + "}"
    deep_nest = ("[" * 1200) + ("]" * 1200)
    path.write_text(
        _jsonl(bad_first, valid_second, dup_key_first, valid_dup_key_second, huge_int, deep_nest),
        encoding="utf-8",
    )

    with pytest.raises(DatasetError) as exc_info:
        load_dataset(path)
    msg = str(exc_info.value)
    for line_no in (1, 2, 3, 4, 5, 6):
        assert f"line {line_no}:" in msg
    assert "role" in msg
    assert "repeated key" in msg
    assert "duplicate id" in msg
