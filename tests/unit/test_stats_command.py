"""`rag stats` (S6.5 of 06-evaluation-suite)."""

import json
import shutil
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from rag_system.cli import main as cli_main
from rag_system.observability.store import EvaluationStore, Trace
from rag_system.resilience.reservations import ReservationStore

ROOT = Path(__file__).resolve().parents[2]
STORE = Path(".rag/eval.sqlite3")
LEDGER = Path(".rag/cost_ledger.jsonl")


@pytest.fixture(autouse=True)
def pricing(workdir: Path) -> None:
    shutil.copy(ROOT / "configs/pricing.yaml", workdir / "configs/pricing.yaml")


def stats(*options: str) -> Result:
    return CliRunner().invoke(cli_main.app, ["stats", *options])


def make_trace(retrieval_ms: float | None, generation_ms: float | None, cost: float) -> Trace:
    return Trace(
        "viewer",
        "es",
        "m",
        "v1",
        abstained=generation_ms is None,
        degraded=False,
        cached=retrieval_ms is None,
        cost_usd=cost,
        retrieval_ms=retrieval_ms,
        generation_ms=generation_ms,
    )


def test_without_a_store_every_metric_is_missing_and_no_file_is_created() -> None:
    text, data = stats(), stats("--json")

    assert (text.exit_code, data.exit_code) == (0, 0)
    assert "requests=0" in text.stdout
    assert "retrieval p50=n/a p95=n/a" in text.stdout
    assert "rates error=n/a abstention=n/a degraded=n/a cache_hit=n/a" in text.stdout
    values = json.loads(data.stdout)
    budget = values.pop("budget")
    assert values.pop("requests") == 0
    assert set(values.values()) == {None}
    assert budget["spent_usd"] == 0.0
    assert not STORE.exists()


def test_metrics_match_a_hand_calculation() -> None:
    store = EvaluationStore(STORE)
    store.save_trace(make_trace(10.0, 100.0, 0.003))
    store.save_trace(make_trace(20.0, 300.0, 0.001))
    store.save_trace(make_trace(40.0, None, 0.0))
    store.save_trace(make_trace(None, None, 0.0))
    store.save_trace(Trace("viewer", "es", "m", "v1", error_type="GenerationError"))
    LEDGER.write_text('{"cost_usd": 0.5}\n', encoding="utf-8")

    values = json.loads(stats("--json").stdout)

    assert values["requests"] == 5
    # Retrieval: 10, 20, 40. Generation: 100, 300.
    assert values["retrieval_p50_ms"] == 20.0
    assert values["retrieval_p95_ms"] == pytest.approx(38.0)
    assert values["generation_p50_ms"] == 200.0
    assert values["generation_p95_ms"] == pytest.approx(290.0)
    # The failed request has no cost and no outcome.
    assert values["mean_cost_usd"] == pytest.approx(0.001)
    assert values["total_cost_usd"] == pytest.approx(0.004)
    assert values["error_rate"] == pytest.approx(0.2)
    assert values["abstention_rate"] == pytest.approx(0.5)
    assert values["cache_hit_rate"] == pytest.approx(0.25)
    assert values["degraded_rate"] == 0.0
    assert values["budget"]["spent_usd"] == 0.5
    assert "retrieval p50=20.0ms p95=38.0ms" in stats().stdout
    assert "error=20.0% abstention=50.0% degraded=0.0% cache_hit=25.0%" in stats().stdout


def test_the_budget_includes_the_reservations() -> None:
    LEDGER.parent.mkdir()
    LEDGER.write_text('{"cost_usd": 0.5}\n', encoding="utf-8")
    with ReservationStore(LEDGER).exclusive(create=True) as section:
        assert section is not None
        section.add(model="m", estimated_cost_usd=0.25)

    budget = json.loads(stats("--json").stdout)["budget"]

    assert (budget["spent_usd"], budget["reserved_usd"]) == (0.5, 0.25)
    assert (budget["reserved_call_count"], budget["remaining_usd"]) == (1, 4.25)
    text = stats().stdout
    assert "ledger spent=$0.500000 reserved=$0.250000 remaining=$4.250000" in text
    assert "calls=1 reserved_calls=1" in text


def test_days_excludes_older_traces() -> None:
    store = EvaluationStore(STORE)
    for _ in range(2):
        store.save_trace(make_trace(10.0, 100.0, 0.0))
    old = (datetime.now(UTC) - timedelta(days=3)).isoformat()
    with closing(sqlite3.connect(STORE)) as connection:
        connection.execute("UPDATE traces SET created_at = ? WHERE trace_id = 1", (old,))
        connection.commit()

    assert "requests=1" in stats("--days", "2").stdout
    assert "requests=2" in stats("--days", "4").stdout
    assert "requests=2" in stats().stdout


@pytest.mark.parametrize("days", ["0", "-1", "36501"])
def test_invalid_days_exit_2(days: str) -> None:
    assert stats("--days", days).exit_code == 2


@pytest.mark.parametrize("path", [STORE, LEDGER])
def test_corrupt_file_exits_1(path: Path) -> None:
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(b"neither a database nor a ledger, but long enough" * 20)

    result = stats()

    assert result.exit_code == 1
    assert path.name in result.stderr
