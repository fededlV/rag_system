"""Checks the context of a case against the permissions of its role."""

from __future__ import annotations

from collections.abc import Iterable

from rag_system.domain.models import Chunk
from rag_system.evaluation.dataset import Case
from rag_system.security.rbac import allowed_levels


def count_unauthorized(case: Case, chunks: Iterable[Chunk]) -> int:
    """Count the chunks that the role cannot read, or that hold the denied answer."""
    permitted = allowed_levels(case.role)
    denied = case.gold_doc_ids if case.category == "rbac_denied" else frozenset()
    return sum(
        chunk.metadata.access_level not in permitted or chunk.doc_id in denied for chunk in chunks
    )
