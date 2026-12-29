"""`rag ingest` and a search on a real Qdrant, with a fake encoder (S6.2, S8.1, S8.4, S9.1)."""

import logging
import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from qdrant_client import QdrantClient, models
from typer.testing import CliRunner

from rag_system.cli import main
from rag_system.cli.main import app
from rag_system.config import QdrantSettings
from rag_system.domain.models import Role
from rag_system.retrieval.qdrant_store import QdrantStore, create_client
from tests.fakes import FakeEmbedder, FakeTokenizer

pytestmark = pytest.mark.e2e


@pytest.fixture(autouse=True)
def command_environment(
    qdrant_settings: QdrantSettings, client: QdrantClient, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    """Point the command to the collection of this test, and restore the logs at the end."""
    monkeypatch.setenv("RAG_QDRANT__COLLECTION_PREFIX", qdrant_settings.collection_prefix)
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    yield
    logging.captureWarnings(False)
    root.handlers[:] = handlers
    root.setLevel(level)


@pytest.fixture
def fake_encoder(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        main,
        "_create_encoder",
        lambda cache_dir, model_key="e5-small": (FakeTokenizer(), FakeEmbedder()),
    )


@pytest.fixture
def connections(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Record the address of every connection of the process."""
    addresses: list[Any] = []
    connect = socket.socket.connect

    def record(self: socket.socket, address: Any) -> None:
        addresses.append(address)
        connect(self, address)

    monkeypatch.setattr(socket.socket, "connect", record)
    return addresses


@pytest.mark.usefixtures("fake_encoder")
def test_ingestion_and_search_connect_only_to_qdrant(
    qdrant_settings: QdrantSettings, connections: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    with socket.create_server(("127.0.0.1", 0)) as proxy:
        proxy.settimeout(0.1)
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            for variable in (name, name.lower()):
                monkeypatch.setenv(variable, f"http://127.0.0.1:{proxy.getsockname()[1]}")
        for variable in ("NO_PROXY", "no_proxy"):
            monkeypatch.delenv(variable, raising=False)

        result = CliRunner().invoke(app, ["ingest"])
        store = QdrantStore(create_client(qdrant_settings), qdrant_settings)
        found = store.search("contract renewal", Role.SALES, limit=3)

        with pytest.raises(TimeoutError):
            proxy.accept()

    assert (result.exit_code, result.stderr) == (0, "")
    assert "added=76 updated=0 removed=0 unchanged=0" in result.stdout
    assert "entity=32/32 product=32/32 contract_date=29/32" in result.stdout
    assert f"collection={store.collection}\n" in result.stdout
    assert len(found) == 3
    assert connections
    assert set(connections) == {(qdrant_settings.url.host, qdrant_settings.url.port)}


@pytest.mark.usefixtures("fake_encoder")
def test_incompatible_collection_exits_with_1(
    client: QdrantClient, qdrant_settings: QdrantSettings
) -> None:
    name = QdrantStore(client, qdrant_settings).collection
    client.create_collection(
        name, vectors_config=models.VectorParams(size=3, distance=models.Distance.DOT)
    )

    result = CliRunner().invoke(app, ["ingest"])

    assert result.exit_code == 1
    assert name in result.stderr
    assert "dense" in result.stderr
    assert client.count(name).count == 0


def test_forgotten_fake_encoder_fails_even_if_the_model_is_installed(tmp_path: Path) -> None:
    result = CliRunner().invoke(app, ["ingest"])

    assert result.exit_code == 1
    assert "`rag download-models --model e5-small`" in result.stderr
