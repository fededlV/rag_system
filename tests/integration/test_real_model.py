"""Checks with the real model files (S3.3, S3.5, S4.1, S4.5).

Run them with `uv run --no-sync pytest -m model`, after `rag download-models`.
"""

import math
from pathlib import Path

import pytest

from rag_system.config import load_settings
from rag_system.domain.models import Chunk
from rag_system.domain.ports import Vector
from rag_system.evaluation import load_dataset
from rag_system.ingestion.chunker import chunk_document
from rag_system.ingestion.loader import load_corpus
from rag_system.ingestion.metadata import extract_metadata
from rag_system.retrieval.dense import E5Embedder, E5Tokenizer

ROOT = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.model


@pytest.fixture(scope="module")
def tokenizer() -> E5Tokenizer:
    return E5Tokenizer(load_settings().embedding.cache_dir)


@pytest.fixture(scope="module")
def embedder(tokenizer: E5Tokenizer) -> E5Embedder:
    return E5Embedder(load_settings().embedding.cache_dir, tokenizer)


@pytest.fixture(scope="module")
def corpus(tokenizer: E5Tokenizer) -> dict[str, tuple[str, tuple[Chunk, ...]]]:
    settings = load_settings().chunking
    return {
        document.doc_id: (
            document.text,
            chunk_document(
                document,
                extract_metadata(document),
                tokenizer,
                max_tokens=settings.max_tokens,
                overlap_tokens=settings.overlap_tokens,
                embedding_model=E5Embedder.model,
                sparse_model="sparse",
            ),
        )
        for document in load_corpus(ROOT / "knowledge-base")
    }


def similarity(first: Vector, second: Vector) -> float:
    return sum(a * b for a, b in zip(first, second, strict=True))


def test_corpus_keeps_every_line_and_evidence_quote(
    corpus: dict[str, tuple[str, tuple[Chunk, ...]]],
) -> None:
    for doc_id, (text, chunks) in corpus.items():
        lines = {line for chunk in chunks for line in chunk.text.split("\n")}
        assert {line for line in text.split("\n") if line.strip()} <= lines, doc_id
    for case in load_dataset(ROOT / "evals/dataset.jsonl"):
        for item in case.evidence:
            _, chunks = corpus[item.doc_id]
            assert any(item.quote in chunk.text for chunk in chunks), item.doc_id


def test_every_chunk_of_the_corpus_fits_in_the_model(
    corpus: dict[str, tuple[str, tuple[Chunk, ...]]], tokenizer: E5Tokenizer
) -> None:
    chunks = [chunk for _, group in corpus.values() for chunk in group]
    sizes = [tokenizer.count_passage_input(chunk.indexed_text) for chunk in chunks]

    print(f"chunks={len(chunks)} longest_input={max(sizes)}")
    assert max(sizes) <= tokenizer.max_input_tokens
    assert max(chunk.token_count for chunk in chunks) <= load_settings().chunking.max_tokens


def test_vectors_are_normalized_and_do_not_depend_on_the_batch(embedder: E5Embedder) -> None:
    texts = ["Carllm", "Renewal terms of the contract. " * 10, "Core values. " * 100]

    together = embedder.embed_passages(texts)

    for text, vector in zip(texts, together, strict=True):
        [alone] = embedder.embed_passages([text])
        assert len(vector) == 384
        assert math.hypot(*vector) == pytest.approx(1, abs=1e-3)
        assert vector == pytest.approx(alone, abs=1e-4)


def test_spanish_question_is_closer_to_its_english_answer(embedder: E5Embedder) -> None:
    query = embedder.embed_query("¿Cuánto cuesta el plan básico de Carllm?")
    answer, other = embedder.embed_passages(
        ["Carllm Basic Tier: $1,000/month", "Core Values: innovation and integrity"]
    )

    print(f"answer={similarity(query, answer):.4f} other={similarity(query, other):.4f}")
    assert similarity(query, answer) - similarity(query, other) >= 0.05
