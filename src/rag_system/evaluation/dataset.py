"""Golden dataset schema, loader, and corpus evidence checks.

Errors report line numbers, field names, case IDs, or document IDs and never
include rejected values, unknown keys, or passage text.
"""

from __future__ import annotations

import json
import os
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    StrictStr,
    ValidationError,
    field_validator,
    model_validator,
)

from rag_system.domain import Role

type Language = Literal["es", "en"]
type Category = Literal[
    "single_doc",
    "multi_doc",
    "exact_term",
    "rbac_denied",
    "no_answer",
    "contradiction",
    "temporal",
    "missing_data",
]
type Split = Literal["calibration", "report"]
type ExpectedBehavior = Literal["answer", "abstain"]

_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*\Z")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\Z")
_MAX_QUOTE_LENGTH = 300
_ABSTAIN_CATEGORIES = frozenset({"rbac_denied", "no_answer"})


class DatasetError(Exception):
    """Raised when a golden dataset file or case violates the schema."""


def _has_line_boundary(value: str) -> bool:
    return len(f"x{value}x".splitlines()) > 1


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class Evidence(_StrictModel):
    """A verbatim quote anchored to a corpus document."""

    doc_id: StrictStr
    quote: StrictStr

    @field_validator("doc_id")
    @classmethod
    def _validate_doc_id(cls, value: str) -> str:
        if not value.strip() or "\\" in value:
            raise ValueError("must be a non-blank POSIX path without backslashes")
        if any(unicodedata.category(ch) == "Cc" for ch in value) or _has_line_boundary(value):
            raise ValueError("must not contain control characters")
        return value

    @field_validator("quote")
    @classmethod
    def _validate_quote(cls, value: str) -> str:
        if not value.strip() or len(value) > _MAX_QUOTE_LENGTH or _has_line_boundary(value):
            raise ValueError(
                f"must be a non-blank single line of at most {_MAX_QUOTE_LENGTH} chars"
            )
        return value


class Case(_StrictModel):
    """An immutable golden dataset evaluation case."""

    id: StrictStr
    pair_id: StrictStr
    language: Language
    question: StrictStr
    role: Role
    category: Category
    split: Split
    expected_behavior: ExpectedBehavior
    expected_answer: StrictStr | None
    evidence: tuple[Evidence, ...]
    as_of_date: date | None
    note: StrictStr | None

    @field_validator("id", "pair_id")
    @classmethod
    def _validate_slug(cls, value: str) -> str:
        if not _SLUG_RE.match(value):
            raise ValueError("must match ^[a-z0-9]+(-[a-z0-9]+)*$")
        return value

    @field_validator("question", "note")
    @classmethod
    def _validate_non_blank(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("must be a non-blank string")
        return value

    @field_validator("evidence", mode="before")
    @classmethod
    def _validate_evidence_sequence(cls, value: Any) -> Any:
        if not isinstance(value, (list, tuple)):
            raise ValueError("must be a list of evidence objects")
        return value

    @field_validator("evidence")
    @classmethod
    def _validate_unique_evidence(cls, value: tuple[Evidence, ...]) -> tuple[Evidence, ...]:
        if len(set(value)) != len(value):
            raise ValueError("must not contain duplicate entries")
        return value

    @field_validator("as_of_date", mode="before")
    @classmethod
    def _validate_as_of_date(cls, value: Any) -> date | None:
        if value is None or type(value) is date:
            return value
        if not isinstance(value, str) or not _ISO_DATE_RE.match(value):
            raise ValueError("must be an ISO 8601 date (YYYY-MM-DD) or null")
        try:
            return date.fromisoformat(value)
        except ValueError:
            msg = "must be a valid ISO 8601 date (YYYY-MM-DD)"
        raise ValueError(msg)

    @model_validator(mode="after")
    def _validate_cross_fields(self) -> Case:
        should_abstain = self.category in _ABSTAIN_CATEGORIES
        if should_abstain and self.expected_behavior != "abstain":
            raise ValueError("expected_behavior: must be 'abstain' for rbac_denied and no_answer")
        if not should_abstain and self.expected_behavior != "answer":
            raise ValueError("expected_behavior: must be 'answer' for this category")
        if self.expected_behavior == "answer":
            if self.expected_answer is None or not self.expected_answer.strip():
                raise ValueError("expected_answer: must be a non-blank string for 'answer'")
        elif self.expected_answer is not None:
            raise ValueError("expected_answer: must be null for 'abstain'")
        if self.category == "no_answer":
            if self.evidence:
                raise ValueError("evidence: must be empty for 'no_answer'")
            if self.note is None:
                raise ValueError("note: must not be null for 'no_answer'")
        elif not self.evidence:
            raise ValueError("evidence: must not be empty unless category is 'no_answer'")
        if (self.category == "temporal") != (self.as_of_date is not None):
            raise ValueError("as_of_date: required if and only if category is 'temporal'")
        return self

    @property
    def gold_doc_ids(self) -> frozenset[str]:
        """Distinct document identifiers cited in `evidence`."""
        return frozenset(item.doc_id for item in self.evidence)


CASE_FIELDS: frozenset[str] = frozenset(Case.model_fields)
EVIDENCE_FIELDS: frozenset[str] = frozenset(Evidence.model_fields)
_KNOWN_FIELDS: frozenset[str] = CASE_FIELDS | EVIDENCE_FIELDS


def _format_validation_errors(error: ValidationError) -> list[str]:
    messages: list[str] = []
    for item in error.errors(include_url=False, include_context=False, include_input=False):
        loc = item["loc"]
        if item["type"] == "extra_forbidden":
            parent = ".".join(str(p) for p in loc[:-1] if isinstance(p, int) or p in _KNOWN_FIELDS)
            messages.append(f"{parent}: unknown field" if parent else "unknown field")
            continue
        location = ".".join(str(p) for p in loc if isinstance(p, int) or p in _KNOWN_FIELDS)
        msg = item["msg"].removeprefix("Value error, ")
        messages.append(f"{location}: {msg}" if location else msg)
    return messages


def parse_case(data: Mapping[str, Any]) -> Case:
    """Validate a raw mapping into an immutable `Case` without leaking values."""
    problems: list[str] = []
    try:
        return Case.model_validate(data)
    except ValidationError as error:
        problems = _format_validation_errors(error)
    # Raised outside the except handler so no chained exception carries rejected input.
    raise DatasetError("; ".join(problems))


def _parse_json_line(line: str) -> tuple[Any, list[str], bool]:
    duplicate_keys: list[str] = []

    def _pairs_hook(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        obj: dict[str, Any] = {}
        for key, value in pairs:
            if key in obj:
                duplicate_keys.append(key)
            obj[key] = value
        return obj

    try:
        parsed = json.loads(line, object_pairs_hook=_pairs_hook)
    except (json.JSONDecodeError, ValueError, RecursionError):
        return None, [], True
    return parsed, duplicate_keys, False


def load_dataset(path: Path | str) -> tuple[Case, ...]:
    """Load and validate all cases from a UTF-8 JSONL dataset file."""
    file_path = Path(path)
    read_error: str | None = None
    raw_text = ""
    try:
        raw_bytes = file_path.read_bytes()
    except OSError as error:
        read_error = f"{file_path}: {error.strerror or 'cannot read file'}"
    else:
        try:
            raw_text = raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            read_error = f"{file_path}: file is not valid UTF-8"
    if read_error is not None:
        raise DatasetError(read_error)
    if not raw_text:
        raise DatasetError(f"{file_path}: file is empty")

    lines = raw_text.split("\n")
    if raw_text.endswith("\n"):
        lines.pop()

    cases: list[Case] = []
    seen_ids: set[str] = set()
    problems: list[str] = []

    for line_no, raw_line in enumerate(lines, start=1):
        line = raw_line.rstrip("\r")
        if not line.strip():
            problems.append(f"line {line_no}: blank line")
            continue
        parsed, duplicate_keys, malformed = _parse_json_line(line)
        if malformed:
            problems.append(f"line {line_no}: malformed JSON")
            continue
        is_duplicate_id = False
        if isinstance(parsed, dict) and "id" not in duplicate_keys:
            raw_id = parsed.get("id")
            if isinstance(raw_id, str) and _SLUG_RE.match(raw_id):
                if raw_id in seen_ids:
                    problems.append(f"line {line_no}: id: duplicate id")
                    is_duplicate_id = True
                else:
                    seen_ids.add(raw_id)
        if duplicate_keys:
            for key in dict.fromkeys(duplicate_keys):
                if key in _KNOWN_FIELDS:
                    problems.append(f"line {line_no}: {key}: repeated key")
                else:
                    problems.append(f"line {line_no}: repeated key")
            continue
        if not isinstance(parsed, dict):
            problems.append(f"line {line_no}: expected a JSON object")
            continue
        try:
            case = Case.model_validate(parsed)
        except ValidationError as error:
            for msg in _format_validation_errors(error):
                problems.append(f"line {line_no}: {msg}")
            continue
        if is_duplicate_id:
            continue
        cases.append(case)

    if problems:
        raise DatasetError(f"{file_path}:\n" + "\n".join(problems))
    return tuple(cases)


@dataclass(frozen=True)
class EvidenceProblem:
    """A corpus verification failure for one evidence entry, without passage text."""

    case_id: str
    doc_id: str
    cause: str

    def __str__(self) -> str:
        return f"{self.case_id} ({self.doc_id}): {self.cause}"


def _index_corpus(corpus_dir: Path) -> dict[str, Path]:
    if not corpus_dir.is_dir():
        raise DatasetError(f"{corpus_dir}: corpus directory does not exist")
    root = corpus_dir.resolve()
    files: dict[str, Path] = {}
    for dirpath, _dirnames, filenames in os.walk(root, followlinks=False):
        current = Path(dirpath)
        for name in filenames:
            if not name.endswith(".md"):
                continue
            entry = current / name
            if entry.is_symlink() or not entry.is_file():
                continue
            resolved = entry.resolve()
            if not resolved.is_relative_to(root):
                continue
            files[entry.relative_to(root).as_posix()] = resolved
    return files


def find_evidence_problems(cases: Sequence[Case], corpus_dir: Path | str) -> list[EvidenceProblem]:
    """Verify every evidence entry against regular `.md` files inside `corpus_dir`."""
    corpus_files = _index_corpus(Path(corpus_dir))
    content_cache: dict[str, str] = {}
    problems: list[EvidenceProblem] = []

    for case in cases:
        for item in case.evidence:
            target = corpus_files.get(item.doc_id)
            if target is None:
                problems.append(EvidenceProblem(case.id, item.doc_id, "unknown document"))
                continue
            if item.doc_id not in content_cache:
                content_cache[item.doc_id] = target.read_text(encoding="utf-8")
            content = content_cache[item.doc_id]
            first = content.find(item.quote)
            if first == -1:
                problems.append(EvidenceProblem(case.id, item.doc_id, "quote not found"))
            elif content.find(item.quote, first + 1) != -1:
                problems.append(
                    EvidenceProblem(case.id, item.doc_id, "quote occurs multiple times")
                )
    return problems
