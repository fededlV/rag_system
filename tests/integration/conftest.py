"""Shared fixtures. Every test works on its own collection, never on the development one."""

import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from qdrant_client import QdrantClient

from rag_system.config import QdrantSettings, load_settings
from rag_system.retrieval.qdrant_store import QdrantStore, create_client


@pytest.fixture(autouse=True)
def hide_the_model_files(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Make a test that forgets its fake encoder fail here too, and not only in CI (S9.1)."""
    if request.node.get_closest_marker("model") is None:
        monkeypatch.setenv("RAG_EMBEDDING__CACHE_DIR", str(tmp_path / "no-model-files"))


@pytest.fixture(autouse=True)
def isolate_anthropic_and_ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Block accidental live Anthropic calls and isolate the ledger in all integration tests."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-integration-dummy")
    monkeypatch.setenv("RAG_GENERATION__API_BASE_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("RAG_BUDGET__LEDGER_PATH", str(tmp_path / "cost_ledger.jsonl"))
    monkeypatch.setenv("RAG_RESILIENCE__CACHE__PATH", str(tmp_path / "response_cache.sqlite3"))
    monkeypatch.setenv("RAG_EVALUATION__STORE_PATH", str(tmp_path / "eval.sqlite3"))


@pytest.fixture
def qdrant_settings() -> QdrantSettings:
    """The local Qdrant with a unique prefix for the name of the collection."""
    settings = load_settings().qdrant
    return settings.model_copy(update={"collection_prefix": f"test_{uuid.uuid4().hex}"})


@pytest.fixture
def client(qdrant_settings: QdrantSettings) -> Iterator[QdrantClient]:
    """A direct client, which deletes only the collections of this test at the end."""
    client = create_client(qdrant_settings)
    yield client
    for collection in client.get_collections().collections:
        if collection.name.startswith(qdrant_settings.collection_prefix):
            client.delete_collection(collection.name)
    client.close()


@pytest.fixture
def store(client: QdrantClient, qdrant_settings: QdrantSettings) -> QdrantStore:
    return QdrantStore(client, qdrant_settings)
