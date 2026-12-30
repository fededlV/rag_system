"""Documents that each role sends without retrieval, from the real corpus (S3.1)."""

from pathlib import Path

import pytest

from rag_system.domain.models import Role
from rag_system.evaluation.baseline import load_documents, permitted_documents

CORPUS = Path(__file__).resolve().parents[2] / "knowledge-base"


@pytest.mark.parametrize(
    ("role", "folders", "count"),
    [
        (Role.VIEWER, {"company", "products"}, 12),
        (Role.SALES, {"company", "products", "contracts"}, 44),
        (Role.HR, {"company", "products", "employees"}, 44),
        (Role.ADMIN, {"company", "products", "contracts", "employees"}, 76),
    ],
)
def test_role_gets_exactly_its_documents(role: Role, folders: set[str], count: int) -> None:
    expected = sorted(
        path.relative_to(CORPUS).as_posix()
        for folder in folders
        for path in (CORPUS / folder).rglob("*.md")
    )

    documents = permitted_documents(load_documents(CORPUS), role)

    assert [document.doc_id for document in documents] == expected
    assert len(documents) == count
    for document in documents:
        assert document.text == (CORPUS / document.doc_id).read_text(encoding="utf-8")
