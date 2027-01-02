"""`/v1/ingest`: one run at a time, its status, overlapping queries, and shutdown (S6)."""

import asyncio
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from rag_system.api.app import create_app
from rag_system.application.ingestion import IndexActivity
from rag_system.config import load_settings
from rag_system.domain.errors import VectorStoreError
from rag_system.domain.models import Role
from rag_system.domain.ports import Vector
from rag_system.resilience.cache import SqliteResponseCache
from rag_system.retrieval.model_files import ModelFilesError
from tests.fakes import FakeEmbedder
from tests.unit.api import JSON, call, captured_logs, events
from tests.unit.api.test_query import (
    BlockedLLM,
    authorization,
    blocked,
    connect,
    post,
    system,
    traces,
    wait_until,
)
from tests.unit.test_query_pipeline import System

__all__ = ["blocked", "system"]  # Fixtures of the query tests.

MARKER = "sentinel3f9a1c"
IDLE = {"state": "idle", "started_at": None, "finished_at": None, "report": None, "error": None}


class BlockedEmbedder(FakeEmbedder):
    """Blocks the ingestion until the test releases it, and can make it fail."""

    def __init__(self) -> None:
        super().__init__()
        self.started = threading.Semaphore(0)
        self.release = threading.Event()
        self.error: BaseException | None = None

    def embed_passages(self, texts: Sequence[str]) -> list[Vector]:
        self.started.release()
        assert self.release.wait(timeout=20)
        if self.error is not None:
            raise self.error
        return super().embed_passages(texts)


@pytest.fixture(autouse=True)
def document(workdir: Path) -> Path:
    """A new version of the indexed document, which stays readable until it is replaced."""
    path = workdir / "knowledge-base/products/Carllm.md"
    path.parent.mkdir(parents=True)
    path.write_text("# Carllm\nBasic Tier: $2,000/month\n", encoding="utf-8")
    return path


@pytest.fixture
def embedder(system: System) -> Iterator[BlockedEmbedder]:
    system.embedder = embedder = BlockedEmbedder()
    yield embedder
    embedder.release.set()


@pytest.fixture
def app(system: System, embedder: BlockedEmbedder) -> FastAPI:
    return create_app(load_settings(), system.pipeline())


@pytest.fixture
def admin(app: FastAPI) -> TestClient:
    return connect(app, Role.ADMIN)


def status(client: TestClient) -> dict[str, Any]:
    response = client.get("/v1/ingest")
    assert response.status_code == 200
    answer: dict[str, Any] = response.json()
    return answer


def finish(client: TestClient) -> dict[str, Any]:
    wait_until(lambda: status(client)["state"] != "running")
    return status(client)


def start(client: TestClient, embedder: BlockedEmbedder) -> None:
    """Start an ingestion and wait until it is in the middle of its work."""
    assert client.post("/v1/ingest").status_code == 202
    assert embedder.started.acquire(timeout=10)


# One at a time, and its status


def test_a_second_ingestion_is_rejected_while_one_runs(
    admin: TestClient, embedder: BlockedEmbedder, system: System
) -> None:
    assert status(admin) == IDLE

    accepted = admin.post("/v1/ingest")
    second = admin.post("/v1/ingest")

    assert accepted.status_code == 202
    running = accepted.json()
    assert running == {**IDLE, "state": "running", "started_at": running["started_at"]}
    assert status(admin) == running
    assert (second.status_code, second.json()["code"]) == (409, "ingestion_running")

    embedder.release.set()
    done = finish(admin)
    version = done["report"].pop("index_version")
    assert len(version) == 64
    assert done == {
        "state": "succeeded",
        "started_at": running["started_at"],
        "finished_at": done["finished_at"],
        "report": {
            "added": 0,
            "updated": 1,
            "removed": 0,
            "unchanged": 0,
            "chunks": 1,
            "embedded": 1,
            "contracts": {"total": 0, "entity": 0, "product": 0, "contract_date": 0},
        },
        "error": None,
    }
    assert done["started_at"] <= done["finished_at"]
    assert "recreate" not in [name for name, _ in system.index.operations]


def test_the_next_ingestion_is_incremental_and_shares_the_resources(
    admin: TestClient, embedder: BlockedEmbedder, system: System
) -> None:
    embedder.release.set()
    assert post(admin).status_code == 200

    reports = []
    for _ in range(2):
        assert admin.post("/v1/ingest").status_code == 202
        reports.append(finish(admin)["report"])

    assert [(item["updated"], item["unchanged"]) for item in reports] == [(1, 0), (0, 1)]
    assert sorted(system.steps) == ["encoder", "llm", "store"]


@pytest.mark.parametrize(
    "options",
    [
        {"json": {"recreate": True}},
        {"json": {}},
        {"content": b" "},
        {"content": iter([b"", b"x"])},
        {"params": {"recreate": "true"}},
        {"params": {"path": ""}},
    ],
    ids=["field", "empty-object", "space", "chunked", "recreate", "path"],
)
def test_an_ingestion_has_no_options(admin: TestClient, options: dict[str, Any]) -> None:
    response = admin.post("/v1/ingest", **options)

    assert (response.status_code, response.json()["code"]) == (422, "invalid_request")
    assert status(admin) == IDLE


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (VectorStoreError(MARKER), "index_unavailable"),
        (ModelFilesError(MARKER), "model_unavailable"),
        (RuntimeError(MARKER), "internal_error"),
        (SystemExit(MARKER), "internal_error"),
    ],
)
def test_a_failure_has_a_code_without_its_message(
    admin: TestClient, embedder: BlockedEmbedder, error: BaseException, code: str
) -> None:
    embedder.error = error
    embedder.release.set()

    with captured_logs() as stream:
        response = admin.post("/v1/ingest")
        failed = finish(admin)

    assert (failed["state"], failed["error"], failed["report"]) == ("failed", code, None)
    assert failed["finished_at"] is not None
    [event] = events(stream, "ingest.failed")
    assert event["correlation_id"] == response.headers["x-request-id"]
    assert event["fields"] == {"error_type": type(error).__name__}
    assert MARKER not in stream.getvalue()

    embedder.error = None
    assert admin.post("/v1/ingest").json()["error"] is None
    assert finish(admin)["state"] == "succeeded"


def test_an_invalid_corpus_does_not_quote_the_document(admin: TestClient, document: Path) -> None:
    document.write_text(MARKER, encoding="utf-8")

    with captured_logs() as stream:
        admin.post("/v1/ingest")
        failed = finish(admin)

    assert failed["error"] == "corpus_invalid"
    assert MARKER not in stream.getvalue()


def test_a_missing_model_is_reported(admin: TestClient, system: System) -> None:
    system.encoder_error = ModelFilesError(MARKER)

    admin.post("/v1/ingest")

    assert finish(admin)["error"] == "model_unavailable"


def test_a_thread_that_cannot_start_leaves_the_service_ready(
    app: FastAPI, admin: TestClient, embedder: BlockedEmbedder, monkeypatch: pytest.MonkeyPatch
) -> None:
    create = threading.Thread.start

    def fail(thread: threading.Thread) -> None:
        if thread.name == "rag-ingest":
            raise RuntimeError("x")
        create(thread)

    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", fail)
        assert admin.post("/v1/ingest").status_code == 500

    assert status(admin) == IDLE
    embedder.release.set()
    assert admin.post("/v1/ingest").status_code == 202
    assert finish(admin)["state"] == "succeeded"


# Overlapping queries (S6.3)


def ask_blocked(client: TestClient, llm: BlockedLLM, steps: Sequence[Callable[[], None]]) -> Any:
    """Return the answer to a query during which `steps` run."""
    answers: list[Any] = []
    thread = threading.Thread(target=lambda: answers.append(post(client)))
    thread.start()
    assert llm.started.acquire(timeout=10)
    for step in steps:
        step()
    llm.release.set()
    thread.join(timeout=10)
    return answers[0].json()


@pytest.mark.parametrize("failure", [None, RuntimeError("x")])
@pytest.mark.parametrize("phase", ["starts", "ends", "starts-and-ends", "surrounds"])
def test_an_answer_that_overlaps_an_ingestion_is_degraded_and_not_cached(
    admin: TestClient,
    embedder: BlockedEmbedder,
    blocked: BlockedLLM,
    phase: str,
    failure: Exception | None,
) -> None:
    embedder.error = failure

    def begin() -> None:
        start(admin, embedder)

    def end() -> None:
        embedder.release.set()
        finish(admin)

    if phase in {"ends", "surrounds"}:
        begin()
    steps = {"starts": [begin], "ends": [end], "starts-and-ends": [begin, end], "surrounds": []}
    answer = ask_blocked(admin, blocked, steps[phase])

    assert (answer["abstained"], answer["cached"], answer["degraded"]) == (False, False, True)
    assert [trace.degraded for trace in traces()] == [True]
    assert stored_answers() == 0
    end()


def stored_answers() -> int:
    """Count the cached answers. It empties the cache."""
    return SqliteResponseCache(load_settings().resilience.cache.path).clear()


def test_a_cached_answer_is_degraded_only_during_the_ingestion(
    admin: TestClient, embedder: BlockedEmbedder, system: System
) -> None:
    assert post(admin).json()["degraded"] is False
    before = dict(system.index.points)
    start(admin, embedder)
    during = post(admin).json()
    embedder.release.set()
    finish(admin)
    # The same index state gives the same cache key.
    system.index.points = before
    after = post(admin).json()

    assert [(item["cached"], item["degraded"]) for item in (during, after)] == [
        (True, True),
        (True, False),
    ]


def test_an_ingestion_cannot_start_while_an_answer_is_stored() -> None:
    activity = IndexActivity()
    window = activity.watch()
    writing, release = threading.Event(), threading.Event()

    def write() -> None:
        writing.set()
        assert release.wait(timeout=10)

    writer = threading.Thread(target=lambda: window.store(write))
    writer.start()
    assert writing.wait(timeout=10)
    beginner = threading.Thread(target=activity.begin)
    beginner.start()
    beginner.join(timeout=0.05)
    assert beginner.is_alive()
    release.set()
    writer.join(timeout=10)
    beginner.join(timeout=10)

    # The answer was complete before the ingestion began.
    assert not window.overlapped()
    late = activity.watch()
    late.store(lambda: pytest.fail("stored during an ingestion"))
    assert late.overlapped()
    activity.end()
    assert late.overlapped()
    assert not activity.watch().overlapped()


# Shutdown (S6.3)


def test_the_shutdown_waits_for_the_ingestion(
    app: FastAPI, admin: TestClient, embedder: BlockedEmbedder
) -> None:
    with TestClient(app):
        start(admin, embedder)
        threading.Timer(0.1, embedder.release.set).start()

    assert status(admin)["state"] == "succeeded"


def test_the_shutdown_waits_for_the_query_of_a_lost_client(
    app: FastAPI, admin: TestClient, blocked: BlockedLLM
) -> None:
    with TestClient(app):
        lose_client(app, blocked)
        threading.Timer(0.1, blocked.release.set).start()

    assert len(traces()) == 1


def test_the_shutdown_does_not_wait_longer_than_its_limit(
    system: System, embedder: BlockedEmbedder, blocked: BlockedLLM
) -> None:
    app = create_app(load_settings(), system.pipeline(), shutdown_grace_seconds=0.2)
    admin = connect(app, Role.ADMIN)

    with TestClient(app):
        start(admin, embedder)
        lose_client(app, blocked)
        started = time.monotonic()

    # One limit for both, and not one for each.
    assert 0.2 <= time.monotonic() - started < 2
    assert status(admin)["state"] == "running"

    # The threads must end here: later, their relative paths are the ones of the repository.
    blocked.release.set()
    embedder.release.set()
    app.state.queries.wait(10)
    app.state.ingestion.wait(10)
    assert len(traces()) == 1
    assert status(admin)["state"] == "succeeded"


def lose_client(app: FastAPI, llm: BlockedLLM) -> None:
    """Leave a query running whose client is gone."""
    headers = [*JSON, (b"authorization", authorization()["Authorization"].encode())]

    async def main() -> None:
        request = asyncio.create_task(
            call(app, "/v1/query", headers=headers, chunks=[b'{"question": "a"}'])
        )
        assert await asyncio.to_thread(llm.started.acquire, timeout=10)
        request.cancel()
        with suppress(asyncio.CancelledError):
            await request

    asyncio.run(main())
