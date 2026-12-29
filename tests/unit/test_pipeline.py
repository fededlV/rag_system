"""Idempotent ingestion on an in-memory store (S3.5, S7)."""

import hashlib
import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from rag_system.config import ChunkingSettings
from rag_system.domain.errors import CorpusError
from rag_system.domain.models import AccessLevel, Document, DocumentMetadata
from rag_system.ingestion.metadata import extract_metadata
from rag_system.ingestion.pipeline import IngestionReport, ingest
from tests.fakes import FakeEmbedder, FakeTokenizer, Interrupted, MemoryStore

ROOT = Path(__file__).resolve().parents[2]
SENTINEL = "sentinel3f9a1c"
SETTINGS = ChunkingSettings(max_tokens=400, overlap_tokens=40)
FILES = {
    "company/about.md": "# About\nText\n",
    "contracts/acme.md": (
        "# Contract with Acme for Carllm\n\n**Contract Date:** May 2, 2025\n\n"
        "## Terms\nOne\n\n## Renewal\nTwo\n"
    ),
    "contracts/draft.md": "# Contract with [Client] for Rellm\nSigned on [Date]\n",
    "employees/ana.md": "# HR Record\n\n# Ana Diaz\n\n## Pay\n100\n\n## Notes\nGood\n",
}


@pytest.fixture
def corpus(tmp_path: Path) -> Path:
    folder = tmp_path / "corpus"
    for name, text in FILES.items():
        write(folder, name, text)
    return folder


def write(corpus: Path, name: str, text: str) -> None:
    (corpus / name).parent.mkdir(parents=True, exist_ok=True)
    (corpus / name).write_text(text, encoding="utf-8")


def run(
    corpus: Path,
    store: MemoryStore,
    embedder: FakeEmbedder | None = None,
    chunking: ChunkingSettings = SETTINGS,
) -> IngestionReport:
    return ingest(
        corpus,
        chunking=chunking,
        tokenizer=FakeTokenizer(),
        embedder=embedder or FakeEmbedder(),
        store=store,
    )


def counts(report: IngestionReport) -> tuple[int, int, int, int]:
    return report.added, report.updated, report.removed, report.unchanged


def change_corpus(corpus: Path) -> None:
    """Modify, add, and delete one document."""
    write(corpus, "employees/ana.md", FILES["employees/ana.md"].replace("100", "200"))
    write(corpus, "company/new.md", "# New\nText\n")
    (corpus / "contracts/acme.md").unlink()


def test_first_run_indexes_the_real_corpus() -> None:
    store, embedder = MemoryStore(), FakeEmbedder()

    report = run(ROOT / "knowledge-base", store, embedder)

    assert counts(report) == (76, 0, 0, 0)
    assert report.chunks == report.embedded == len(store.points) == len(embedder.texts)
    assert set(embedder.texts) == {chunk.indexed_text for chunk in store.points.values()}
    assert len(store.point_ids()) == 76
    coverage = report.contracts
    assert (coverage.total, coverage.entity, coverage.product, coverage.contract_date) == (
        32,
        32,
        32,
        29,
    )


def test_second_run_embeds_and_writes_nothing(corpus: Path) -> None:
    store = MemoryStore()
    first = run(corpus, store)
    store.operations.clear()
    embedder = FakeEmbedder()

    second = run(corpus, store, embedder)

    assert counts(second) == (0, 0, 0, 4)
    assert (second.embedded, second.chunks) == (0, first.chunks)
    assert second.index_version == first.index_version
    assert (embedder.texts, embedder.loaded, store.operations) == ([], 0, [])


def test_only_the_changes_are_processed_in_a_safe_order(corpus: Path) -> None:
    store = MemoryStore()
    run(corpus, store)
    store.operations.clear()
    change_corpus(corpus)
    embedder = FakeEmbedder()

    report = run(corpus, store, embedder)

    assert counts(report) == (1, 1, 1, 2)
    # Removals come first, and an updated document is deleted before its new points arrive.
    assert store.operations == [
        ("delete", ("contracts/acme.md",)),
        ("add", ("company/new.md",)),
        ("delete", ("employees/ana.md",)),
        ("add", ("employees/ana.md",)),
        ("add", ("employees/ana.md",)),
    ]
    assert report.embedded == len(embedder.texts) == 3
    assert "100" not in "".join(chunk.text for chunk in store.points.values())
    assert set(store.point_ids()) == {
        "company/about.md",
        "company/new.md",
        "contracts/draft.md",
        "employees/ana.md",
    }


def test_vectors_are_calculated_before_the_old_points_are_deleted(corpus: Path) -> None:
    store = MemoryStore()
    run(corpus, store)
    before = dict(store.points)
    change_corpus(corpus)
    write(corpus, "contracts/acme.md", FILES["contracts/acme.md"])
    (corpus / "company/new.md").unlink()

    class FailingEmbedder(FakeEmbedder):
        def embed_passages(self, texts: object) -> list[tuple[float, ...]]:
            raise Interrupted

    with pytest.raises(Interrupted):
        run(corpus, store, FailingEmbedder())

    assert store.points == before


def publish_employees(monkeypatch: pytest.MonkeyPatch, store: MemoryStore) -> None:
    def extract(document: Document) -> DocumentMetadata:
        metadata = extract_metadata(document)
        if document.doc_id.startswith("employees/"):
            return replace(metadata, access_level=AccessLevel.PUBLIC)
        return metadata

    monkeypatch.setattr("rag_system.ingestion.pipeline.extract_metadata", extract)


def change_bm25(monkeypatch: pytest.MonkeyPatch, store: MemoryStore) -> None:
    monkeypatch.setattr(store, "sparse_model", "fake-bm25?k=2", raising=False)


@pytest.mark.parametrize(
    ("change", "model", "max_tokens", "updated"),
    [
        (publish_employees, "fake@1", 400, 1),
        (change_bm25, "fake@1", 400, 4),
        (None, "fake@2", 400, 4),
        # Only the section with the date needs more tokens than this.
        (None, "fake@1", 15, 1),
    ],
)
def test_change_of_one_input_updates_the_affected_documents(
    corpus: Path,
    monkeypatch: pytest.MonkeyPatch,
    change: Callable[[pytest.MonkeyPatch, MemoryStore], None] | None,
    model: str,
    max_tokens: int,
    updated: int,
) -> None:
    store = MemoryStore()
    first = run(corpus, store)
    if change is not None:
        change(monkeypatch, store)

    report = run(
        corpus,
        store,
        FakeEmbedder(model),
        ChunkingSettings(max_tokens=max_tokens, overlap_tokens=0),
    )

    assert counts(report) == (0, updated, 0, 4 - updated)
    assert report.index_version != first.index_version


def test_interruption_after_any_write_is_repaired(corpus: Path) -> None:
    def indexed() -> MemoryStore:
        store = MemoryStore()
        for name, text in FILES.items():
            write(corpus, name, text)
        (corpus / "company/new.md").unlink(missing_ok=True)
        run(corpus, store)
        store.operations.clear()
        change_corpus(corpus)
        return store

    for create in (MemoryStore, indexed):
        reference = create()
        expected = run(corpus, reference)
        assert len(reference.operations) >= 5

        for writes in range(1, len(reference.operations) + 1):
            store = create()
            store.writes_left = writes
            with pytest.raises(Interrupted):
                run(corpus, store)
            store.writes_left = None
            before, after = store.point_ids(), reference.point_ids()
            embedder = FakeEmbedder()

            report = run(corpus, store, embedder)

            assert store.points == reference.points, writes
            assert report.index_version == expected.index_version
            # The report describes only the work that the interrupted run left.
            finished = {doc_id for doc_id in after if before.get(doc_id) == after[doc_id]}
            assert counts(report) == (
                len(after.keys() - before.keys()),
                len((after.keys() & before.keys()) - finished),
                len(before.keys() - after.keys()),
                len(finished),
            ), writes
            pending = sum(len(after[doc_id]) for doc_id in after.keys() - finished)
            assert report.embedded == len(embedder.texts) == pending


def test_chunk_over_the_model_limit_stops_the_run_before_any_write(corpus: Path) -> None:
    # 509 tokens fit in the chunk, but not in the model with the context and the prefix.
    write(corpus, "products/z.md", f"# Z\n{SENTINEL} " + "word " * 507)
    store, embedder = MemoryStore(), FakeEmbedder()

    with pytest.raises(CorpusError) as caught:
        run(corpus, store, embedder, ChunkingSettings(max_tokens=512, overlap_tokens=0))

    assert "products/z.md" in str(caught.value)
    assert "512" in str(caught.value)
    assert SENTINEL not in str(caught.value)
    assert (store.operations, embedder.texts) == ([], [])


@pytest.mark.parametrize("name", ["z.md", "unknown/z.md"])
def test_document_without_an_access_level_stops_the_run_before_any_write(
    corpus: Path, name: str
) -> None:
    write(corpus, name, "# Title\nText\n")
    store = MemoryStore()

    with pytest.raises(CorpusError, match=name):
        run(corpus, store)

    assert store.operations == []


def test_model_that_cannot_be_loaded_stops_the_run_before_any_write(corpus: Path) -> None:
    class BrokenEmbedder(FakeEmbedder):
        def load(self) -> None:
            raise Interrupted

    store = MemoryStore()

    with pytest.raises(Interrupted):
        run(corpus, store, BrokenEmbedder())

    assert store.operations == []


def test_index_version_is_the_hash_of_the_sorted_fingerprints(corpus: Path) -> None:
    store = MemoryStore()

    report = run(corpus, store)

    pairs = sorted({(chunk.doc_id, chunk.fingerprint) for chunk in store.points.values()})
    content = json.dumps(pairs).encode("utf-8")
    assert report.index_version == hashlib.sha256(content).hexdigest()


def test_coverage_counts_only_the_contracts(corpus: Path) -> None:
    coverage = run(corpus, MemoryStore()).contracts

    assert (coverage.total, coverage.entity, coverage.product, coverage.contract_date) == (
        2,
        1,
        2,
        1,
    )


def test_recreate_on_unchanged_corpus_reembeds_everything(corpus: Path) -> None:
    chunking = ChunkingSettings(max_tokens=400, overlap_tokens=40)
    store = MemoryStore()
    first = ingest(
        corpus,
        chunking=chunking,
        tokenizer=FakeTokenizer(),
        embedder=FakeEmbedder(),
        store=store,
    )
    expected_ids = store.point_ids()
    store.operations.clear()

    embedder = FakeEmbedder()
    rebuilt = ingest(
        corpus,
        chunking=chunking,
        tokenizer=FakeTokenizer(),
        embedder=embedder,
        store=store,
        recreate=True,
    )

    assert embedder.loaded == 1
    assert store.operations[0] == ("recreate", ())
    assert store.point_ids() == expected_ids
    assert counts(rebuilt) == (4, 0, 0, 0)
    assert rebuilt.embedded == rebuilt.chunks == first.chunks
    assert rebuilt.index_version == first.index_version


def test_recreate_performs_zero_deletions_on_corpus_or_model_failure(corpus: Path) -> None:
    chunking = ChunkingSettings(max_tokens=400, overlap_tokens=40)
    store = MemoryStore()
    ingest(
        corpus,
        chunking=chunking,
        tokenizer=FakeTokenizer(),
        embedder=FakeEmbedder(),
        store=store,
    )
    original_points = dict(store.points)
    store.operations.clear()

    class BrokenEmbedder(FakeEmbedder):
        def load(self) -> None:
            raise Interrupted

    with pytest.raises(Interrupted):
        ingest(
            corpus,
            chunking=chunking,
            tokenizer=FakeTokenizer(),
            embedder=BrokenEmbedder(),
            store=store,
            recreate=True,
        )
    assert store.operations == []
    assert store.points == original_points

    write(corpus, "unknown/bad.md", "# Bad\nText\n")
    with pytest.raises(CorpusError):
        ingest(
            corpus,
            chunking=chunking,
            tokenizer=FakeTokenizer(),
            embedder=FakeEmbedder(),
            store=store,
            recreate=True,
        )
    assert store.operations == []
    assert store.points == original_points


def test_interrupted_recreate_is_repaired_by_incremental_ingest(corpus: Path) -> None:
    chunking = ChunkingSettings(max_tokens=400, overlap_tokens=40)
    store = MemoryStore()
    first = ingest(
        corpus,
        chunking=chunking,
        tokenizer=FakeTokenizer(),
        embedder=FakeEmbedder(),
        store=store,
    )
    expected_ids = store.point_ids()

    store.writes_left = 2  # recreate + 1 add, then interrupt
    with pytest.raises(Interrupted):
        ingest(
            corpus,
            chunking=chunking,
            tokenizer=FakeTokenizer(),
            embedder=FakeEmbedder(),
            store=store,
            recreate=True,
        )
    store.writes_left = None

    repaired = ingest(
        corpus,
        chunking=chunking,
        tokenizer=FakeTokenizer(),
        embedder=FakeEmbedder(),
        store=store,
        recreate=False,
    )
    assert store.point_ids() == expected_ids
    assert repaired.index_version == first.index_version
