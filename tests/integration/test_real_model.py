"""Checks with the real model files (S3.3, S3.5, S4.1, S4.5), and the limits of `rag ingest`.

Run them with `uv run --no-sync pytest -m model`, after `rag download-models`. They also need the
local Qdrant.
"""

import math
import os
import resource
import subprocess
import sys
import time
from pathlib import Path

import pytest
from qdrant_client import QdrantClient

from rag_system.config import QdrantSettings, load_settings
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


def test_ingestion_respects_its_time_and_memory_limits(
    client: QdrantClient, qdrant_settings: QdrantSettings
) -> None:
    environment = os.environ | {
        "RAG_QDRANT__COLLECTION_PREFIX": qdrant_settings.collection_prefix,
        "RAG_EMBEDDING__MODEL": "e5-small",
    }

    def run() -> tuple[float, str]:
        started = time.monotonic()
        # Its own process, to measure its start and its memory.
        result = subprocess.run(  # noqa: S603 - a fixed command
            [Path(sys.executable).with_name("rag"), "ingest"],
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
        seconds = time.monotonic() - started
        assert (result.returncode, result.stderr) == (0, "")
        return seconds, result.stdout

    full_seconds, full = run()
    # In KiB on Linux: the largest of the finished child processes.
    peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss * 1024
    repeated_seconds, repeated = run()

    print(f"full={full_seconds:.1f}s unchanged={repeated_seconds:.1f}s peak={peak / 1e9:.2f}GB")
    assert "added=76 updated=0 removed=0 unchanged=0" in full
    assert "added=0 updated=0 removed=0 unchanged=76" in repeated
    assert full_seconds <= 6 * 60
    assert repeated_seconds <= 20
    assert peak <= 2e9
