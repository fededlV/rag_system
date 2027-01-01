"""Rate limits for each key and for the failed authentications of an address (S8.2)."""

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from rag_system.api.app import create_app
from rag_system.api.auth import MAX_TRACKED_ADDRESSES, AccessGuard
from rag_system.config import load_settings
from rag_system.domain.models import Role
from rag_system.security.api_keys import ApiKeyStore

WRONG = f"rag_00000000_{'a' * 43}"


class Clock:
    now = 100.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def keys(workdir: Path) -> ApiKeyStore:
    return ApiKeyStore(load_settings().api.keys_path)


def build(clock: Clock) -> FastAPI:
    settings = load_settings()
    app = create_app(settings)
    app.state.guard = AccessGuard(settings, clock=clock)

    @app.post("/v1/query")
    def query() -> None: ...

    @app.get("/v1/admin")
    def admin() -> None: ...

    return app


@pytest.fixture
def app(workdir: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock) -> FastAPI:
    monkeypatch.setenv("RAG_SECURITY__RATE_LIMIT__MAX_REQUESTS", "2")
    monkeypatch.setenv("RAG_SECURITY__RATE_LIMIT__WINDOW_SECONDS", "10")
    return build(clock)


def ask(
    app: FastAPI, key: str, *, address: str = "192.0.2.1", **headers: str
) -> tuple[int, str | None]:
    client = TestClient(app, client=(address, 1))
    response = client.post("/v1/query", headers={"Authorization": f"Bearer {key}", **headers})
    return response.status_code, response.headers.get("retry-after")


def test_a_key_is_limited_over_all_its_requests(
    app: FastAPI, keys: ApiKeyStore, clock: Clock
) -> None:
    key, other = keys.create("web", Role.VIEWER), keys.create("web", Role.VIEWER)
    client = TestClient(app, headers={"Authorization": f"Bearer {key}"})

    # A forbidden and an invalid request count too.
    assert client.get("/v1/admin").status_code == 403
    clock.now += 2.5
    assert client.post("/v1/query?a=1").status_code == 422

    # The limit comes before the authorization. The wait of 7.5 s is rounded up.
    response = client.get("/v1/admin")
    assert (response.status_code, response.json()["code"]) == (429, "rate_limited")
    assert response.headers["retry-after"] == "8"
    assert ask(app, key, address="192.0.2.2") == (429, "8")
    assert ask(app, other) == (200, None)

    clock.now += 7.5
    assert ask(app, key) == (200, None)


def test_an_address_is_limited_by_its_failures_only(
    app: FastAPI, keys: ApiKeyStore, clock: Clock
) -> None:
    key = keys.create("web", Role.VIEWER)
    assert [ask(app, WRONG)[0] for _ in range(3)] == [401, 401, 429]
    assert ask(app, WRONG) == (429, "10")

    # A valid key still works from that address, and other addresses are not affected.
    assert ask(app, key) == (200, None)
    assert ask(app, WRONG, address="192.0.2.2") == (401, None)

    clock.now += 10
    assert ask(app, WRONG) == (401, None)


def test_valid_requests_do_not_count_as_failures(app: FastAPI, keys: ApiKeyStore) -> None:
    key = keys.create("web", Role.VIEWER)
    assert [ask(app, key)[0] for _ in range(3)] == [200, 200, 429]

    assert ask(app, WRONG) == (401, None)


def test_the_forwarded_address_is_ignored(app: FastAPI) -> None:
    statuses = [
        ask(app, WRONG, **{"X-Forwarded-For": f"198.51.100.{number}"})[0] for number in range(3)
    ]

    assert statuses == [401, 401, 429]


def test_the_address_with_the_oldest_last_failure_is_replaced(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    assert MAX_TRACKED_ADDRESSES == 1024
    monkeypatch.setattr("rag_system.api.auth.MAX_TRACKED_ADDRESSES", 2)
    app = build(clock)
    first, second = "192.0.2.1", "192.0.2.2"
    for address in (first, first, second, second, first):
        clock.now += 1
        ask(app, WRONG, address=address)

    ask(app, WRONG, address="192.0.2.3")

    assert ask(app, WRONG, address=first)[0] == 429
    assert ask(app, WRONG, address=second)[0] == 401


def test_the_limits_can_be_disabled(
    workdir: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock, keys: ApiKeyStore
) -> None:
    monkeypatch.setenv("RAG_SECURITY__RATE_LIMIT__ENABLED", "false")
    monkeypatch.setenv("RAG_SECURITY__RATE_LIMIT__MAX_REQUESTS", "1")
    app = build(clock)
    key = keys.create("web", Role.VIEWER)

    assert [ask(app, key)[0] for _ in range(3)] == [200] * 3
    assert [ask(app, WRONG)[0] for _ in range(3)] == [401] * 3
