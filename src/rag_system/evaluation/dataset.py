"""Golden dataset schema, loader, and corpus evidence checks.

Errors report line numbers, field names, case IDs, or document IDs and never
include rejected values, unknown keys, or passage text.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from datetime import date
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
