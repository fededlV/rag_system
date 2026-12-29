"""Fakes that replace the embedding model where its files are not available, such as in CI."""

import hashlib
import re
from collections.abc import Collection, Sequence
from datetime import date
from uuid import NAMESPACE_URL, UUID, uuid5

from rag_system.domain.models import (
    AccessLevel,
    CachedAnswer,
    Chunk,
    DocType,
    DocumentMetadata,
    GenerationResponse,
    RawCitation,
    Role,
    ScoredChunk,
    TokenUsage,
)
from rag_system.domain.ports import Vector

_ALLOWED: dict[Role, frozenset[AccessLevel]] = {
    Role.VIEWER: frozenset({AccessLevel.PUBLIC}),
    Role.SALES: frozenset({AccessLevel.PUBLIC, AccessLevel.SALES}),
    Role.HR: frozenset({AccessLevel.PUBLIC, AccessLevel.HR_CONFIDENTIAL}),
    Role.ADMIN: frozenset({AccessLevel.PUBLIC, AccessLevel.SALES, AccessLevel.HR_CONFIDENTIAL}),
}


class FakeTokenizer:
    """Counts words and punctuation marks."""

    max_input_tokens = 512

    def count(self, text: str) -> int:
        return len(re.findall(r"\w+|[^\w\s]", text))

    def count_passage_input(self, text: str) -> int:
        # As the real one: the `passage: ` prefix has two tokens, and there are two special ones.
        return self.count(text) + 4

    def count_query_input(self, text: str) -> int:
        # As the real one: the `query: ` prefix has two tokens, and there are two special ones.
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

    def __init__(
        self,
        model: str = "fake@1",
        *,
        dimension: int = 384,
        collection_slug: str = "multilingual_e5_small_384",
    ) -> None:
        self.model = model
        self.dimension = dimension
        self.collection_slug = collection_slug
        self.loaded = 0
        self.texts: list[str] = []

    def load(self) -> None:
        self.loaded += 1

    def embed_passages(self, texts: Sequence[str]) -> list[Vector]:
        self.texts.extend(texts)
        return [self.embed_query(text) for text in texts]

    def embed_query(self, text: str) -> Vector:
        digest = hashlib.sha256(text.encode("utf-8")).digest()
        repeats = (self.dimension + len(digest) - 1) // len(digest)
        raw = (digest * repeats)[: self.dimension]
        return tuple((byte + 1) / 256 for byte in raw)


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
        self.scores: dict[UUID, float] = {}
        self.dense_scores: dict[UUID, float] = {}
        self.search_roles: list[Role] = []
        self.hybrid_calls: list[tuple[str, Role, int, int, int]] = []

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

    def recreate(self) -> None:
        self.points.clear()
        self.is_ready = True
        self._record("recreate")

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
        if limit < 1:
            raise ValueError("limit must be at least 1")
        self.search_roles.append(role)
        allowed = _ALLOWED[role]
        hits = [
            ScoredChunk(chunk=chunk, score=self.scores.get(chunk.chunk_id, 0.9))
            for chunk in self.points.values()
            if chunk.metadata.access_level in allowed
        ]
        hits.sort(key=lambda item: (-item.score, item.chunk.doc_id, item.chunk.chunk_index))
        return hits[:limit]

    def search_hybrid(
        self,
        dense_query: Vector,
        sparse_query: str,
        role: Role,
        limit: int,
        *,
        rrf_k: int,
        prefetch_limit: int,
    ) -> list[ScoredChunk]:
        if limit < 1 or rrf_k < 1 or prefetch_limit < limit:
            raise ValueError("invalid hybrid search parameters")
        self.search_roles.append(role)
        self.hybrid_calls.append((sparse_query, role, limit, rrf_k, prefetch_limit))
        allowed = _ALLOWED[role]
        hits = [
            ScoredChunk(
                chunk=chunk,
                score=self.scores.get(chunk.chunk_id, 1.0 / (rrf_k + 1)),
                dense_score=self.dense_scores.get(
                    chunk.chunk_id, self.scores.get(chunk.chunk_id, 0.9)
                ),
            )
            for chunk in self.points.values()
            if chunk.metadata.access_level in allowed
        ]
        hits.sort(key=lambda item: (-item.score, item.chunk.doc_id, item.chunk.chunk_index))
        return hits[:limit]

    def _record(self, name: str, *doc_ids: str) -> None:
        self.operations.append((name, doc_ids))
        if self.writes_left is not None:
            self.writes_left -= 1
            if self.writes_left == 0:
                raise Interrupted


class FakeLLMClient:
    """In-memory `LLMClient` that records calls and returns a configured response."""

    def __init__(
        self,
        response: GenerationResponse | None = None,
        *,
        model: str = "claude-haiku-5-5",
        prompt_version: str = "v1",
        error: Exception | None = None,
    ) -> None:
        self.model = model
        self.prompt_version = prompt_version
        self._response = response
        self._error = error
        self.calls: list[tuple[str, tuple[Chunk, ...], date | None]] = []

    def generate(
        self,
        question: str,
        chunks: Sequence[Chunk],
        *,
        as_of_date: date | None = None,
    ) -> GenerationResponse:
        self.calls.append((question, tuple(chunks), as_of_date))
        if self._error is not None:
            raise self._error
        if self._response is not None:
            return self._response
        first = chunks[0]
        first_line = next(line.strip() for line in first.text.splitlines() if line.strip())
        return GenerationResponse(
            text="Grounded answer.",
            raw_citations=(
                RawCitation(
                    search_result_index=0,
                    source=first.doc_id,
                    title=f"{first.doc_id} | {first.section}",
                    cited_text=first_line,
                    start_block_index=0,
                    end_block_index=1,
                ),
            ),
            usage=TokenUsage(input_tokens=100, output_tokens=20),
            stop_reason="end_turn",
            model=self.model,
            cost_usd=0.00002,
            budget_spent_usd=0.00002,
        )


class FakeReranker:
    """In-memory `Reranker` for unit tests without ONNX weights."""

    def __init__(
        self,
        *,
        model: str = "fake-reranker@1",
        scores: dict[UUID, float] | None = None,
        load_error: Exception | None = None,
        rerank_error: Exception | None = None,
    ) -> None:
        self.model = model
        self._scores = scores or {}
        self._load_error = load_error
        self._rerank_error = rerank_error
        self.loaded = 0
        self.calls: list[tuple[str, tuple[Chunk, ...], int, float]] = []

    def load(self) -> None:
        self.loaded += 1
        if self._load_error is not None:
            raise self._load_error

    def rerank(
        self,
        query: str,
        chunks: Sequence[Chunk],
        *,
        top_k: int,
        timeout_seconds: float,
    ) -> list[ScoredChunk]:
        self.calls.append((query, tuple(chunks), top_k, timeout_seconds))
        if self._rerank_error is not None:
            raise self._rerank_error
        scored = [
            ScoredChunk(chunk=chunk, score=self._scores.get(chunk.chunk_id, 0.85))
            for chunk in chunks
        ]
        scored.sort(key=lambda item: -item.score)
        return scored[:top_k]


class FakeResponseCache:
    """In-memory `ResponseCache` for unit tests."""

    def __init__(
        self,
        *,
        get_error: Exception | None = None,
        set_error: Exception | None = None,
    ) -> None:
        self._store: dict[str, CachedAnswer] = {}
        self._get_error = get_error
        self._set_error = set_error
        self.get_calls: list[str] = []
        self.set_calls: list[tuple[str, CachedAnswer, int]] = []

    def get(self, key: str) -> CachedAnswer | None:
        self.get_calls.append(key)
        if self._get_error is not None:
            raise self._get_error
        return self._store.get(key)

    def set(self, key: str, value: CachedAnswer, *, ttl_seconds: int) -> None:
        self.set_calls.append((key, value, ttl_seconds))
        if self._set_error is not None:
            raise self._set_error
        self._store[key] = value

    def clear(self) -> int:
        count = len(self._store)
        self._store.clear()
        return count
