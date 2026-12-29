"""Generation service: evidence gate, RBAC, citation verification, stop_reason (S6.1-S6.4)."""

import json
import logging
from pathlib import Path

import pytest

from rag_system.domain.errors import GenerationError
from rag_system.domain.models import (
    GenerationResponse,
    RawCitation,
    Role,
    TokenUsage,
)
from rag_system.generation.prompts import abstention_message
from rag_system.generation.service import answer_question
from tests.fakes import FakeEmbedder, FakeLLMClient, MemoryStore, make_chunk

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests/fixtures/anthropic_search_result_response.json"


def _store_with_chunks(*chunks_and_scores: tuple[str, str, str, float]) -> MemoryStore:
    store = MemoryStore()
    store.prepare()
    embedder = FakeEmbedder()
    for idx, (doc_id, access_level, text, score) in enumerate(chunks_and_scores):
        chunk = make_chunk(doc_id, index=idx, text=text, access_level=access_level)
        store.add([chunk], embedder.embed_passages([chunk.indexed_text]))
        store.scores[chunk.chunk_id] = score
    return store


def test_pre_llm_gate_abstains_on_empty_or_low_score_and_preserves_budget_spent() -> None:
    store = _store_with_chunks(("products/Carllm.md", "public", "Basic Tier: $1,000", 0.75))
    llm = FakeLLMClient()

    result = answer_question(
        "¿Cómo se prepara una tortilla?",
        Role.VIEWER,
        embedder=FakeEmbedder(),
        store=store,
        llm=llm,
        top_k=5,
        min_score=0.80,
        budget_spent_usd=1.25,
        budget_limit_usd=5.0,
    )

    assert result.abstained is True
    assert result.answer == abstention_message("es")
    assert result.citations == ()
    assert result.usage is None
    assert result.cost_usd == 0.0
    assert result.budget_spent_usd == 1.25
    assert result.budget_limit_usd == 5.0
    assert result.generation_ms is None
    assert llm.calls == []
    assert store.search_roles == [Role.VIEWER]


def test_rbac_blocks_restricted_chunks_and_triggers_gate_abstention() -> None:
    store = _store_with_chunks(("employees/alex.md", "hr_confidential", "Salary: $120,000", 0.95))
    llm = FakeLLMClient()

    result = answer_question(
        "What is Alex's salary?",
        Role.VIEWER,
        embedder=FakeEmbedder(),
        store=store,
        llm=llm,
        top_k=5,
        min_score=0.80,
        budget_spent_usd=0.0,
        budget_limit_usd=5.0,
    )

    assert result.abstained is True
    assert result.answer == abstention_message("en")
    assert llm.calls == []
    assert store.search_roles == [Role.VIEWER]


def test_single_and_multi_block_citations_across_blank_lines_verify_and_deduplicate() -> None:
    text = "## Pricing\n\n- Basic: $1,000\n\n- Pro: $2,500"
    store = _store_with_chunks(("products/Carllm.md", "public", text, 0.91))
    # Covers both space-joined and directly concatenated multi-block cited_text, plus duplicate.
    response = GenerationResponse(
        text="Basic is $1,000 and Pro is $2,500.",
        raw_citations=(
            RawCitation(
                search_result_index=0,
                source="products/Carllm.md",
                title="products/Carllm.md | Pricing",
                cited_text="- Basic: $1,000- Pro: $2,500",
                start_block_index=1,
                end_block_index=3,
            ),
            RawCitation(
                search_result_index=0,
                source="products/Carllm.md",
                title="products/Carllm.md | Pricing",
                cited_text="- Basic: $1,000 - Pro: $2,500",
                start_block_index=1,
                end_block_index=3,
            ),
        ),
        usage=TokenUsage(input_tokens=200, output_tokens=30),
        stop_reason="end_turn",
        model="claude-haiku-5-5",
        cost_usd=0.000035,
        budget_spent_usd=0.000035,
    )
    llm = FakeLLMClient(response=response)

    result = answer_question(
        "What are the tiers?",
        Role.VIEWER,
        embedder=FakeEmbedder(),
        store=store,
        llm=llm,
        top_k=5,
        min_score=0.80,
        budget_spent_usd=0.0,
        budget_limit_usd=5.0,
    )

    assert result.abstained is False
    assert result.answer == "Basic is $1,000 and Pro is $2,500."
    assert len(result.citations) == 1
    assert result.citations[0].doc_id == "products/Carllm.md"
    assert result.citations[0].cited_text == "- Basic: $1,000\n- Pro: $2,500"


def test_real_recorded_wire_fixture_citations_pass_s6_3_verifier() -> None:
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    chunk_info = fixture["chunk"]
    store = _store_with_chunks((chunk_info["doc_id"], "public", chunk_info["text"], 0.92))
    raw_cits = tuple(
        RawCitation(
            search_result_index=c["search_result_index"],
            source=c["source"],
            title=c["title"],
            cited_text=c["cited_text"],
            start_block_index=c["start_block_index"],
            end_block_index=c["end_block_index"],
        )
        for block in fixture["response"]["content"]
        if block.get("type") == "text"
        for c in block.get("citations", [])
        if c.get("type") == "search_result_location"
    )
    resp = GenerationResponse(
        text="Basic is $1,000/month and Enterprise is $5,000/month.",
        raw_citations=raw_cits,
        usage=TokenUsage(input_tokens=1419, output_tokens=415),
        stop_reason="end_turn",
        model="claude-haiku-5-5",
        cost_usd=0.000349,
        budget_spent_usd=0.000349,
    )
    result = answer_question(
        "What are the prices?",
        Role.VIEWER,
        embedder=FakeEmbedder(),
        store=store,
        llm=FakeLLMClient(response=resp),
        top_k=5,
        min_score=0.80,
        budget_spent_usd=0.0,
        budget_limit_usd=5.0,
    )

    assert result.abstained is False
    assert len(result.citations) == 2


@pytest.mark.parametrize(
    "bad_citation",
    [
        RawCitation(1, "products/Carllm.md", "t", "Line one", 0, 1),  # out of range index
        RawCitation(-1, "products/Carllm.md", "t", "Line one", 0, 1),  # negative index
        RawCitation(0, "products/Other.md", "t", "Line one", 0, 1),  # wrong source
        RawCitation(0, "products/Carllm.md", "t", "Line one", 1, 1),  # start == end
        RawCitation(0, "products/Carllm.md", "t", "Line one", 0, 5),  # end > len(blocks)
        RawCitation(0, "products/Carllm.md", "t", "Line one", -1, 1),  # negative start
        RawCitation(0, "products/Carllm.md", "t", "Altered text", 0, 1),  # altered text
    ],
)
def test_mixed_valid_and_invalid_citation_fails_closed_to_abstention(
    bad_citation: RawCitation, caplog: pytest.LogCaptureFixture
) -> None:
    store = _store_with_chunks(("products/Carllm.md", "public", "Line one\nLine two", 0.90))
    good_citation = RawCitation(0, "products/Carllm.md", "t", "Line one", 0, 1)
    resp = GenerationResponse(
        text="Claimed answer.",
        raw_citations=(good_citation, bad_citation),
        usage=TokenUsage(input_tokens=100, output_tokens=20),
        stop_reason="end_turn",
        model="claude-haiku-5-5",
        cost_usd=0.0001,
        budget_spent_usd=0.0001,
    )

    with caplog.at_level(logging.WARNING):
        result = answer_question(
            "What is line one?",
            Role.VIEWER,
            embedder=FakeEmbedder(),
            store=store,
            llm=FakeLLMClient(response=resp),
            top_k=5,
            min_score=0.80,
            budget_spent_usd=0.0,
            budget_limit_usd=5.0,
        )

    assert result.abstained is True
    assert result.citations == ()
    assert result.cost_usd == 0.0001
    assert any(rec.msg == "citation.rejected" for rec in caplog.records)


def test_refusal_and_zero_citations_abstain_while_non_end_turn_raises() -> None:
    store = _store_with_chunks(("products/Carllm.md", "public", "Line one", 0.90))
    for stop_reason in ("refusal", "end_turn"):
        resp = GenerationResponse(
            text="Cannot answer.",
            raw_citations=(),
            usage=TokenUsage(input_tokens=100, output_tokens=10),
            stop_reason=stop_reason,
            model="claude-haiku-5-5",
            cost_usd=0.0001,
            budget_spent_usd=0.0001,
        )
        result = answer_question(
            "Unknown?",
            Role.VIEWER,
            embedder=FakeEmbedder(),
            store=store,
            llm=FakeLLMClient(response=resp),
            top_k=5,
            min_score=0.80,
            budget_spent_usd=0.0,
            budget_limit_usd=5.0,
        )
        assert result.abstained is True
        assert result.citations == ()

    for bad_reason in ("max_tokens", "model_context_window_exceeded"):
        resp = GenerationResponse(
            text="Truncated.",
            raw_citations=(RawCitation(0, "products/Carllm.md", "t", "Line one", 0, 1),),
            usage=TokenUsage(input_tokens=100, output_tokens=1024),
            stop_reason=bad_reason,
            model="claude-haiku-5-5",
            cost_usd=0.0005,
            budget_spent_usd=0.0005,
        )
        with pytest.raises(GenerationError, match=bad_reason):
            answer_question(
                "What?",
                Role.VIEWER,
                embedder=FakeEmbedder(),
                store=store,
                llm=FakeLLMClient(response=resp),
                top_k=5,
                min_score=0.80,
                budget_spent_usd=0.0,
                budget_limit_usd=5.0,
            )


def test_answer_question_rejects_invalid_retriever_or_pair_combinations() -> None:
    from rag_system.retrieval.hybrid import HybridRetriever

    store = MemoryStore()
    embedder = FakeEmbedder()
    retriever = HybridRetriever(embedder, store, mode="hybrid")
    llm = FakeLLMClient()

    for kwargs in (
        {"embedder": None, "store": None, "retriever": None},
        {"embedder": embedder, "store": None, "retriever": None},
        {"embedder": None, "store": store, "retriever": None},
        {"embedder": embedder, "store": store, "retriever": retriever},
        {"embedder": embedder, "store": None, "retriever": retriever},
    ):
        with pytest.raises(ValueError, match="retriever"):
            answer_question(
                "What?",
                Role.VIEWER,
                llm=llm,
                top_k=5,
                min_score=0.80,
                budget_spent_usd=0.0,
                budget_limit_usd=5.0,
                **kwargs,
            )


def test_answer_question_uses_reranker_threshold_and_propagates_degraded() -> None:
    from rag_system.domain.errors import RerankerError
    from rag_system.retrieval.hybrid import HybridRetriever
    from tests.fakes import FakeReranker, unit_vector

    store = MemoryStore()
    chunk = make_chunk("products/Carllm.md", 0, "Line one\nLine two")
    store.add([chunk], [unit_vector(0)])
    store.scores[chunk.chunk_id] = 0.03
    store.dense_scores[chunk.chunk_id] = 0.85

    # Reranked: score 0.60 >= reranker_min_score 0.50 (even though < dense min_score 0.80).
    reranked_retriever = HybridRetriever(
        FakeEmbedder(),
        store,
        mode="hybrid",
        reranker=FakeReranker(scores={chunk.chunk_id: 0.60}),
    )
    llm = FakeLLMClient()
    ok = answer_question(
        "What?",
        Role.VIEWER,
        retriever=reranked_retriever,
        llm=llm,
        top_k=5,
        min_score=0.80,
        reranker_min_score=0.50,
        budget_spent_usd=0.0,
        budget_limit_usd=5.0,
    )
    assert ok.abstained is False
    assert ok.degraded is False

    # Degraded fallback: uses dense min_score 0.80 (dense_score=0.85 passes) and sets degraded=True.
    degraded_retriever = HybridRetriever(
        FakeEmbedder(),
        store,
        mode="hybrid",
        reranker=FakeReranker(rerank_error=RerankerError("timeout")),
    )
    degraded = answer_question(
        "What?",
        Role.VIEWER,
        retriever=degraded_retriever,
        llm=FakeLLMClient(),
        top_k=5,
        min_score=0.80,
        reranker_min_score=0.95,
        budget_spent_usd=0.0,
        budget_limit_usd=5.0,
    )
    assert degraded.abstained is False
    assert degraded.degraded is True

    # Empty hits ALWAYS abstain even when min_score == 0.0.
    empty_retriever = HybridRetriever(FakeEmbedder(), MemoryStore(), mode="hybrid")
    empty_llm = FakeLLMClient()
    empty = answer_question(
        "What?",
        Role.VIEWER,
        retriever=empty_retriever,
        llm=empty_llm,
        top_k=5,
        min_score=0.0,
        budget_spent_usd=0.0,
        budget_limit_usd=5.0,
    )
    assert empty.abstained is True
    assert empty_llm.calls == []
