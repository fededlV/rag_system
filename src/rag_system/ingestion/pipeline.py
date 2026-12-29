"""Brings the index to the state of the corpus, and does nothing for current documents.

The store is the only record of what is indexed. A document is current if the identifiers of its
stored points are exactly the expected ones, so the next run repairs an interrupted one.
"""

import hashlib
import json
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from rag_system.config import ChunkingSettings
from rag_system.domain.errors import CorpusError
from rag_system.domain.models import Chunk, DocType, DocumentMetadata
from rag_system.domain.ports import Embedder, Tokenizer, VectorStore
from rag_system.ingestion.chunker import chunk_document
from rag_system.ingestion.loader import load_corpus
from rag_system.ingestion.metadata import extract_metadata


@dataclass(frozen=True)
class ContractCoverage:
    """How many contracts have each field that is extracted from their text."""

    total: int
    entity: int
    product: int
    contract_date: int


@dataclass(frozen=True)
class IngestionReport:
    """What a run did, and the version of the resulting index."""

    added: int
    updated: int
    removed: int
    unchanged: int
    chunks: int
    embedded: int
    contracts: ContractCoverage
    index_version: str


def ingest(
    corpus_dir: Path,
    *,
    chunking: ChunkingSettings,
    tokenizer: Tokenizer,
    embedder: Embedder,
    store: VectorStore,
    recreate: bool = False,
) -> IngestionReport:
    """Index the corpus. Everything that can be checked is checked before the first write."""
    corpus = _split_corpus(corpus_dir, chunking, tokenizer, embedder, store)
    if recreate:
        embedder.load()
        store.recreate()
        stored: Mapping[str, frozenset[object]] = {}
        removed: list[str] = []
        changed = list(corpus.keys())
    else:
        stored = store.point_ids()
        removed = sorted(stored.keys() - corpus.keys())
        changed = [
            doc_id
            for doc_id, chunks in corpus.items()
            if stored.get(doc_id) != frozenset(chunk.chunk_id for chunk in chunks)
        ]
        if changed:
            embedder.load()
        store.prepare()
    if removed:
        store.delete(removed)
    for doc_id in changed:
        chunks = corpus[doc_id]
        vectors = embedder.embed_passages([chunk.indexed_text for chunk in chunks])
        if doc_id in stored:
            # Before the insertion: a text must not be found with an outdated access level.
            store.delete([doc_id])
        store.add(chunks, vectors)

    updated = sum(doc_id in stored for doc_id in changed)
    return IngestionReport(
        added=len(changed) - updated,
        updated=updated,
        removed=len(removed),
        unchanged=len(corpus) - len(changed),
        chunks=sum(map(len, corpus.values())),
        embedded=sum(len(corpus[doc_id]) for doc_id in changed),
        contracts=_measure_coverage([chunks[0].metadata for chunks in corpus.values()]),
        index_version=_index_version(corpus),
    )


def _split_corpus(
    corpus_dir: Path,
    chunking: ChunkingSettings,
    tokenizer: Tokenizer,
    embedder: Embedder,
    store: VectorStore,
) -> dict[str, tuple[Chunk, ...]]:
    """Return the chunks of each document, ordered by `doc_id`."""
    corpus = {}
    for document in load_corpus(corpus_dir):
        chunks = chunk_document(
            document,
            extract_metadata(document),
            tokenizer,
            max_tokens=chunking.max_tokens,
            overlap_tokens=chunking.overlap_tokens,
            embedding_model=embedder.model,
            sparse_model=store.sparse_model,
        )
        limit = tokenizer.max_input_tokens
        if any(tokenizer.count_passage_input(chunk.indexed_text) > limit for chunk in chunks):
            raise CorpusError(
                f"{document.doc_id}: a chunk with its context exceeds the {limit} tokens of the"
                " embedding model; reduce `chunking.max_tokens`"
            )
        corpus[document.doc_id] = chunks
    return corpus


def _measure_coverage(documents: Collection[DocumentMetadata]) -> ContractCoverage:
    contracts = [metadata for metadata in documents if metadata.doc_type is DocType.CONTRACT]
    return ContractCoverage(
        total=len(contracts),
        entity=sum(metadata.entity is not None for metadata in contracts),
        product=sum(metadata.product is not None for metadata in contracts),
        contract_date=sum(metadata.contract_date is not None for metadata in contracts),
    )


def _index_version(corpus: Mapping[str, Sequence[Chunk]]) -> str:
    pairs = sorted((doc_id, chunks[0].fingerprint) for doc_id, chunks in corpus.items())
    return hashlib.sha256(json.dumps(pairs).encode("utf-8")).hexdigest()
