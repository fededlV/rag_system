"""The Qdrant adapter against canned HTTP answers (S5.2, S6, S8.3, S8.4)."""

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import httpx
import pytest
from pydantic import HttpUrl

from rag_system.config import QdrantSettings
from rag_system.domain.errors import VectorStoreError
from rag_system.domain.models import Role, ScoredChunk
from rag_system.domain.ports import Vector, VectorStore
from rag_system.retrieval.qdrant_store import QdrantStore, create_client
from tests.fakes import make_chunk, unit_vector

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
        self.found: list[Any] = []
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
                self.exists = True
                return True
            case "DELETE", "":
                self.exists = False
                return True
            case "POST", "/points/scroll":
                return self.pages.pop(0)
            case "POST", "/points/query":
                return {"points": self.found}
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


def test_state_reads_every_page_and_requests_no_content(
    server: FakeQdrant, store: QdrantStore
) -> None:
    chunks = [make_chunk("a.md", 0), make_chunk("a.md", 1), make_chunk("b.md")]
    points = [{"id": str(chunk.chunk_id), "payload": {"doc_id": chunk.doc_id}} for chunk in chunks]
    server.pages = [
        {"points": points[:2], "next_page_offset": points[2]["id"]},
        {"points": points[2:], "next_page_offset": None},
    ]

    assert store.point_ids() == {
        "a.md": frozenset({chunks[0].chunk_id, chunks[1].chunk_id}),
        "b.md": frozenset({chunks[2].chunk_id}),
    }
    bodies = [body for _, path, body in server.requests if path.endswith("/scroll")]
    assert [body["with_payload"] for body in bodies] == [["doc_id"], ["doc_id"]]


def test_state_without_a_collection_is_empty(server: FakeQdrant, store: QdrantStore) -> None:
    server.exists = False

    assert store.point_ids() == {}


@pytest.mark.parametrize("point", [{"id": 1, "payload": {"doc_id": "a"}}, {"id": 1, "payload": {}}])
def test_state_rejects_points_of_another_program(
    server: FakeQdrant, store: QdrantStore, point: dict[str, Any]
) -> None:
    server.pages = [{"points": [point], "next_page_offset": None}]

    with pytest.raises(VectorStoreError, match="not written by"):
        store.point_ids()


def test_add_sends_the_indexed_text_and_the_explicit_bm25_options(
    server: FakeQdrant, store: QdrantStore
) -> None:
    chunk = make_chunk("a.md", text="Renewal")

    store.add([chunk], [unit_vector(1)])

    [(_, _, body)] = server.requests
    [point] = body["points"]
    assert point["id"] == str(chunk.chunk_id)
    assert point["payload"] == chunk.to_payload()
    assert point["vector"] == {
        "dense": list(unit_vector(1)),
        "sparse": {
            "text": chunk.indexed_text,
            "model": "qdrant/bm25",
            "options": {"language": "english", "k": 1.2, "b": 0.75, "avg_len": 256},
        },
    }
    assert store.sparse_model == "qdrant/bm25?avg_len=256.0&b=0.75&k=1.2&language=english"


def test_add_needs_one_vector_for_each_chunk(server: FakeQdrant, store: QdrantStore) -> None:
    with pytest.raises(ValueError, match="zip"):
        store.add([make_chunk("a.md")], [])

    assert server.requests == []


def test_delete_filters_by_document(server: FakeQdrant, store: QdrantStore) -> None:
    store.delete([])
    assert server.requests == []

    store.delete(["b.md", "a.md"])

    [(_, path, body)] = server.requests
    assert path == f"{PATH}/points/delete"
    assert body == {"filter": {"must": [{"key": "doc_id", "match": {"any": ["a.md", "b.md"]}}]}}


@pytest.mark.parametrize(
    ("failure", "cause"),
    [
        (
            httpx.ConnectError(SENTINEL),
            "cannot connect to qdrant.test:6333; run `docker compose up",
        ),
        (httpx.ReadTimeout(SENTINEL), "no answer in 5 s; run `docker compose logs"),
        (httpx.ReadError(SENTINEL), "ReadError"),
        (httpx.Response(500, text=SENTINEL), "HTTP 500"),
        (httpx.Response(400, json={"status": {"error": SENTINEL}}), "HTTP 400"),
        (httpx.Response(200, text=SENTINEL), "unexpected answer"),
        (httpx.Response(200, json={"result": SENTINEL}), "unexpected answer"),
    ],
)
def test_failure_names_the_cause_without_the_content(
    server: FakeQdrant, store: QdrantStore, failure: httpx.Response | Exception, cause: str
) -> None:
    server.failure = failure

    for operation in (
        store.prepare,
        store.point_ids,
        lambda: store.delete(["a.md"]),
        lambda: store.add([make_chunk("a.md", text=SENTINEL)], [unit_vector(0)]),
        lambda: store.search(SENTINEL, Role.ADMIN, 1),
    ):
        with pytest.raises(VectorStoreError) as caught:
            operation()
        assert cause in str(caught.value)
        assert SENTINEL not in str(caught.value)
        assert caught.value.__cause__ is None
        assert caught.value.__suppress_context__


@pytest.fixture
def listeners() -> Iterator[tuple[int, int, list[str]]]:
    """Two local servers, the target and a proxy, and the names of those that got a request."""
    hits: list[str] = []

    def serve(name: str) -> HTTPServer:
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                hits.append(name)
                body = b'{"result": {"exists": false}, "status": "ok", "time": 0}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: Any) -> None:
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server

    servers = [serve("target"), serve("proxy")]
    yield servers[0].server_port, servers[1].server_port, hits
    for server in servers:
        server.shutdown()
        server.server_close()


def test_proxy_variables_are_ignored_and_construction_sends_nothing(
    listeners: tuple[int, int, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    target, proxy, hits = listeners
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, f"http://127.0.0.1:{proxy}")
        monkeypatch.setenv(name.lower(), f"http://127.0.0.1:{proxy}")
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    local = settings(f"http://127.0.0.1:{target}")

    # The client checks the version in a thread. Here it ends before the constructor returns.
    class ImmediateThread(threading.Thread):
        def start(self) -> None:
            super().start()
            self.join()

    monkeypatch.setattr("qdrant_client.qdrant_remote.Thread", ImmediateThread)

    store = QdrantStore(create_client(local), local)
    assert hits == []

    store.point_ids()
    assert hits == ["target"]


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("http://qdrant.test", "http://qdrant.test/"),
        ("https://qdrant.test/base", "https://qdrant.test/base/"),
        ("http://qdrant.test:7000/", "http://qdrant.test:7000/"),
    ],
)
def test_client_uses_the_configured_address(url: str, expected: str) -> None:
    urls: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        urls.append(str(request.url))
        return httpx.Response(200, json={"result": {"exists": False}, "status": "ok"})

    client = create_client(settings(url), transport=httpx.MockTransport(handle))
    QdrantStore(client, settings(url)).point_ids()

    assert urls == [f"{expected}{PATH.removeprefix('/')}/exists"]


@pytest.mark.parametrize(("configured", "expected"), [(5, 5), (0.2, 1), (2.5, 3)])
def test_every_request_has_the_configured_timeout(configured: float, expected: int) -> None:
    timeouts: list[Any] = []

    def handle(request: httpx.Request) -> httpx.Response:
        timeouts.append(request.extensions["timeout"])
        return httpx.Response(200, json={"result": {"exists": False}, "status": "ok"})

    client = create_client(settings(timeout=configured), transport=httpx.MockTransport(handle))
    QdrantStore(client, settings(timeout=configured)).point_ids()

    assert timeouts == [dict.fromkeys(("connect", "read", "write", "pool"), expected)]


def test_default_collection_name() -> None:
    default = settings().model_copy(update={"collection_prefix": "insurellm"})

    assert QdrantStore(create_client(default), default).collection == (
        "insurellm_multilingual_e5_small_384"
    )


@pytest.mark.parametrize("query", [unit_vector(2), "renewal"])
def test_search_applies_the_role_filter_and_the_options_of_the_points(
    server: FakeQdrant, store: QdrantStore, query: Vector | str
) -> None:
    chunk = make_chunk("a.md", text="Renewal")
    server.found = [
        {"id": str(chunk.chunk_id), "version": 1, "score": 0.5, "payload": chunk.to_payload()}
    ]

    assert store.search(query, Role.SALES, 7) == [ScoredChunk(chunk=chunk, score=0.5)]

    [(_, path, body)] = server.requests
    assert path == f"{PATH}/points/query"
    assert body["limit"] == 7
    assert body["filter"] == {
        "must": [{"key": "access_level", "match": {"any": ["public", "sales"]}}]
    }
    if isinstance(query, str):
        store.add([chunk], [unit_vector(0)])
        stored = server.requests[1][2]["points"][0]["vector"]["sparse"]
        assert body["using"] == "sparse"
        assert body["query"]["nearest"] == stored | {"text": "renewal"}
    else:
        assert body["using"] == "dense"
        assert body["query"]["nearest"] == list(query)


@pytest.mark.parametrize(
    ("role", "limit", "error"),
    [(Role.ADMIN, 0, ValueError), (Role.ADMIN, -1, ValueError), ("admin", 1, TypeError)],
)
def test_invalid_search_sends_no_request(
    server: FakeQdrant, store: QdrantStore, role: Any, limit: int, error: type[Exception]
) -> None:
    with pytest.raises(error):
        store.search("text", role, limit)

    assert server.requests == []


def test_search_in_a_missing_collection_names_the_command(
    server: FakeQdrant, store: QdrantStore
) -> None:
    server.failure = httpx.Response(404, text=SENTINEL)

    with pytest.raises(VectorStoreError, match="does not exist; run `rag ingest`"):
        store.search("text", Role.ADMIN, 1)


@pytest.mark.parametrize(
    "change",
    [
        {"access_level": None},
        {"access_level": SENTINEL},
        {"text": None},
        {"contract_date": "x"},
        {"chunk_id": 1},
        {"contract_date": 1},
    ],
)
def test_result_with_an_invalid_payload_is_an_error(
    server: FakeQdrant, store: QdrantStore, change: dict[str, Any]
) -> None:
    payload = make_chunk("a.md").to_payload() | change
    server.found = [{"id": 1, "version": 1, "score": 0.5, "payload": payload}]

    with pytest.raises(VectorStoreError) as caught:
        store.search("text", Role.ADMIN, 1)

    assert SENTINEL not in str(caught.value)


def test_adapter_implements_the_port(store: QdrantStore) -> None:
    port: VectorStore = store

    public = {name for name in dir(port) if not name.startswith("_")}
    assert public == {
        "collection",
        "sparse_model",
        "point_ids",
        "prepare",
        "recreate",
        "delete",
        "add",
        "search",
        "search_hybrid",
    }


def test_model_specific_collection_name_and_recreate(server: FakeQdrant) -> None:
    cfg = settings().model_copy(update={"collection_prefix": "insurellm"})
    bge_store = QdrantStore(
        create_client(cfg, transport=httpx.MockTransport(server.handle)),
        cfg,
        dimension=1024,
        collection_slug="bge_m3_1024",
    )
    assert bge_store.collection == "insurellm_bge_m3_1024"


def test_recreate_deletes_existing_collection_and_prepares(
    server: FakeQdrant, store: QdrantStore
) -> None:
    server.exists = True
    store.recreate()
    methods = [(method, path) for method, path, _ in server.requests]
    assert ("DELETE", PATH) in methods
    assert ("PUT", PATH) in methods


def test_search_hybrid_applies_single_rbac_filter_rrf_k_and_true_cosine(
    server: FakeQdrant, store: QdrantStore
) -> None:
    chunk = make_chunk("contracts/a.md", text="Renewal", access_level="sales")
    stored_vec = list(unit_vector(0))
    server.found = [
        {
            "id": str(chunk.chunk_id),
            "version": 1,
            "score": 0.03278,
            "payload": chunk.to_payload(),
            "vector": {"dense": stored_vec},
        }
    ]
    # Non-unit query vector at 45 degrees from unit_vector(0): cos(45) = 1/sqrt(2) ≈ 0.707107.
    non_unit_query = tuple(3.0 if i in (0, 1) else 0.0 for i in range(384))
    results = store.search_hybrid(
        non_unit_query, "renewal terms", Role.SALES, limit=5, rrf_k=60, prefetch_limit=20
    )

    assert len(results) == 1
    assert results[0].chunk == chunk
    assert results[0].score == pytest.approx(0.03278)
    assert results[0].dense_score == pytest.approx(1.0 / (2.0**0.5), abs=1e-5)

    [(_, path, body)] = server.requests
    assert path == f"{PATH}/points/query"
    expected_filter = {"must": [{"key": "access_level", "match": {"any": ["public", "sales"]}}]}
    assert body["filter"] == expected_filter
    assert body["query"] == {"rrf": {"k": 60}}
    assert body["limit"] == 5
    assert body["with_vector"] == ["dense"]
    assert len(body["prefetch"]) == 2
    assert body["prefetch"][0]["using"] == "dense"
    assert body["prefetch"][0]["filter"] == expected_filter
    assert body["prefetch"][0]["limit"] == 20
    assert body["prefetch"][1]["using"] == "sparse"
    assert body["prefetch"][1]["filter"] == expected_filter
    assert body["prefetch"][1]["limit"] == 20


@pytest.mark.parametrize(
    ("query", "role", "limit", "rrf_k", "prefetch", "error"),
    [
        (unit_vector(0), "admin", 5, 60, 20, TypeError),
        (unit_vector(0), Role.ADMIN, 0, 60, 20, ValueError),
        (unit_vector(0), Role.ADMIN, 5, 0, 20, ValueError),
        (unit_vector(0), Role.ADMIN, 10, 60, 5, ValueError),
        (tuple(0.0 for _ in range(384)), Role.ADMIN, 5, 60, 20, ValueError),
        ((1.0, 0.0), Role.ADMIN, 5, 60, 20, ValueError),
    ],
)
def test_search_hybrid_rejects_invalid_arguments_without_requests(
    server: FakeQdrant,
    store: QdrantStore,
    query: Vector,
    role: Any,
    limit: int,
    rrf_k: int,
    prefetch: int,
    error: type[Exception],
) -> None:
    with pytest.raises(error):
        store.search_hybrid(query, "text", role, limit, rrf_k=rrf_k, prefetch_limit=prefetch)
    assert server.requests == []


@pytest.mark.parametrize("bad_vector", [None, {}, {"dense": [1.0, 2.0]}, {"dense": [0.0] * 384}])
def test_search_hybrid_rejects_missing_or_invalid_dense_vector(
    server: FakeQdrant, store: QdrantStore, bad_vector: Any
) -> None:
    chunk = make_chunk("a.md")
    server.found = [
        {
            "id": str(chunk.chunk_id),
            "version": 1,
            "score": 0.03,
            "payload": chunk.to_payload(),
            "vector": bad_vector,
        }
    ]
    with pytest.raises(VectorStoreError):
        store.search_hybrid(unit_vector(0), "text", Role.ADMIN, 5, rrf_k=60, prefetch_limit=20)


@pytest.mark.parametrize(("status", "expected"), [(404, "rag reindex"), (422, "HTTP 422")])
def test_search_hybrid_translates_server_errors(
    server: FakeQdrant, store: QdrantStore, status: int, expected: str
) -> None:
    server.failure = httpx.Response(status, text=SENTINEL)
    with pytest.raises(VectorStoreError, match=expected) as caught:
        store.search_hybrid(unit_vector(0), "text", Role.ADMIN, 5, rrf_k=60, prefetch_limit=20)
    assert SENTINEL not in str(caught.value)
