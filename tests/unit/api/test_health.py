"""`GET /health` and `GET /ready`: each check, without files, details, or repeated work (S9.1)."""

import os
import sqlite3
import stat
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from rag_system.api.app import create_app
from rag_system.api.routes import health
from rag_system.config import load_settings
from rag_system.domain.errors import VectorStoreError
from rag_system.domain.models import Role
from rag_system.resilience.reservations import ReservationStore
from rag_system.security.api_keys import ApiKeyStore
from tests.unit.api import captured_logs
from tests.unit.api.test_query import BlockedLLM, blocked, connect, post, system, wait_until
from tests.unit.test_query_pipeline import System

__all__ = ["blocked", "system"]  # Fixtures of the query tests.

MARKER = "sentinel3f9a1c"
NAMES = ("qdrant", "index", "model", "ledger", "keys")
LEDGER = Path(".rag/cost_ledger.jsonl")
STORE = Path(".rag/cost_ledger.jsonl.reservations.sqlite3")
KEYS = Path(".rag/api_keys.json")


class Clock:
    now = 100.0

    def monotonic(self) -> float:
        return self.now


@pytest.fixture
def app(system: System) -> FastAPI:
    pipeline = system.pipeline()
    pipeline.load()
    return create_app(load_settings(), pipeline)


def ready(app: FastAPI) -> tuple[int, dict[str, Any]]:
    response = TestClient(app).get("/ready")
    assert response.headers["content-type"] == "application/json"
    return response.status_code, response.json()


def failing(*names: str) -> tuple[int, dict[str, Any]]:
    checks = {name: name not in names for name in NAMES}
    return (503 if names else 200), {"ready": not names, "checks": checks}


def count_reads(system: System, monkeypatch: pytest.MonkeyPatch) -> list[None]:
    reads: list[None] = []
    read = system.index.point_ids

    def point_ids() -> Any:
        reads.append(None)
        return read()

    monkeypatch.setattr(system.index, "point_ids", point_ids)
    return reads


def files() -> list[Path]:
    return sorted(Path().rglob("*"))


def test_health_touches_no_dependency(system: System, blocked: BlockedLLM) -> None:
    app = create_app(load_settings(), system.pipeline())
    client = connect(app)
    with ThreadPoolExecutor(4) as pool:
        for number in range(4):
            pool.submit(post, client, f"Question {number}?")
            assert blocked.started.acquire(timeout=10)
        system.steps.clear()
        KEYS.write_text("{")

        response = TestClient(app).get("/health")

        assert (response.status_code, response.json()) == (200, {"status": "ok"})
        assert response.elapsed.total_seconds() < 1
        assert system.steps == []
        blocked.release.set()


def test_a_service_with_every_dependency_is_ready_and_creates_no_file(app: FastAPI) -> None:
    before = files()

    assert ready(app) == failing()
    assert files() == before


def test_a_used_service_is_ready(app: FastAPI) -> None:
    ApiKeyStore(KEYS).create("web", Role.VIEWER)
    LEDGER.write_text('{"cost_usd": 0.5}\n')
    with ReservationStore(LEDGER).exclusive(create=True) as section:
        assert section is not None
        section.add(model="m", estimated_cost_usd=0.25)
    before = files()

    assert ready(app) == failing()
    assert files() == before
    assert LEDGER.read_text() == '{"cost_usd": 0.5}\n'
    with closing(sqlite3.connect(STORE)) as connection:
        assert connection.execute("SELECT count(*) FROM reservations").fetchone() == (1,)


@pytest.mark.parametrize("error", [VectorStoreError(MARKER), RuntimeError(MARKER)])
def test_an_unreachable_qdrant_has_no_detail(
    app: FastAPI, system: System, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    def fail() -> None:
        raise error

    monkeypatch.setattr(system.index, "point_ids", fail)

    with captured_logs() as stream:
        assert ready(app) == failing("qdrant", "index")
    assert MARKER not in stream.getvalue()


def test_an_empty_index_is_not_ready(app: FastAPI, system: System) -> None:
    system.index.points.clear()

    assert ready(app) == failing("index")


def test_a_model_that_is_not_loaded_is_not_ready(system: System) -> None:
    app = create_app(load_settings(), system.pipeline())

    assert ready(app) == failing("model")
    assert "encoder" not in system.steps


def damage_ledger() -> None:
    LEDGER.write_text("{")


def replace_ledger() -> None:
    LEDGER.mkdir()


def protect_ledger() -> None:
    LEDGER.touch(mode=0o400)


def protect_directory() -> None:
    LEDGER.parent.chmod(0o500)


def damage_store() -> None:
    STORE.write_bytes(b"garbage" * 1000)


def protect_store() -> None:
    with ReservationStore(LEDGER).exclusive(create=True):
        pass
    STORE.chmod(0o400)


def change_store() -> None:
    """A store that can be read, and not written."""
    with closing(sqlite3.connect(STORE)) as connection:
        connection.execute("CREATE TABLE reservations (estimated_cost_usd REAL)")


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file modes")
@pytest.mark.parametrize(
    "damage",
    [
        damage_ledger,
        replace_ledger,
        protect_ledger,
        protect_directory,
        damage_store,
        protect_store,
        change_store,
    ],
)
def test_an_unusable_ledger_or_store_is_not_ready(app: FastAPI, damage: Callable[[], None]) -> None:
    LEDGER.parent.mkdir()
    damage()

    try:
        assert ready(app) == failing("ledger")
    finally:
        LEDGER.parent.chmod(stat.S_IRWXU)


def test_a_damaged_key_file_is_not_ready(app: FastAPI) -> None:
    KEYS.parent.mkdir()
    KEYS.write_text("{")
    KEYS.chmod(0o600)

    assert ready(app) == failing("keys")


def test_the_result_is_reused_for_two_seconds(
    app: FastAPI, system: System, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads = count_reads(system, monkeypatch)
    clock = Clock()
    monkeypatch.setattr(health, "time", clock)

    first = ready(app)
    system.index.points.clear()
    clock.now += 1.9
    assert ready(app) == first == failing()
    assert len(reads) == 1

    clock.now += 0.2
    assert ready(app) == failing("index")
    assert len(reads) == 2


def test_simultaneous_requests_share_one_check(
    app: FastAPI, system: System, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads = count_reads(system, monkeypatch)
    with TestClient(app) as client, ThreadPoolExecutor(8) as pool:
        answers = [pool.submit(client.get, "/ready") for _ in range(8)]
        wait_until(lambda: all(answer.done() for answer in answers))

    assert {answer.result().status_code for answer in answers} == {200}
    assert len(reads) == 1
