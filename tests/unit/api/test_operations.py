"""`/v1/metrics`, `/v1/evals`, and `/v1/traces`: read-only operations data (S7)."""

import base64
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
from rag_system.domain.models import Role, TokenUsage
from rag_system.evaluation.comparison import ReportRuns, find_run
from rag_system.evaluation.report_files import build_report
from rag_system.observability.store import EvaluationStore, RunIdentity, RunStatus, Trace
from rag_system.resilience.pricing import load_pricing
from rag_system.resilience.reservations import ReservationStore
from tests.unit.api.test_query import connect
from tests.unit.test_eval_aggregates import CALLS, CASES, SCORES
from tests.unit.test_eval_comparison import BASELINE
from tests.unit.test_evaluation_store import IDENTITY
from tests.unit.test_query_pipeline import ROOT, System
from tests.unit.test_stats_command import make_trace

STORE = Path(".rag/eval.sqlite3")
LEDGER = Path(".rag/cost_ledger.jsonl")
TRACE = Trace(role="viewer", language="es", model="haiku", prompt_version="v1")
LISTS = ("/v1/evals", "/v1/traces")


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


@pytest.fixture
def traces(runs: EvaluationStore) -> EvaluationStore:
    """Five traces with the IDs 1 to 5."""
    for changes in (
        {"abstained": False, "cached": True},
        {"role": "hr", "abstained": True},
        {"language": "en", "error_type": "GenerationError"},
        {"model": "sonnet", "abstained": False},
        {"role": "hr", "language": "en", "abstained": False, "degraded": True},
    ):
        runs.save_trace(dataclasses.replace(TRACE, **changes))
    return runs


def get(client: TestClient, path: str, **parameters: object) -> dict[str, Any]:
    response = client.get(path, params={name: str(value) for name, value in parameters.items()})
    assert response.status_code == 200, response.text
    answer: dict[str, Any] = response.json()
    return answer


def update(statement: str, *values: object) -> None:
    with closing(sqlite3.connect(STORE)) as connection, connection:
        connection.execute(statement, values)


def add_run(
    store: EvaluationStore,
    run_id: str,
    day: int = 1,
    *,
    identity: RunIdentity = IDENTITY,
    status: RunStatus = "completed",
) -> None:
    store.create_run(run_id, identity, git_commit="abc", git_dirty=True)
    store.set_status(run_id, status)
    started_at = f"2027-01-{day:02}T00:00:00+00:00"
    update("UPDATE runs SET started_at = ? WHERE run_id = ?", started_at, run_id)


def add_measurements(store: EvaluationStore, run_id: str) -> None:
    for position, case in enumerate(CASES):
        scores = [score for score in SCORES if score.case_id == case.case_id]
        store.save_case(run_id, dataclasses.replace(case, position=position), scores)
    for call in CALLS:
        call_id = store.reserve_call(
            run_id,
            kind="judge" if call.kind == "judge" else "generation",
            model=call.model,
            case_id=call.case_id,
            role=call.role,
            cost_usd=1.0,
        )
        usage = TokenUsage(call.input_tokens, call.output_tokens)
        store.settle_call(call_id, usage=usage, cost_usd=call.cost_usd, estimated=call.estimated)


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
        ("/v1/evals", STORE, "store_unavailable"),
        ("/v1/evals/run", STORE, "store_unavailable"),
        ("/v1/traces", STORE, "store_unavailable"),
    ],
)
def test_a_damaged_file_has_its_code(admin: TestClient, path: str, file: Path, code: str) -> None:
    file.write_bytes(b"neither a database nor a ledger, but long enough" * 20)

    response = admin.get(path)

    assert (response.status_code, response.json()["code"]) == (503, code)
    assert file.name not in response.text


# Evaluation runs (S7.2)


def test_runs_are_listed_from_newest_to_oldest(admin: TestClient, runs: EvaluationStore) -> None:
    add_run(runs, "b", 2, identity=BASELINE, status="stopped_budget")
    add_run(runs, "z", 1)
    add_run(runs, "c", 2)

    answer = get(admin, "/v1/evals")

    assert [run["run_id"] for run in answer["items"]] == ["c", "b", "z"]
    assert answer["next_cursor"] is None
    assert answer["items"][1] == {
        "run_id": "b",
        "started_at": "2027-01-02T00:00:00Z",
        "status": "stopped_budget",
        "system": "baseline",
        "split": "report",
        "case_selection": "all",
        "generation_model": "claude-haiku-5-5",
        "routine_judge_model": "claude-haiku-5-5",
        "final_judge_model": None,
    }


@pytest.mark.parametrize("status", ["completed", "completed_with_errors"])
def test_a_finished_run_has_the_aggregates_of_the_report(
    admin: TestClient, runs: EvaluationStore, status: RunStatus
) -> None:
    for run_id, identity in (("rag", IDENTITY), ("baseline", BASELINE)):
        add_run(runs, run_id, identity=identity, status=status)
        add_measurements(runs, run_id)
    rag, baseline = find_run(runs, "rag"), find_run(runs, "baseline")
    assert rag is not None and baseline is not None
    report = build_report(ReportRuns(rag, baseline), load_pricing(Path("configs/pricing.yaml")))

    details = {run_id: get(admin, f"/v1/evals/{run_id}") for run_id in ("rag", "baseline")}

    metrics = {run_id: detail.pop("metrics") for run_id, detail in details.items()}
    assert metrics == report.content["metrics"]
    assert metrics["rag"]["errors"] == {"count": 1, "total": 6, "value": 0.166667}
    assert metrics["rag"]["judges"]["haiku"]["faithfulness"]["all"] == {
        "mean": 0.8,
        "scored": 2,
        "eligible": 2,
        "complete": True,
    }
    assert metrics["baseline"]["retrieval"] is None
    listed = {run["run_id"]: run for run in get(admin, "/v1/evals")["items"]}
    assert details == listed


@pytest.mark.parametrize("status", ["running", "stopped_budget", "failed"])
def test_an_unfinished_run_has_no_metrics(
    admin: TestClient, runs: EvaluationStore, status: RunStatus
) -> None:
    add_run(runs, "run", status=status)
    add_measurements(runs, "run")

    detail = get(admin, "/v1/evals/run")

    assert (detail["status"], detail["metrics"]) == (status, None)


@pytest.mark.parametrize("stored", [True, False])
def test_an_unknown_run_is_not_found(
    admin: TestClient, runs: EvaluationStore, stored: bool
) -> None:
    if stored:
        add_run(runs, "run")

    response = admin.get("/v1/evals/sentinel3f9a1c")

    assert (response.status_code, response.json()["code"]) == (404, "not_found")
    assert "sentinel3f9a1c" not in response.text
    assert STORE.exists() is stored


# Traces (S7.3)


def ids(answer: dict[str, Any]) -> list[int]:
    return [trace["trace_id"] for trace in answer["items"]]


def test_a_trace_has_every_stored_field(admin: TestClient, runs: EvaluationStore) -> None:
    trace = Trace("hr", "en", "haiku", "v1", None, False, True, False, 5, 2, 10, 20, 30, 40, 0.5)
    runs.save_trace(dataclasses.replace(trace, retrieval_ms=1.5, generation_ms=2.5))

    [item] = get(admin, "/v1/traces")["items"]

    created_at = datetime.fromisoformat(item.pop("created_at"))
    assert abs(datetime.now(UTC) - created_at) < timedelta(minutes=1)
    assert item == {
        "trace_id": 1,
        "role": "hr",
        "language": "en",
        "model": "haiku",
        "prompt_version": "v1",
        "error_type": None,
        "abstained": False,
        "degraded": True,
        "cached": False,
        "retrieved_count": 5,
        "citation_count": 2,
        "input_tokens": 10,
        "output_tokens": 20,
        "cache_write_tokens": 30,
        "cache_read_tokens": 40,
        "cost_usd": 0.5,
        "retrieval_ms": 1.5,
        "generation_ms": 2.5,
    }


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        ({}, [5, 4, 3, 2, 1]),
        ({"role": "hr"}, [5, 2]),
        ({"language": "en"}, [5, 3]),
        ({"model": "sonnet"}, [4]),
        ({"model": "SONNET"}, []),
        ({"model": "m" * 100}, []),
        ({"abstained": "true"}, [2]),
        ({"abstained": "false"}, [5, 4, 1]),
        ({"failed": "true"}, [3]),
        ({"failed": "false"}, [5, 4, 2, 1]),
        ({"role": "hr", "language": "en", "abstained": "false", "failed": "false"}, [5]),
    ],
)
def test_each_filter_selects_traces(
    admin: TestClient, traces: EvaluationStore, filters: dict[str, str], expected: list[int]
) -> None:
    assert ids(get(admin, "/v1/traces", **filters)) == expected


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("role", "root"),
        ("role", "HR"),
        ("role", ""),
        ("language", "fr"),
        ("language", ""),
        ("model", ""),
        ("model", "m" * 101),
        *((name, value) for name in ("abstained", "failed") for value in ("1", "True", "yes", "")),
    ],
)
def test_any_other_value_of_a_filter_is_rejected(admin: TestClient, name: str, value: str) -> None:
    assert_invalid(admin, "/v1/traces", name, value)


# Pages (S7.4)


def test_trace_pages_have_no_gaps_or_duplicates(admin: TestClient, traces: EvaluationStore) -> None:
    first = get(admin, "/v1/traces", limit=2)
    traces.save_trace(TRACE)
    second = get(admin, "/v1/traces", limit=2, cursor=first["next_cursor"])
    third = get(admin, "/v1/traces", limit=2, cursor=second["next_cursor"])

    assert [ids(page) for page in (first, second, third)] == [[5, 4], [3, 2], [1]]
    assert third["next_cursor"] is None


def test_a_filter_applies_to_every_page(admin: TestClient, traces: EvaluationStore) -> None:
    first = get(admin, "/v1/traces", limit=1, role="hr")
    second = get(admin, "/v1/traces", limit=1, role="hr", cursor=first["next_cursor"])

    assert (ids(first), ids(second), second["next_cursor"]) == ([5], [2], None)


def test_run_pages_have_no_gaps_or_duplicates(admin: TestClient, runs: EvaluationStore) -> None:
    for run_id, day in (("b", 2), ("z", 1), ("ñ", 2), ("a", 2)):
        add_run(runs, run_id, day)

    first = get(admin, "/v1/evals", limit=1)
    add_run(runs, "new", 3)
    second = get(admin, "/v1/evals", limit=2, cursor=first["next_cursor"])
    third = get(admin, "/v1/evals", limit=2, cursor=second["next_cursor"])

    pages = [[run["run_id"] for run in page["items"]] for page in (first, second, third)]
    assert pages == [["ñ"], ["b", "a"], ["z"]]
    assert third["next_cursor"] is None


def test_a_page_has_50_items_by_default_and_100_at_most(
    admin: TestClient, runs: EvaluationStore
) -> None:
    runs.save_trace(TRACE)
    update(
        "WITH RECURSIVE numbers(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM numbers WHERE n < 100)"
        " INSERT INTO traces (created_at, role, language, model, prompt_version)"
        " SELECT created_at, role, language, model, prompt_version FROM traces, numbers"
    )

    assert len(get(admin, "/v1/traces")["items"]) == 50
    assert len(get(admin, "/v1/traces", limit=100)["items"]) == 100


@pytest.mark.parametrize("path", LISTS)
def test_a_missing_store_has_empty_pages_and_is_not_created(admin: TestClient, path: str) -> None:
    assert get(admin, path) == {"items": [], "next_cursor": None}
    assert not STORE.exists()


@pytest.mark.parametrize("path", LISTS)
@pytest.mark.parametrize("limit", ["0", "101", "-1", "a", ""])
def test_an_invalid_limit_is_rejected(admin: TestClient, path: str, limit: str) -> None:
    assert_invalid(admin, path, "limit", limit)


def encoded(content: str) -> str:
    return base64.urlsafe_b64encode(content.encode()).decode().rstrip("=")


TIME = "2027-01-01T00:00:00+00:00"


@pytest.mark.parametrize("path", LISTS)
@pytest.mark.parametrize(
    "cursor",
    [
        "",
        "a",
        "!!!!",
        "ñ",
        "9" * 2000,
        encoded("{"),
        encoded("3"),
        encoded("{}"),
        encoded("[]"),
        encoded("[null]"),
        encoded("[true]"),
        encoded("[1.0]"),
        encoded("[0]"),
        encoded("[-1]"),
        encoded(f"[{2**63}]"),
        encoded("[1,2]"),
        encoded(" [1]"),
        encoded("[1]") + "=",
        encoded('["a","b"]'),
        encoded(f'["{TIME}",1]'),
        encoded(f'["{TIME}","\\ud800"]'),
        encoded(f'["{TIME}"]'),
        base64.urlsafe_b64encode(b'["\xff"]').decode(),
    ],
)
def test_an_invalid_cursor_is_rejected(
    admin: TestClient, traces: EvaluationStore, path: str, cursor: str
) -> None:
    assert_invalid(admin, path, "cursor", cursor)


def test_a_cursor_belongs_to_its_list(admin: TestClient, traces: EvaluationStore) -> None:
    add_run(traces, "a")
    add_run(traces, "b")
    cursors = {path: get(admin, path, limit=1)["next_cursor"] for path in LISTS}

    assert_invalid(admin, "/v1/evals", "cursor", cursors["/v1/traces"])
    assert_invalid(admin, "/v1/traces", "cursor", cursors["/v1/evals"])
