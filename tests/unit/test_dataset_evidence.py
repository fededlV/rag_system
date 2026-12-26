"""Unit tests for corpus evidence verification (S2.1-S2.3)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from rag_system.evaluation.dataset import Case, DatasetError, find_evidence_problems, parse_case

SENTINEL = "SECRET_QUOTE_SALARY_999999"


def _make_case(case_id: str, evidence: list[dict[str, str]]) -> Case:
    raw: dict[str, Any] = {
        "id": case_id,
        "pair_id": case_id,
        "language": "en",
        "question": "Question?",
        "role": "viewer",
        "category": "single_doc",
        "split": "report",
        "expected_behavior": "answer",
        "expected_answer": "Answer.",
        "evidence": evidence,
        "as_of_date": None,
        "note": None,
    }
    return parse_case(raw)


def _setup_corpus(tmp_path: Path) -> tuple[Path, Path]:
    corpus = tmp_path / "corpus"
    (corpus / "company").mkdir(parents=True)
    (corpus / "company" / "about.md").write_text(
        "Insurellm was founded in 2015.\nRepeated line.\nRepeated line.\n",
        encoding="utf-8",
    )
    (corpus / "company" / "notes.txt").write_text("Not a markdown file.\n", encoding="utf-8")

    outside = tmp_path / "outside"
    outside.mkdir()
    secret_file = outside / "secret.md"
    secret_file.write_text("Top secret passage.\n", encoding="utf-8")

    # Symlinked file and symlinked directory inside corpus pointing outside.
    (corpus / "company" / "linked.md").symlink_to(secret_file)
    (corpus / "linked_dir").symlink_to(outside, target_is_directory=True)
    return corpus, secret_file


def test_matching_evidence_returns_no_problems(tmp_path: Path) -> None:
    corpus, _ = _setup_corpus(tmp_path)
    case = _make_case(
        "ok-en",
        [{"doc_id": "company/about.md", "quote": "Insurellm was founded in 2015."}],
    )
    assert find_evidence_problems([case], corpus) == []


def test_unknown_absent_and_repeated_quotes_reported(tmp_path: Path) -> None:
    corpus, _ = _setup_corpus(tmp_path)
    cases = [
        _make_case("missing-doc", [{"doc_id": "company/nope.md", "quote": "Any."}]),
        _make_case("non-md", [{"doc_id": "company/notes.txt", "quote": "Not a markdown file."}]),
        _make_case("absent-quote", [{"doc_id": "company/about.md", "quote": "Not in doc."}]),
        _make_case("repeated-quote", [{"doc_id": "company/about.md", "quote": "Repeated line."}]),
    ]
    problems = find_evidence_problems(cases, corpus)
    assert len(problems) == 4
    by_case = {p.case_id: str(p) for p in problems}
    assert "company/nope.md" in by_case["missing-doc"]
    assert "unknown" in by_case["missing-doc"]
    assert "unknown" in by_case["non-md"]
    assert "not found" in by_case["absent-quote"]
    assert "2" in by_case["repeated-quote"] or "multiple" in by_case["repeated-quote"]


def test_traversal_and_symlinks_are_unknown_and_never_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    corpus, secret_file = _setup_corpus(tmp_path)
    opened: list[Path] = []
    real_read_text = Path.read_text

    def _tracking_read_text(self: Path, *args: Any, **kwargs: Any) -> str:
        opened.append(self.resolve())
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", _tracking_read_text)

    cases = [
        _make_case("abs-path", [{"doc_id": str(secret_file), "quote": "Top secret passage."}]),
        _make_case(
            "dotdot-path",
            [{"doc_id": "../outside/secret.md", "quote": "Top secret passage."}],
        ),
        _make_case(
            "symlink-file",
            [{"doc_id": "company/linked.md", "quote": "Top secret passage."}],
        ),
        _make_case(
            "symlink-dir",
            [{"doc_id": "linked_dir/secret.md", "quote": "Top secret passage."}],
        ),
    ]
    problems = find_evidence_problems(cases, corpus)
    assert len(problems) == 4
    assert all("unknown" in str(p) for p in problems)
    assert secret_file.resolve() not in opened


def test_mismatched_quote_sentinel_is_not_formatted(tmp_path: Path) -> None:
    corpus, _ = _setup_corpus(tmp_path)
    case = _make_case(
        "sentinel-case",
        [{"doc_id": "company/about.md", "quote": SENTINEL}],
    )
    problems = find_evidence_problems([case], corpus)
    assert len(problems) == 1
    formatted = f"{problems[0]!s}\n{problems[0]!r}"
    assert "sentinel-case" in formatted
    assert "company/about.md" in formatted
    assert SENTINEL not in formatted


def test_overlapping_quote_occurrences_are_rejected(tmp_path: Path) -> None:
    corpus = tmp_path / "overlap"
    corpus.mkdir()
    (corpus / "doc.md").write_text("ababa\n", encoding="utf-8")
    case = _make_case("overlap-case", [{"doc_id": "doc.md", "quote": "aba"}])
    problems = find_evidence_problems([case], corpus)
    assert len(problems) == 1
    assert "multiple" in str(problems[0])


def test_missing_corpus_directory_raises_dataset_error(tmp_path: Path) -> None:
    with pytest.raises(DatasetError, match="corpus directory does not exist"):
        find_evidence_problems([], tmp_path / "does-not-exist")
