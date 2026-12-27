"""Stores the chunks in Qdrant, which also calculates their BM25 vectors.

Errors name the cause and never repeat an answer of the server, which can quote the corpus.
"""

import math
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import httpx
from pydantic import ValidationError
from qdrant_client import QdrantClient, models
from qdrant_client.http.exceptions import ResponseHandlingException, UnexpectedResponse

from rag_system.config import QdrantSettings
from rag_system.domain.errors import VectorStoreError
from rag_system.retrieval.dense import DIMENSION
from rag_system.security.rbac import ACCESS_LEVEL_KEY

DENSE_VECTOR = "dense"
SPARSE_VECTOR = "sparse"
DOCUMENT_KEY = "doc_id"

_COLLECTION_SUFFIX = f"multilingual_e5_small_{DIMENSION}"
_INDEXED_KEYS = (ACCESS_LEVEL_KEY, DOCUMENT_KEY)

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

    def __init__(self, client: QdrantClient, settings: QdrantSettings) -> None:
        self._client = client
        self._settings = settings
        self.collection = f"{settings.collection_prefix}_{_COLLECTION_SUFFIX}"

    def prepare(self) -> None:
        with self._translated_errors():
            if not self._client.collection_exists(self.collection):
                self._client.create_collection(
                    self.collection,
                    vectors_config={
                        DENSE_VECTOR: models.VectorParams(
                            size=DIMENSION, distance=models.Distance.COSINE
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

    def _check_schema(self, params: models.CollectionParams) -> None:
        dense = params.vectors if isinstance(params.vectors, dict) else {}
        vector = dense.get(DENSE_VECTOR)
        if (
            set(dense) != {DENSE_VECTOR}
            or vector is None
            or (vector.size, vector.distance) != (DIMENSION, models.Distance.COSINE)
            or vector.multivector_config is not None
        ):
            self._reject_schema(
                "dense", f"one named `{DENSE_VECTOR}`, of size {DIMENSION} and cosine distance"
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
        except (ValidationError, ValueError, TypeError, AssertionError):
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
