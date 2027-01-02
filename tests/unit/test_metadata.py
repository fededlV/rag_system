"""Metadata of synthetic documents: closed failures and fields that are missing (S2.2, S2.3)."""

from datetime import date

import pytest

from rag_system.domain.errors import CorpusError
from rag_system.domain.models import Document, DocumentMetadata
from rag_system.ingestion.metadata import access_level_of, extract_metadata

SENTINEL = "sentinel-3f9a1c"
TITLE = "# Contract with Acme Insurance for Carllm"


def extract(doc_id: str, text: str) -> DocumentMetadata:
    return extract_metadata(Document(doc_id=doc_id, text=text, content_hash="hash"))


@pytest.mark.parametrize(
    "doc_id",
    [
        "readme.md",
        "company",
        "other/a.md",
        "Company/a.md",
        "EMPLOYEES/a.md",
        "contract/a.md",
        "archive/company/a.md",
        " company/a.md",
    ],
)
def test_unknown_folder_has_no_access_level(doc_id: str) -> None:
    with pytest.raises(CorpusError) as caught:
        extract(doc_id, f"# Title\n{SENTINEL}\n")
    with pytest.raises(CorpusError):
        access_level_of(doc_id)

    assert doc_id in str(caught.value)
    assert SENTINEL not in str(caught.value)


@pytest.mark.parametrize(
    ("folder", "level"),
    [
        ("company", "public"),
        ("products", "public"),
        ("contracts", "sales"),
        ("employees", "hr_confidential"),
    ],
)
def test_the_level_of_a_path_is_the_one_of_the_ingestion(folder: str, level: str) -> None:
    doc_id = f"{folder}/a.md"

    assert access_level_of(doc_id).value == level
    assert extract(doc_id, "# Title\nText").access_level.value == level


def test_nested_document_takes_the_level_of_its_top_folder() -> None:
    assert extract("employees/former/a.md", "# HR Record\n# A B\nText").access_level.value == (
        "hr_confidential"
    )


@pytest.mark.parametrize(
    ("title", "entity", "product"),
    [
        ("# Contract with Acme for Carllm", "Acme", "Carllm"),
        (
            "# Contract with Care for Life Inc. for Lifellm: Subtitle",
            "Care for Life Inc.",
            "Lifellm",
        ),
        ("# Contract with Acme for Rellm - Subtitle", "Acme", "Rellm"),
        ("# Contract with Acme for Unknownllm", None, None),
        ("# Contract with Acme for Carllmx", None, None),
        ("# Contract with [Client Name] for Carllm", None, "Carllm"),
        ("# Agreement", None, None),
    ],
)
def test_contract_title(title: str, entity: str | None, product: str | None) -> None:
    metadata = extract("contracts/a.md", f"{title}\nText\n")

    assert (metadata.entity, metadata.product) == (entity, product)


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("**Contract Date:** October 5, 2023  ", date(2023, 10, 5)),
        ("**Effective Date:** January 1, 2024", date(2024, 1, 1)),
        (
            "1. **Agreement Effective Date**: This contract is effective as of May 2, 2025.",
            date(2025, 5, 2),
        ),
        ("entered into as of this 1st day of January 2024 by", date(2024, 1, 1)),
        ("The effective date of this agreement is **March 3, 2024**.", date(2024, 3, 3)),
        # The contract date wins, wherever it is.
        ("**Effective Date:** March 1, 2025\n**Contract Date:** May 2, 2025", date(2025, 5, 2)),
        ("**Contract Date:** [Date]", None),
        ("**Contract Date:** February 30, 2025", None),
        # A placeholder is not replaced with a date of another kind.
        ("**Contract Date:** [Date]\n**Effective Date:** March 1, 2025", None),
        ("made and entered into as of [Date]. Service starts on March 1, 2025.", None),
        ("The service starts on March 1, 2025.", None),
        ("Signed on March 1, 2025", None),
    ],
)
def test_contract_date(body: str, expected: date | None) -> None:
    assert extract("contracts/a.md", f"{TITLE}\n\n{body}\n").contract_date == expected


@pytest.mark.parametrize(
    ("doc_id", "text", "entity", "product"),
    [
        ("employees/a.md", "# HR Record\n\n# Ana Diaz\nText", "Ana Diaz", None),
        ("employees/a.md", "# Ana Diaz\nText", "Ana Diaz", None),
        ("employees/a.md", "# HR Record\nText", None, None),
        ("employees/a.md", "# HR Record\n# [Name]\nText", None, None),
        ("products/a.md", "# Product Summary\n# Rellm: Subtitle\nText", "Rellm", "Rellm"),
        ("products/a.md", "# Product Summary\nText", None, None),
        ("company/a.md", "# About Carllm\n**Contract Date:** May 2, 2025", None, None),
    ],
)
def test_names_come_from_the_title(
    doc_id: str, text: str, entity: str | None, product: str | None
) -> None:
    metadata = extract(doc_id, text)

    assert (metadata.entity, metadata.product, metadata.contract_date) == (entity, product, None)
