"""Stores the chunks in Qdrant, which also calculates their BM25 vectors.

Errors name the cause and never repeat an answer of the server, which can quote the corpus.
"""

import math
from collections import defaultdict
from collections.abc import Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import date
from typing import Any
from urllib.parse import urlencode
from uuid import UUID

import httpx
from pydantic import ValidationError
from qdrant_client import QdrantClient, models
from qdrant_client.http.exceptions import ResponseHandlingException, UnexpectedResponse

from rag_system.config import QdrantSettings
from rag_system.domain.errors import VectorStoreError
from rag_system.domain.models import (
    AccessLevel,
    Chunk,
    DocType,
    DocumentMetadata,
    Role,
    ScoredChunk,
)
from rag_system.domain.ports import Vector
from rag_system.retrieval.dense import DIMENSION
from rag_system.security.rbac import ACCESS_LEVEL_KEY, role_filter

DENSE_VECTOR = "dense"
SPARSE_VECTOR = "sparse"
DOCUMENT_KEY = "doc_id"

_COLLECTION_SUFFIX = f"multilingual_e5_small_{DIMENSION}"
_INDEXED_KEYS = (ACCESS_LEVEL_KEY, DOCUMENT_KEY)
_BM25_MODEL = "qdrant/bm25"
# Points and queries must use the same options, so this is their only definition.
_BM25_OPTIONS = models.Bm25Config(language="english", k=1.2, b=0.75, avg_len=256)
_WRITE_BATCH = 64
_READ_PAGE = 1000

_START_COMMAND = "docker compose up -d --wait"
_LOGS_COMMAND = "docker compose logs qdrant"


def create_client(settings: QdrantSettings, **options: Any) -> QdrantClient:
    """Return a client that connects only to the configured address.

    Without `trust_env`, a proxy variable cannot divert the content, and without
    `check_compatibility`, the constructor sends no request.
    """
    path = (settings.url.path or "").strip("/")
    return QdrantClient(
        host=settings.url.host,
        port=settings.url.port,
        https=settings.url.scheme == "https",
        prefix=path or None,
        # The client accepts only whole seconds.
        timeout=math.ceil(settings.timeout_seconds),
        check_compatibility=False,
        trust_env=False,
        **options,
    )


class QdrantStore:
    """The Qdrant adapter of the `VectorStore` port."""

    def __init__(
        self,
        client: QdrantClient,
        settings: QdrantSettings,
        *,
        dimension: int = DIMENSION,
        collection_slug: str = _COLLECTION_SUFFIX,
    ) -> None:
        self._client = client
        self._settings = settings
        self._dimension = dimension
        self.collection = f"{settings.collection_prefix}_{collection_slug}"

    @property
    def sparse_model(self) -> str:
        options = _BM25_OPTIONS.model_dump(mode="json", exclude_none=True)
        return f"{_BM25_MODEL}?{urlencode(sorted(options.items()))}"

    def point_ids(self) -> Mapping[str, frozenset[UUID]]:
        found: defaultdict[str, set[UUID]] = defaultdict(set)
        with self._translated_errors():
            if not self._client.collection_exists(self.collection):
                return {}
            offset = None
            while True:
                points, offset = self._client.scroll(
                    self.collection, limit=_READ_PAGE, offset=offset, with_payload=[DOCUMENT_KEY]
                )
                for point in points:
                    doc_id = (point.payload or {}).get(DOCUMENT_KEY)
                    if not isinstance(doc_id, str) or not isinstance(point.id, str):
                        raise VectorStoreError(
                            f"{self.collection}: it holds a point that was not written by"
                            f" `rag ingest`, without a valid {DOCUMENT_KEY} or ID"
                        )
                    found[doc_id].add(UUID(point.id))
                if offset is None:
                    return {doc_id: frozenset(ids) for doc_id, ids in found.items()}

    def prepare(self) -> None:
        with self._translated_errors():
            if not self._client.collection_exists(self.collection):
                self._client.create_collection(
                    self.collection,
                    vectors_config={
                        DENSE_VECTOR: models.VectorParams(
                            size=self._dimension, distance=models.Distance.COSINE
                        )
                    },
                    sparse_vectors_config={
                        SPARSE_VECTOR: models.SparseVectorParams(modifier=models.Modifier.IDF)
                    },
                )
            info = self._client.get_collection(self.collection)
            self._check_schema(info.config.params)
            for key in _INDEXED_KEYS:
                index = info.payload_schema.get(key)
                if index is None or index.data_type != models.PayloadSchemaType.KEYWORD:
                    self._client.create_payload_index(
                        self.collection, key, models.PayloadSchemaType.KEYWORD
                    )

    def recreate(self) -> None:
        with self._translated_errors():
            if self._client.collection_exists(self.collection):
                self._client.delete_collection(self.collection)
        self.prepare()

    def delete(self, doc_ids: Collection[str]) -> None:
        if not doc_ids:
            return
        condition = models.FieldCondition(
            key=DOCUMENT_KEY, match=models.MatchAny(any=sorted(doc_ids))
        )
        with self._translated_errors():
            self._client.delete(self.collection, models.Filter(must=[condition]))

    def add(self, chunks: Sequence[Chunk], vectors: Sequence[Vector]) -> None:
        points = [
            models.PointStruct(
                id=str(chunk.chunk_id),
                vector={DENSE_VECTOR: list(vector), SPARSE_VECTOR: _bm25(chunk.indexed_text)},
                payload=chunk.to_payload(),
            )
            for chunk, vector in zip(chunks, vectors, strict=True)
        ]
        with self._translated_errors():
            for start in range(0, len(points), _WRITE_BATCH):
                self._client.upsert(self.collection, points[start : start + _WRITE_BATCH])

    def search(self, query: Vector | str, role: Role, limit: int) -> list[ScoredChunk]:
        readable = role_filter(role)
        if limit < 1:
            raise ValueError("the limit must be at least 1")
        with self._translated_errors():
            try:
                response = self._client.query_points(
                    self.collection,
                    query=_bm25(query) if isinstance(query, str) else list(query),
                    using=SPARSE_VECTOR if isinstance(query, str) else DENSE_VECTOR,
                    query_filter=readable,
                    limit=limit,
                    with_payload=True,
                )
            except UnexpectedResponse as error:
                if error.status_code != httpx.codes.NOT_FOUND:
                    raise
                # An empty result would look like missing evidence.
                raise VectorStoreError(
                    f"{self.collection}: the collection does not exist;"
                    " run `rag ingest` or `rag reindex`"
                ) from None
            return [
                ScoredChunk(chunk=_to_chunk(point.payload or {}), score=point.score)
                for point in response.points
            ]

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
        readable = role_filter(role)
        if limit < 1:
            raise ValueError("the limit must be at least 1")
        if rrf_k < 1:
            raise ValueError("rrf_k must be at least 1")
        if prefetch_limit < limit:
            raise ValueError("prefetch_limit must be at least limit")
        if len(dense_query) != self._dimension:
            raise ValueError(
                f"dense_query length ({len(dense_query)}) does not match dimension"
                f" ({self._dimension})"
            )
        query_norm = _vector_norm(dense_query)
        if query_norm is None:
            raise ValueError("dense_query must have a positive finite L2 norm")

        with self._translated_errors():
            try:
                response = self._client.query_points(
                    self.collection,
                    prefetch=[
                        models.Prefetch(
                            query=list(dense_query),
                            using=DENSE_VECTOR,
                            filter=readable,
                            limit=prefetch_limit,
                        ),
                        models.Prefetch(
                            query=_bm25(sparse_query),
                            using=SPARSE_VECTOR,
                            filter=readable,
                            limit=prefetch_limit,
                        ),
                    ],
                    query=models.RrfQuery(rrf=models.Rrf(k=rrf_k)),
                    query_filter=readable,
                    limit=limit,
                    with_payload=True,
                    with_vectors=[DENSE_VECTOR],
                )
            except UnexpectedResponse as error:
                if error.status_code != httpx.codes.NOT_FOUND:
                    raise
                raise VectorStoreError(
                    f"{self.collection}: the collection does not exist;"
                    " run `rag ingest` or `rag reindex`"
                ) from None

            results: list[ScoredChunk] = []
            for point in response.points:
                dense_score = _cosine_from_point(
                    dense_query, query_norm, point.vector, self._dimension
                )
                results.append(
                    ScoredChunk(
                        chunk=_to_chunk(point.payload or {}),
                        score=point.score,
                        dense_score=dense_score,
                    )
                )
            return results

    def _check_schema(self, params: models.CollectionParams) -> None:
        dense = params.vectors if isinstance(params.vectors, dict) else {}
        vector = dense.get(DENSE_VECTOR)
        if (
            set(dense) != {DENSE_VECTOR}
            or vector is None
            or (vector.size, vector.distance) != (self._dimension, models.Distance.COSINE)
            or vector.multivector_config is not None
        ):
            self._reject_schema(
                "dense",
                f"one named `{DENSE_VECTOR}`, of size {self._dimension} and cosine distance",
            )
        sparse = params.sparse_vectors or {}
        if set(sparse) != {SPARSE_VECTOR} or sparse[SPARSE_VECTOR].modifier != models.Modifier.IDF:
            self._reject_schema("sparse", f"one named `{SPARSE_VECTOR}`, with the IDF modifier")

    def _reject_schema(self, kind: str, expected: str) -> None:
        raise VectorStoreError(
            f"{self.collection}: incompatible {kind} vectors; expected {expected}."
            " Delete the collection or change `qdrant.collection_prefix`"
        )

    @contextmanager
    def _translated_errors(self) -> Iterator[None]:
        """Turn the errors of the client into `VectorStoreError`, without their messages."""
        try:
            yield
        except UnexpectedResponse as error:
            cause = f"HTTP {error.status_code}; run `{_LOGS_COMMAND}`"
        except ResponseHandlingException as error:
            cause = self._describe(error.source)
        except (ValidationError, LookupError, ValueError, TypeError, AssertionError):
            cause = f"unexpected answer; run `{_LOGS_COMMAND}`"
        else:
            return
        raise VectorStoreError(f"Qdrant: {cause}") from None

    def _describe(self, error: Exception) -> str:
        if isinstance(error, httpx.TimeoutException):
            return f"no answer in {self._settings.timeout_seconds:g} s; run `{_LOGS_COMMAND}`"
        if isinstance(error, httpx.ConnectError):
            address = f"{self._settings.url.host}:{self._settings.url.port}"
            return f"cannot connect to {address}; run `{_START_COMMAND}`"
        if isinstance(error, httpx.HTTPError):
            return f"{type(error).__name__}; run `{_LOGS_COMMAND}`"
        return f"unexpected answer; run `{_LOGS_COMMAND}`"


def _bm25(text: str) -> models.Document:
    return models.Document(text=text, model=_BM25_MODEL, options=_BM25_OPTIONS)


def _to_chunk(payload: Mapping[str, Any]) -> Chunk:
    """Rebuild a chunk, or raise a `LookupError`, `TypeError`, or `ValueError`."""
    contract_date = payload["contract_date"]
    return Chunk(
        chunk_id=UUID(_expect(payload["chunk_id"], str)),
        doc_id=_expect(payload["doc_id"], str),
        metadata=DocumentMetadata(
            doc_type=DocType(payload["doc_type"]),
            access_level=AccessLevel(payload["access_level"]),
            entity=_expect(payload["entity"], str, type(None)),
            product=_expect(payload["product"], str, type(None)),
            contract_date=None if contract_date is None else date.fromisoformat(contract_date),
        ),
        section=_expect(payload["section"], str),
        chunk_index=_expect(payload["chunk_index"], int),
        text=_expect(payload["text"], str),
        token_count=_expect(payload["token_count"], int),
        content_hash=_expect(payload["content_hash"], str),
        embedding_model=_expect(payload["embedding_model"], str),
        fingerprint=_expect(payload["fingerprint"], str),
    )


def _expect(value: Any, *types: type) -> Any:
    if not isinstance(value, types):
        raise TypeError("unexpected type in a payload")
    return value


def _vector_norm(values: Sequence[float]) -> float | None:
    total = 0.0
    for item in values:
        if isinstance(item, bool) or not isinstance(item, int | float) or not math.isfinite(item):
            return None
        total += float(item) * float(item)
    norm = math.sqrt(total)
    return norm if math.isfinite(norm) and norm > 0.0 else None


def _cosine_from_point(
    dense_query: Vector, query_norm: float, raw_vector: Any, expected_dim: int
) -> float:
    if not isinstance(raw_vector, Mapping):
        raise ValueError("missing named dense vector in point")
    stored = raw_vector.get(DENSE_VECTOR)
    if not isinstance(stored, Sequence) or isinstance(stored, str | bytes):
        raise ValueError("missing dense vector values in point")
    if len(stored) != expected_dim:
        raise ValueError("stored dense vector dimension mismatch")
    stored_norm = _vector_norm(stored)
    if stored_norm is None:
        raise ValueError("stored dense vector has invalid norm")
    dot = sum(float(a) * float(b) for a, b in zip(dense_query, stored, strict=True))
    cosine = dot / (query_norm * stored_norm)
    return max(-1.0, min(1.0, cosine))
