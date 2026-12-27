"""Idempotent ingestion of the corpus on a real Qdrant (S7.1, S7.2, S7.3)."""

import shutil
from pathlib import Path

import httpx
import pytest
from qdrant_client import QdrantClient

from rag_system.config import QdrantSettings, load_settings
from rag_system.ingestion.pipeline import IngestionReport, ingest
from rag_system.retrieval.qdrant_store import QdrantStore, create_client
from tests.fakes import FakeEmbedder, FakeTokenizer

pytestmark = pytest.mark.e2e

ROOT = Path(__file__).resolve().parents[2]


class RecordingTransport(httpx.HTTPTransport):
    """Sends the requests to the real server, and records those that write."""

    def __init__(self) -> None:
        super().__init__()
        self.writes: list[str] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if request.method != "GET" and not request.url.path.endswith("/scroll"):
            self.writes.append(f"{request.method} {request.url.path}")
        return super().handle_request(request)


def counts(report: IngestionReport) -> tuple[int, int, int, int]:
    return report.added, report.updated, report.removed, report.unchanged


def test_corpus_is_indexed_once_and_then_only_its_changes(
    tmp_path: Path, client: QdrantClient, qdrant_settings: QdrantSettings
) -> None:
    corpus = tmp_path / "corpus"
    shutil.copytree(ROOT / "knowledge-base", corpus)
    transport = RecordingTransport()
    store = QdrantStore(create_client(qdrant_settings, transport=transport), qdrant_settings)

    def run(embedder: FakeEmbedder) -> IngestionReport:
        return ingest(
            corpus,
            chunking=load_settings().chunking,
            tokenizer=FakeTokenizer(),
            embedder=embedder,
            store=store,
        )

    first = run(FakeEmbedder())
    assert counts(first) == (76, 0, 0, 0)
    assert client.count(store.collection).count == first.chunks == first.embedded

    transport.writes.clear()
    embedder = FakeEmbedder()
    second = run(embedder)
    assert counts(second) == (0, 0, 0, 76)
    assert second.index_version == first.index_version
    assert (second.embedded, embedder.texts, embedder.loaded, transport.writes) == (0, [], 0, [])

    changed = corpus / "employees/Alex Chen.md"
    changed.write_text(changed.read_text(encoding="utf-8").replace("$115,000", "$1"), "utf-8")
    (corpus / "company/new.md").write_text("# New\nText\n", encoding="utf-8")
    (corpus / "products/Rellm.md").unlink()
    embedder = FakeEmbedder()
    third = run(embedder)
    assert counts(third) == (1, 1, 1, 74)
    assert third.embedded == len(embedder.texts) < 20
    assert client.count(store.collection).count == third.chunks

    stored = store.point_ids()
    assert "products/Rellm.md" not in stored
    records, _ = client.scroll(store.collection, limit=1000)
    texts = [
        record.payload["text"]
        for record in records
        if record.payload and record.payload["doc_id"] == "employees/Alex Chen.md"
    ]
    assert not any("$115,000" in text for text in texts)
    assert any("**Current Salary:** $1" in text for text in texts)
