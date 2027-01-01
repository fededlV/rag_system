"""Core domain types shared across phases.

This package never imports third-party SDKs.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from typing import Literal
from uuid import UUID

type RetrievalMode = Literal["dense", "hybrid"]


class Role(StrEnum):
    """User roles for role-based retrieval."""

    VIEWER = "viewer"
    SALES = "sales"
    HR = "hr"
    ADMIN = "admin"


class AccessLevel(StrEnum):
    """Who can read a document. `security/rbac.py` maps each role to its levels."""

    PUBLIC = "public"
    SALES = "sales"
    HR_CONFIDENTIAL = "hr_confidential"


class DocType(StrEnum):
    """The type of a document, one for each top-level folder of the corpus."""

    COMPANY = "company"
    PRODUCT = "product"
    CONTRACT = "contract"
    EMPLOYEE = "employee"


CORPUS_LANGUAGE = "en"
_ENTITY_LABELS = {DocType.CONTRACT: "client", DocType.EMPLOYEE: "employee"}


@dataclass(frozen=True)
class Document:
    """A file of the corpus. The representation omits the text, which can be confidential."""

    doc_id: str
    text: str = field(repr=False)
    content_hash: str


@dataclass(frozen=True)
class DocumentMetadata:
    """What is known about a document. A field that could not be extracted is `None`."""

    doc_type: DocType
    access_level: AccessLevel
    entity: str | None
    product: str | None
    contract_date: date | None


@dataclass(frozen=True)
class Chunk:
    """A part of a document, ready to be indexed or cited."""

    chunk_id: UUID
    doc_id: str
    metadata: DocumentMetadata
    section: str
    chunk_index: int
    text: str = field(repr=False)
    token_count: int
    content_hash: str
    embedding_model: str
    fingerprint: str

    @property
    def indexed_text(self) -> str:
        """The text that the encoders receive: a line of context, then the chunk text."""
        metadata = self.metadata
        fields = [
            ("type", metadata.doc_type.value),
            ("product", metadata.product),
            (_ENTITY_LABELS.get(metadata.doc_type), metadata.entity),
            ("section", self.section),
        ]
        context = " | ".join(f"{label}={value}" for label, value in fields if label and value)
        return f"[{context}]\n{self.text}"

    def to_payload(self) -> dict[str, str | int | None]:
        """Return the fields as plain values, as the vector store keeps them."""
        metadata = self.metadata
        return {
            "chunk_id": str(self.chunk_id),
            "doc_id": self.doc_id,
            "doc_type": metadata.doc_type.value,
            "entity": metadata.entity,
            "product": metadata.product,
            "contract_date": metadata.contract_date.isoformat() if metadata.contract_date else None,
            "section": self.section,
            "language": CORPUS_LANGUAGE,
            "access_level": metadata.access_level.value,
            "content_hash": self.content_hash,
            "fingerprint": self.fingerprint,
            "chunk_index": self.chunk_index,
            "token_count": self.token_count,
            "embedding_model": self.embedding_model,
            "text": self.text,
        }


@dataclass(frozen=True)
class ScoredChunk:
    """A search result.

    BM25 scores depend on documents that the role cannot read, so they are never shown to users.
    `dense_score` carries dense cosine similarity for hybrid search so the evidence gate never
    uses rank-based RRF scores.
    """

    chunk: Chunk
    score: float
    dense_score: float | None = None


@dataclass(frozen=True)
class RetrievalResult:
    """The output of one retrieval pipeline execution."""

    hits: tuple[ScoredChunk, ...]
    evidence_score: float
    language: Literal["es", "en"]
    mode: RetrievalMode
    degraded: bool = False
    reranked: bool = False


@dataclass(frozen=True)
class TokenUsage:
    """Token counts reported by a language model call."""

    input_tokens: int
    output_tokens: int
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0


@dataclass(frozen=True)
class RawCitation:
    """An unverified `search_result_location` citation returned by the LLM adapter."""

    search_result_index: int
    source: str
    title: str
    cited_text: str = field(repr=False)
    start_block_index: int = 0
    end_block_index: int = 0


@dataclass(frozen=True)
class Citation:
    """A citation verified against a retrieved chunk."""

    chunk_id: UUID
    doc_id: str
    section: str
    cited_text: str = field(repr=False)


@dataclass(frozen=True)
class GenerationResponse:
    """The parsed result of one `LLMClient.generate` call."""

    text: str = field(repr=False)
    raw_citations: tuple[RawCitation, ...]
    usage: TokenUsage
    stop_reason: str
    model: str
    cost_usd: float
    budget_spent_usd: float


@dataclass(frozen=True)
class CachedAnswer:
    """A cacheable grounded answer or pre-LLM abstention (never `hr_confidential`)."""

    answer: str = field(repr=False)
    abstained: bool
    citations: tuple[Citation, ...]
    model: str
    prompt_version: str
    degraded: bool


@dataclass(frozen=True)
class AnswerResult:
    """The end-to-end answer or abstention returned by `answer_question`."""

    answer: str = field(repr=False)
    abstained: bool
    citations: tuple[Citation, ...]
    role: Role
    model: str
    usage: TokenUsage | None
    cost_usd: float
    budget_spent_usd: float
    budget_limit_usd: float
    retrieval_ms: float
    generation_ms: float | None
    degraded: bool = False
    prompt_version: str = "v1"
    cached: bool = False
    budget_warning: bool = False
    # `None` when a cached answer skipped the retrieval.
    language: Literal["es", "en"] | None = None
    retrieved_count: int | None = None
    rejected_citation_count: int = 0
