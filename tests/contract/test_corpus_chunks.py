"""The chunks of the real corpus, with a fake tokenizer (S3.2, S3.3)."""

from pathlib import Path

import pytest

from rag_system.domain.models import Chunk
from rag_system.evaluation import load_dataset
from rag_system.ingestion.chunker import chunk_document
from rag_system.ingestion.loader import load_corpus
from rag_system.ingestion.metadata import extract_metadata
from tests.fakes import FakeTokenizer

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module", params=[400, 150])
def corpus(request: pytest.FixtureRequest) -> dict[str, tuple[str, tuple[Chunk, ...]]]:
    """The text and the chunks of each document, also with a size that divides more sections."""
    return {
        document.doc_id: (
            document.text,
            chunk_document(
                document,
                extract_metadata(document),
                FakeTokenizer(),
                max_tokens=request.param,
                overlap_tokens=40,
                embedding_model="fake@1",
                sparse_model="fake",
            ),
        )
        for document in load_corpus(ROOT / "knowledge-base")
    }


def test_every_line_is_in_a_chunk(corpus: dict[str, tuple[str, tuple[Chunk, ...]]]) -> None:
    for doc_id, (text, chunks) in corpus.items():
        lines = {line for chunk in chunks for line in chunk.text.split("\n")}
        assert {line for line in text.split("\n") if line.strip()} <= lines, doc_id
        assert all(chunk.section for chunk in chunks), doc_id


def test_every_evidence_quote_is_inside_one_chunk(
    corpus: dict[str, tuple[str, tuple[Chunk, ...]]],
) -> None:
    evidence = [
        item for case in load_dataset(ROOT / "evals/dataset.jsonl") for item in case.evidence
    ]

    assert evidence
    for item in evidence:
        _, chunks = corpus[item.doc_id]
        assert any(item.quote in chunk.text for chunk in chunks), item.doc_id


def test_identifiers_are_unique_in_the_corpus(
    corpus: dict[str, tuple[str, tuple[Chunk, ...]]],
) -> None:
    identifiers = [chunk.chunk_id for _, chunks in corpus.values() for chunk in chunks]

    assert len(identifiers) == len(set(identifiers)) > 400
