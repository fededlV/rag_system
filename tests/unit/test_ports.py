"""Domain types and ports (S3.4, S5.2, S6.3)."""

import ast
import inspect
import sys
from collections.abc import Mapping, Sequence
from dataclasses import FrozenInstanceError, replace
from datetime import date
from pathlib import Path
from typing import Protocol, get_type_hints
from uuid import UUID

import pytest

from rag_system.domain import ports
from rag_system.domain.errors import (
    BudgetExceededError,
    CircuitOpenError,
    CostLedgerError,
    GenerationError,
    GuardrailError,
    PricingError,
    RateLimitError,
    RerankerError,
)
from rag_system.domain.models import (
    AccessLevel,
    AnswerResult,
    CachedAnswer,
    Chunk,
    Citation,
    DocType,
    Document,
    DocumentMetadata,
    GenerationResponse,
    RawCitation,
    RetrievalMode,
    RetrievalResult,
    Role,
    ScoredChunk,
    TokenUsage,
)
from rag_system.domain.ports import LLMClient, Reranker, ResponseCache, Tokenizer, VectorStore
from tests.fakes import FakeReranker, FakeResponseCache

SENTINEL = "sentinel-3f9a1c"

# The return types that cannot carry text of the corpus.
HARMLESS = (type(None), str, Mapping[str, frozenset[UUID]])

CONTRACT = DocumentMetadata(
    doc_type=DocType.CONTRACT,
    access_level=AccessLevel.SALES,
    entity="TechDrive Insurance",
    product="Carllm",
    contract_date=date(2025, 1, 15),
)
CHUNK = Chunk(
    chunk_id=UUID(int=1),
    doc_id="contracts/a.md",
    metadata=CONTRACT,
    section="Renewal",
    chunk_index=0,
    text="## Renewal\nThe term renews.",
    token_count=9,
    content_hash="hash",
    embedding_model="model@revision",
    fingerprint="fingerprint",
)


def members_without_a_role(port: type) -> list[str]:
    """Name the public members that can return content and do not require a role."""
    names = []
    for name, member in inspect.getmembers(port):
        if name.startswith("_"):
            continue
        function = member.fget if isinstance(member, property) else member
        assert callable(function)
        if get_type_hints(function).get("return") in HARMLESS:
            continue
        role = inspect.signature(function).parameters.get("role")
        hint = get_type_hints(function).get("role")
        if role is None or role.default is not inspect.Parameter.empty or hint is not Role:
            names.append(name)
    return names


def test_search_is_the_only_method_that_returns_content_and_requires_a_role() -> None:
    assert members_without_a_role(VectorStore) == []

    public = {name for name in dir(VectorStore) if not name.startswith("_")}
    assert public == {
        "sparse_model",
        "point_ids",
        "prepare",
        "recreate",
        "delete",
        "add",
        "search",
        "search_hybrid",
    }
    assert list(inspect.signature(VectorStore.search).parameters) == [
        "self",
        "query",
        "role",
        "limit",
    ]


def test_the_check_detects_content_without_a_required_role() -> None:
    class Unsafe(Protocol):
        def scroll(self) -> Sequence[ScoredChunk]: ...
        def optional(self, role: Role = Role.ADMIN) -> Sequence[ScoredChunk]: ...
        def untyped(self, role: str) -> Sequence[ScoredChunk]: ...
        def unannotated(self): ...  # type: ignore[no-untyped-def]
        def safe(self, role: Role) -> Sequence[ScoredChunk]: ...

    assert members_without_a_role(Unsafe) == ["optional", "scroll", "unannotated", "untyped"]


def test_domain_imports_only_the_standard_library() -> None:
    assert ports.__file__ is not None
    for path in Path(ports.__file__).parent.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                modules = [node.module or ""]
            else:
                continue
            for module in modules:
                is_domain = module.startswith("rag_system.domain")
                assert is_domain or module.split(".")[0] in sys.stdlib_module_names, module


def test_types_are_immutable_and_their_repr_hides_the_text() -> None:
    document = Document(doc_id="employees/a.md", text=SENTINEL, content_hash="hash")
    chunk = replace(CHUNK, text=SENTINEL)

    with pytest.raises(FrozenInstanceError):
        document.text = "other"  # type: ignore[misc]
    for value in (document, chunk, ScoredChunk(chunk=chunk, score=0.5)):
        assert SENTINEL not in repr(value)


@pytest.mark.parametrize(
    ("metadata", "context"),
    [
        (
            CONTRACT,
            "[type=contract | product=Carllm | client=TechDrive Insurance | section=Renewal]",
        ),
        (
            replace(CONTRACT, doc_type=DocType.EMPLOYEE, entity="Alex Chen", product=None),
            "[type=employee | employee=Alex Chen | section=Renewal]",
        ),
        (
            replace(CONTRACT, doc_type=DocType.PRODUCT, entity="Carllm"),
            "[type=product | product=Carllm | section=Renewal]",
        ),
        (
            replace(CONTRACT, doc_type=DocType.COMPANY, entity=None, product=None),
            "[type=company | section=Renewal]",
        ),
    ],
)
def test_indexed_text_is_a_context_line_and_the_unmodified_text(
    metadata: DocumentMetadata, context: str
) -> None:
    chunk = replace(CHUNK, metadata=metadata)

    assert chunk.indexed_text == f"{context}\n{CHUNK.text}"
    assert context not in chunk.text


def test_payload_has_the_exact_fields() -> None:
    assert CHUNK.to_payload() == {
        "chunk_id": "00000000-0000-0000-0000-000000000001",
        "doc_id": "contracts/a.md",
        "doc_type": "contract",
        "entity": "TechDrive Insurance",
        "product": "Carllm",
        "contract_date": "2025-01-15",
        "section": "Renewal",
        "language": "en",
        "access_level": "sales",
        "content_hash": "hash",
        "fingerprint": "fingerprint",
        "chunk_index": 0,
        "token_count": 9,
        "embedding_model": "model@revision",
        "text": "## Renewal\nThe term renews.",
    }


def test_generation_types_are_immutable_and_hide_text_in_repr() -> None:
    usage = TokenUsage(input_tokens=100, output_tokens=20)
    raw = RawCitation(
        search_result_index=0,
        source="employees/a.md",
        title="employees/a.md | Compensation",
        cited_text=SENTINEL,
        start_block_index=0,
        end_block_index=1,
    )
    citation = Citation(
        chunk_id=UUID(int=1),
        doc_id="employees/a.md",
        section="Compensation",
        cited_text=SENTINEL,
    )
    response = GenerationResponse(
        text=SENTINEL,
        raw_citations=(raw,),
        usage=usage,
        stop_reason="end_turn",
        model="claude-haiku-5-5",
        cost_usd=0.001,
        budget_spent_usd=0.001,
    )
    result = AnswerResult(
        answer=SENTINEL,
        abstained=False,
        citations=(citation,),
        role=Role.HR,
        model="claude-haiku-5-5",
        usage=usage,
        cost_usd=0.001,
        budget_spent_usd=0.001,
        budget_limit_usd=5.0,
        retrieval_ms=12.5,
        generation_ms=250.0,
    )

    for value in (raw, citation, response, result):
        assert SENTINEL not in repr(value)
    with pytest.raises(FrozenInstanceError):
        result.answer = "other"  # type: ignore[misc]


def test_llm_client_and_tokenizer_ports_expose_expected_signatures() -> None:
    assert "count_query_input" in dir(Tokenizer)
    assert "prompt_version" in dir(LLMClient)
    assert list(inspect.signature(LLMClient.generate).parameters) == [
        "self",
        "question",
        "chunks",
        "as_of_date",
    ]
    for error_cls in (
        PricingError,
        BudgetExceededError,
        CostLedgerError,
        GenerationError,
        RerankerError,
    ):
        assert issubclass(error_cls, Exception)


def test_hybrid_domain_types_and_reranker_port() -> None:
    scored = ScoredChunk(chunk=CHUNK, score=0.033, dense_score=0.88)
    assert scored.dense_score == 0.88
    assert ScoredChunk(chunk=CHUNK, score=0.9).dense_score is None

    mode: RetrievalMode = "hybrid"
    retrieval = RetrievalResult(
        hits=(scored,),
        evidence_score=0.88,
        language="es",
        mode=mode,
        degraded=True,
        reranked=False,
    )
    assert retrieval.degraded is True
    assert retrieval.reranked is False
    assert SENTINEL not in repr(replace(scored, chunk=replace(CHUNK, text=SENTINEL)))

    result = AnswerResult(
        answer="ok",
        abstained=False,
        citations=(),
        role=Role.VIEWER,
        model="claude-haiku-5-5",
        usage=None,
        cost_usd=0.0,
        budget_spent_usd=0.0,
        budget_limit_usd=5.0,
        retrieval_ms=1.0,
        generation_ms=None,
    )
    assert result.degraded is False

    assert list(inspect.signature(Reranker.rerank).parameters) == [
        "self",
        "query",
        "chunks",
        "top_k",
        "timeout_seconds",
    ]
    assert "dimension" in dir(ports.Embedder)
    assert "collection_slug" in dir(ports.Embedder)
    reranker: Reranker = FakeReranker()
    reranker.load()
    reranked = reranker.rerank("q", [CHUNK], top_k=1, timeout_seconds=1.0)
    assert len(reranked) == 1
    assert reranked[0].chunk == CHUNK


def test_phase5_domain_errors_cached_answer_and_cache_port() -> None:
    assert issubclass(CircuitOpenError, GenerationError)
    assert issubclass(GuardrailError, Exception)
    assert issubclass(RateLimitError, Exception)

    cached = CachedAnswer(
        answer=SENTINEL,
        abstained=False,
        citations=(),
        model="claude-haiku-5-5",
        prompt_version="v1",
        degraded=False,
    )
    assert SENTINEL not in repr(cached)
    with pytest.raises(FrozenInstanceError):
        cached.answer = "other"  # type: ignore[misc]

    result = AnswerResult(
        answer="ok",
        abstained=False,
        citations=(),
        role=Role.VIEWER,
        model="claude-haiku-5-5",
        usage=None,
        cost_usd=0.0,
        budget_spent_usd=0.0,
        budget_limit_usd=5.0,
        retrieval_ms=1.0,
        generation_ms=None,
    )
    assert result.prompt_version == "v1"
    assert result.cached is False
    assert result.budget_warning is False

    cache: ResponseCache = FakeResponseCache()
    assert cache.get("k1") is None
    cache.set("k1", cached, ttl_seconds=60)
    assert cache.get("k1") == cached
    assert cache.clear() == 1
    assert cache.get("k1") is None
