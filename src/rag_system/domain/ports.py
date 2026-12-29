"""Protocols that the application depends on, instead of on concrete SDKs."""

from collections.abc import Collection, Mapping, Sequence
from datetime import date
from typing import Protocol
from uuid import UUID

from rag_system.domain.models import CachedAnswer, Chunk, GenerationResponse, Role, ScoredChunk

type Vector = tuple[float, ...]


class Tokenizer(Protocol):
    """Counts tokens as the dense model does. It never truncates a text."""

    @property
    def max_input_tokens(self) -> int:
        """The longest input that the dense model accepts."""
        ...

    def count(self, text: str) -> int:
        """Count the tokens of the text alone, without special tokens."""
        ...

    def count_passage_input(self, text: str) -> int:
        """Count the complete input of a passage: prefix, text, and special tokens."""
        ...

    def count_query_input(self, text: str) -> int:
        """Count the complete input of a query: prefix, text, and special tokens."""
        ...


class Embedder(Protocol):
    """Calculates dense vectors. The adapter adds the prefixes that its model needs."""

    @property
    def model(self) -> str:
        """The identity of the model, as `<name>@<revision>`. It does not load the model."""
        ...

    @property
    def dimension(self) -> int:
        """The size of each dense vector produced by this model."""
        ...

    @property
    def collection_slug(self) -> str:
        """The model-specific suffix used in the Qdrant collection name."""
        ...

    def load(self) -> None:
        """Load the model, so that a failure appears before the first write."""
        ...

    def embed_passages(self, texts: Sequence[str]) -> Sequence[Vector]: ...

    def embed_query(self, text: str) -> Vector: ...


class VectorStore(Protocol):
    """Stores chunks. Only `search` returns their content, and it always requires a role."""

    @property
    def sparse_model(self) -> str:
        """The identity of the sparse model with its options."""
        ...

    def point_ids(self) -> Mapping[str, frozenset[UUID]]:
        """Return the point IDs stored for each `doc_id`. Without a collection, none."""
        ...

    def prepare(self) -> None:
        """Create what is missing of the collection, or fail if it is incompatible."""
        ...

    def recreate(self) -> None:
        """Delete the collection if it exists and recreate it with the expected schema."""
        ...

    def delete(self, doc_ids: Collection[str]) -> None:
        """Delete every point of the documents."""
        ...

    def add(self, chunks: Sequence[Chunk], vectors: Sequence[Vector]) -> None:
        """Insert the chunks with their dense vectors, in the same order."""
        ...

    def search(self, query: Vector | str, role: Role, limit: int) -> Sequence[ScoredChunk]:
        """Return the best chunks that the role can read.

        A vector searches the dense vectors, and a text searches with BM25.
        """
        ...

    def search_hybrid(
        self,
        dense_query: Vector,
        sparse_query: str,
        role: Role,
        limit: int,
        *,
        rrf_k: int,
        prefetch_limit: int,
    ) -> Sequence[ScoredChunk]:
        """Fuse role-filtered dense and BM25 branches with explicit RRF `k`."""
        ...


class LLMClient(Protocol):
    """Generates grounded answers with native citations from retrieved chunks."""

    @property
    def model(self) -> str:
        """The configured model identifier used for generation and pricing."""
        ...

    @property
    def prompt_version(self) -> str:
        """The registered prompt template version used for generation."""
        ...

    def generate(
        self,
        question: str,
        chunks: Sequence[Chunk],
        *,
        as_of_date: date | None = None,
    ) -> GenerationResponse: ...


class Reranker(Protocol):
    """Re-scores candidate chunks for a query within an explicit timeout."""

    @property
    def model(self) -> str:
        """The identity of the reranker model, as `<name>@<revision>`."""
        ...

    def load(self) -> None:
        """Load the reranker model eagerly before timed queries run."""
        ...

    def rerank(
        self,
        query: str,
        chunks: Sequence[Chunk],
        *,
        top_k: int,
        timeout_seconds: float,
    ) -> Sequence[ScoredChunk]: ...


class ResponseCache(Protocol):
    """Role-partitioned cache for verified non-confidential answers and gate abstentions."""

    def get(self, key: str) -> CachedAnswer | None: ...

    def set(self, key: str, value: CachedAnswer, *, ttl_seconds: int) -> None: ...

    def clear(self) -> int: ...
