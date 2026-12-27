"""The Qdrant adapter against canned HTTP answers (S5.2, S6, S8.3, S8.4)."""

import json
from typing import Any

import httpx
import pytest
from pydantic import HttpUrl

from rag_system.config import QdrantSettings
from rag_system.domain.errors import VectorStoreError
from rag_system.retrieval.qdrant_store import QdrantStore, create_client

SENTINEL = "sentinel-3f9a1c"
COLLECTION = "test_multilingual_e5_small_384"
PATH = f"/collections/{COLLECTION}"
KEYWORD = {"data_type": "keyword", "points": 0}


def settings(url: str = "http://qdrant.test:6333", timeout: float = 5) -> QdrantSettings:
    return QdrantSettings(url=HttpUrl(url), timeout_seconds=timeout, collection_prefix="test")


class FakeQdrant:
    """Answers with the result set for each path, and records the requests."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str, Any]] = []
        self.exists = True
        self.vectors: Any = {"dense": {"size": 384, "distance": "Cosine"}}
        self.sparse: Any = {"sparse": {"modifier": "idf"}}
        self.indexes: dict[str, Any] = {"access_level": KEYWORD, "doc_id": KEYWORD}
        self.pages: list[Any] = []
        self.failure: httpx.Response | Exception | None = None

    def handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        self.requests.append((request.method, request.url.path, body))
        if isinstance(self.failure, Exception):
            raise self.failure
        if self.failure is not None:
            return self.failure
        return httpx.Response(200, json={"result": self._result(request), "status": "ok"})

    def _result(self, request: httpx.Request) -> Any:
        match request.method, request.url.path.removeprefix(PATH):
            case "GET", "/exists":
                return {"exists": self.exists}
            case "GET", "":
                return {
                    "status": "green",
                    "optimizer_status": "ok",
                    "segments_count": 1,
                    "config": {
                        "params": {"vectors": self.vectors, "sparse_vectors": self.sparse},
                        "hnsw_config": {"m": 16, "ef_construct": 100, "full_scan_threshold": 1},
                        "optimizer_config": {
                            "deleted_threshold": 0.2,
                            "vacuum_min_vector_number": 1000,
                            "default_segment_number": 0,
                            "flush_interval_sec": 5,
                        },
                    },
                    "payload_schema": self.indexes,
                }
            case "PUT", "":
                return True
            case "POST", "/points/scroll":
                return self.pages.pop(0)
            case _:
                return {"operation_id": 1, "status": "completed"}

    def writes(self) -> list[tuple[str, str]]:
        """Return the method and path of the requests that change something."""
        reads = ("/exists", "/points/scroll", "/points/query")
        return [
            (method, path.removeprefix(PATH))
            for method, path, _ in self.requests
            if method != "GET" and not path.endswith(reads)
        ]


@pytest.fixture
def server() -> FakeQdrant:
    return FakeQdrant()


@pytest.fixture
def store(server: FakeQdrant) -> QdrantStore:
    client = create_client(settings(), transport=httpx.MockTransport(server.handle))
    return QdrantStore(client, settings())


def test_prepare_creates_the_collection_and_its_indexes(
    server: FakeQdrant, store: QdrantStore
) -> None:
    server.exists = False
    server.indexes = {}

    store.prepare()

    assert server.writes() == [("PUT", ""), ("PUT", "/index"), ("PUT", "/index")]
    fields = [body["field_name"] for _, path, body in server.requests if path.endswith("/index")]
    assert fields == ["access_level", "doc_id"]


def test_prepare_writes_nothing_on_a_complete_collection(
    server: FakeQdrant, store: QdrantStore
) -> None:
    store.prepare()

    assert server.writes() == []


def test_prepare_repairs_only_the_missing_index(server: FakeQdrant, store: QdrantStore) -> None:
    del server.indexes["doc_id"]

    store.prepare()

    assert server.writes() == [("PUT", "/index")]


@pytest.mark.parametrize(
    ("attribute", "value"),
    [
        ("vectors", {"dense": {"size": 1024, "distance": "Cosine"}}),
        ("vectors", {"size": 384, "distance": "Cosine"}),
        (
            "vectors",
            {
                "dense": {
                    "size": 384,
                    "distance": "Cosine",
                    "multivector_config": {"comparator": "max_sim"},
                }
            },
        ),
        ("sparse", {"sparse": {}}),
        ("sparse", None),
    ],
)
def test_prepare_rejects_an_incompatible_collection_without_writing(
    server: FakeQdrant, store: QdrantStore, attribute: str, value: Any
) -> None:
    setattr(server, attribute, value)
    server.indexes = {}

    with pytest.raises(VectorStoreError, match=COLLECTION):
        store.prepare()

    assert server.writes() == []


def test_default_collection_name() -> None:
    default = settings().model_copy(update={"collection_prefix": "insurellm"})

    assert QdrantStore(create_client(default), default).collection == (
        "insurellm_multilingual_e5_small_384"
    )
