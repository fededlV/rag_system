"""`/v1/metrics`: read-only operations data (S7)."""

import dataclasses
import json
import shutil
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from rag_system.api.app import create_app
from rag_system.cli import main as cli_main
from rag_system.config import load_settings
from rag_system.domain.models import Role
from rag_system.observability.store import EvaluationStore, Trace
from rag_system.resilience.reservations import ReservationStore
from tests.unit.api.test_query import connect
from tests.unit.test_query_pipeline import ROOT, System
from tests.unit.test_stats_command import make_trace

STORE = Path(".rag/eval.sqlite3")
LEDGER = Path(".rag/cost_ledger.jsonl")
TRACE = Trace(role="viewer", language="es", model="haiku", prompt_version="v1")


@pytest.fixture
def app(workdir: Path) -> FastAPI:
    shutil.copy(ROOT / "configs/pricing.yaml", workdir / "configs/pricing.yaml")
    return create_app(load_settings(), System().pipeline())


@pytest.fixture
def admin(app: FastAPI) -> TestClient:
    return connect(app, Role.ADMIN)


@pytest.fixture
def runs(workdir: Path) -> EvaluationStore:
    return EvaluationStore(STORE)


def get(client: TestClient, path: str, **parameters: object) -> dict[str, Any]:
    response = client.get(path, params={name: str(value) for name, value in parameters.items()})
    assert response.status_code == 200, response.text
    answer: dict[str, Any] = response.json()
    return answer


def update(statement: str, *values: object) -> None:
    with closing(sqlite3.connect(STORE)) as connection, connection:
        connection.execute(statement, values)


# Metrics (S7.1)


def command(*options: str) -> dict[str, Any]:
    result = CliRunner().invoke(cli_main.app, ["stats", "--json", *options])
    assert result.exit_code == 0
    values: dict[str, Any] = json.loads(result.stdout)
    return values


def test_metrics_are_those_of_the_command(admin: TestClient, runs: EvaluationStore) -> None:
    runs.save_trace(make_trace(10.0, 100.0, 0.003))
    runs.save_trace(make_trace(20.0, 300.0, 0.001))
    runs.save_trace(make_trace(None, None, 0.0))
    runs.save_trace(dataclasses.replace(TRACE, error_type="GenerationError"))
    old = (datetime.now(UTC) - timedelta(days=3)).isoformat()
    update("UPDATE traces SET created_at = ? WHERE trace_id = 1", old)
    LEDGER.write_text('{"cost_usd": 0.5, "estimated": true}\n', encoding="utf-8")
    with ReservationStore(LEDGER).exclusive(create=True) as section:
        assert section is not None
        section.add(model="m", estimated_cost_usd=0.25)

    everything, recent = get(admin, "/v1/metrics"), get(admin, "/v1/metrics", days=2)

    assert everything == command()
    assert recent == command("--days", "2")
    assert (everything["requests"], recent["requests"]) == (4, 3)
    assert (everything["retrieval_p50_ms"], everything["generation_p50_ms"]) == (15.0, 200.0)
    budget = everything["budget"]
    assert (budget["spent_usd"], budget["reserved_usd"], budget["remaining_usd"]) == (
        0.5,
        0.25,
        4.25,
    )
    assert (budget["reserved_call_count"], budget["estimated_call_count"]) == (1, 1)


def test_a_metric_without_data_is_null(admin: TestClient) -> None:
    values = get(admin, "/v1/metrics")

    assert values == command()
    del values["budget"]
    assert values.pop("requests") == 0
    assert len(values) == 10 and set(values.values()) == {None}
    assert not STORE.exists() and not LEDGER.exists()


def test_a_store_that_is_being_created_has_no_metrics(admin: TestClient) -> None:
    STORE.touch()

    assert get(admin, "/v1/metrics")["requests"] == 0


@pytest.mark.parametrize("days", ["1", "36500"])
def test_the_limits_of_days_are_valid(admin: TestClient, days: str) -> None:
    assert get(admin, "/v1/metrics", days=days)["requests"] == 0


@pytest.mark.parametrize("days", ["0", "-1", "36501", "1.5", "true", "", "9" * 30])
def test_invalid_days_are_rejected(admin: TestClient, days: str) -> None:
    assert_invalid(admin, "/v1/metrics", "days", days)


def assert_invalid(client: TestClient, path: str, name: str, value: str) -> None:
    response = client.get(path, params={name: value})
    assert (response.status_code, response.json()["code"]) == (422, "invalid_request")
    [error] = response.json()["errors"]
    assert error["location"] == ["query", name]


@pytest.mark.parametrize(
    ("path", "file", "code"),
    [
        ("/v1/metrics", LEDGER, "ledger_unavailable"),
        ("/v1/metrics", STORE, "store_unavailable"),
    ],
)
def test_a_damaged_file_has_its_code(admin: TestClient, path: str, file: Path, code: str) -> None:
    file.write_bytes(b"neither a database nor a ledger, but long enough" * 20)

    response = admin.get(path)

    assert (response.status_code, response.json()["code"]) == (503, code)
    assert file.name not in response.text
