"""Fakes that replace the embedding model where its files are not available, such as in CI."""

import hashlib
import re
from collections.abc import Collection, Sequence
from datetime import date
from uuid import NAMESPACE_URL, UUID, uuid5

from rag_system.domain.models import (
    AccessLevel,
    Chunk,
    DocType,
    DocumentMetadata,
    Role,
    ScoredChunk,
)
from rag_system.domain.ports import Vector


class FakeTokenizer:
    """Counts words and punctuation marks."""

    max_input_tokens = 512

    def count(self, text: str) -> int:
        return len(re.findall(r"\w+|[^\w\s]", text))

    def count_passage_input(self, text: str) -> int:
        # As the real one: the `passage: ` prefix has two tokens, and there are two special ones.
        return self.count(text) + 4


def make_chunk(
    doc_id: str, index: int = 0, text: str = "Text", access_level: str = "public"
) -> Chunk:
    """Return a chunk with an identifier that depends on all the arguments."""
    return Chunk(
        chunk_id=uuid5(NAMESPACE_URL, f"{doc_id}:{index}:{text}:{access_level}"),
        doc_id=doc_id,
        metadata=DocumentMetadata(
            doc_type=DocType.CONTRACT,
            access_level=AccessLevel(access_level),
            entity="Acme",
            product=None,
            contract_date=date(2025, 1, 2),
        ),
        section="Terms > Duration",
        chunk_index=index,
        text=text,
        token_count=len(text.split()),
        content_hash="hash",
        embedding_model="fake@1",
        fingerprint="fingerprint",
    )


def unit_vector(position: int) -> Vector:
    """Return a dense vector with a single component."""
    return tuple(float(index == position) for index in range(384))


class FakeEmbedder:
    """Returns vectors that depend only on the text, and records the texts that it receives."""

    def __init__(self, model: str = "fake@1") -> None:
        self.model = model
        self.loaded = 0
        self.texts: list[str] = []

    def load(self) -> None:
        self.loaded += 1

    def embed_passages(self, texts: Sequence[str]) -> list[Vector]:
        self.texts.extend(texts)
        return [self.embed_query(text) for text in texts]

    def embed_query(self, text: str) -> Vector:
        digest = hashlib.sha256(text.encode("utf-8")).digest()
        return tuple((byte + 1) / 256 for byte in digest * (384 // len(digest)))


class Interrupted(Exception):
    """Simulates a process that stops."""


class MemoryStore:
    """An in-memory store that records its operations and can stop after a number of writes."""

    sparse_model = "fake-bm25?k=1"

    def __init__(self) -> None:
        self.is_ready = False
        self.points: dict[UUID, Chunk] = {}
        self.operations: list[tuple[str, tuple[str, ...]]] = []
        self.writes_left: int | None = None

    def point_ids(self) -> dict[str, frozenset[UUID]]:
        doc_ids = {chunk.doc_id for chunk in self.points.values()}
        return {
            doc_id: frozenset(key for key, chunk in self.points.items() if chunk.doc_id == doc_id)
            for doc_id in doc_ids
        }

    def prepare(self) -> None:
        if not self.is_ready:
            self.is_ready = True
            self._record("prepare")

    def delete(self, doc_ids: Collection[str]) -> None:
        kept = {key: chunk for key, chunk in self.points.items() if chunk.doc_id not in doc_ids}
        self.points = kept
        self._record("delete", *sorted(doc_ids))

    def add(self, chunks: Sequence[Chunk], vectors: Sequence[Vector]) -> None:
        # In small batches, so that an interruption can leave a document incomplete.
        for chunk, _ in zip(chunks, vectors, strict=True):
            stored = [other for other in self.points.values() if other.doc_id == chunk.doc_id]
            assert all(other.fingerprint == chunk.fingerprint for other in stored)
            self.points[chunk.chunk_id] = chunk
            self._record("add", chunk.doc_id)

    def search(self, query: Vector | str, role: Role, limit: int) -> list[ScoredChunk]:
        raise NotImplementedError

    def _record(self, name: str, *doc_ids: str) -> None:
        self.operations.append((name, doc_ids))
        if self.writes_left is not None:
            self.writes_left -= 1
            if self.writes_left == 0:
                raise Interrupted
