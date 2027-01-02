"""Unit tests for `rag budget` (S7.3) and its reservations (S5.4 of 07-api-service)."""

from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from rag_system.cli import main as cli_main
from rag_system.domain.errors import CostLedgerError
from rag_system.domain.models import TokenUsage
from rag_system.resilience.cost_guard import CostGuard
from rag_system.resilience.pricing import load_pricing
from rag_system.resilience.reservations import ReservationStore

ROOT = Path(__file__).resolve().parents[2]
RUNNER = CliRunner()
LEDGER = Path(".rag/cost_ledger.jsonl")
MODEL = "claude-haiku-5-5"
# The output tokens that cost $0.003.
CALL_TOKENS = 6_000


@pytest.fixture
def guard(workdir: Path) -> CostGuard:
    """The guard of the project, which shares its files with the command."""
    shutil.copy(ROOT / "configs/pricing.yaml", workdir / "configs/pricing.yaml")
    return CostGuard(load_pricing(ROOT / "configs/pricing.yaml"), LEDGER, 5.0, 0.05)


def budget(*options: str) -> Result:
    return RUNNER.invoke(cli_main.app, ["budget", *options])


def budget_json(*options: str) -> dict[str, float]:
    result = budget("--json", *options)
    assert result.exit_code == 0, result.output
    values: dict[str, float] = json.loads(result.stdout)
    return values


def execute(statement: str, *values: str) -> None:
    with closing(sqlite3.connect(ReservationStore(LEDGER).path())) as connection:
        connection.execute(statement, values)
        connection.commit()


def reserve(guard: CostGuard, *, age: timedelta = timedelta(0)) -> str:
    """Reserve $0.003 as if it happened `age` ago."""
    reservation_id = guard.reserve(MODEL, 0, CALL_TOKENS).reservation_id
    created_at = (datetime.now(UTC) - age).isoformat(timespec="microseconds")
    execute(
        "UPDATE reservations SET created_at = ? WHERE reservation_id = ?",
        created_at,
        reservation_id,
    )
    return reservation_id


def possible_spend(guard: CostGuard) -> float:
    summary = guard.budget_summary()
    return summary.spent_usd + summary.reserved_usd


def test_budget_command_works_without_api_key_text_json_and_corrupt_ledger(
    workdir: Path,
) -> None:
    shutil.copy(ROOT / "configs/pricing.yaml", workdir / "configs/pricing.yaml")

    # Empty ledger -> $0 spent, works without ANTHROPIC_API_KEY.
    res = RUNNER.invoke(cli_main.app, ["budget"])
    assert res.exit_code == 0, res.output
    assert "spent=$0.000000" in res.stdout
    assert "remaining=$5.000000" in res.stdout
    assert "warning=false" in res.stdout

    # Write a ledger entry crossing 80% ($4.10 / $5.00).
    ledger = workdir / ".rag/cost_ledger.jsonl"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text('{"cost_usd": 4.10, "estimated": true}\n', encoding="utf-8")

    res_json = RUNNER.invoke(cli_main.app, ["budget", "--json"])
    assert res_json.exit_code == 0, res_json.output
    data = json.loads(res_json.stdout)
    assert data["spent_usd"] == pytest.approx(4.10)
    assert data["remaining_usd"] == pytest.approx(0.90)
    assert data["warning"] is True
    assert data["call_count"] == 1
    assert data["estimated_call_count"] == 1

    # Corrupt ledger -> exit 1.
    ledger.write_text("{corrupt\n", encoding="utf-8")
    res_bad = RUNNER.invoke(cli_main.app, ["budget"])
    assert res_bad.exit_code == 1


def test_budget_command_exits_2_on_invalid_pricing_or_config(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Invalid / missing pricing file -> exit 2.
    monkeypatch.setenv("RAG_BUDGET__PRICING_FILE", str(workdir / "missing_pricing.yaml"))
    res_pricing = RUNNER.invoke(cli_main.app, ["budget"])
    assert res_pricing.exit_code == 2
    assert "Pricing:" in res_pricing.stderr

    # Invalid configuration -> exit 2.
    monkeypatch.delenv("RAG_BUDGET__PRICING_FILE")
    monkeypatch.setenv("RAG_LOG_LEVEL", "INVALID")
    res_cfg = RUNNER.invoke(cli_main.app, ["budget"])
    assert res_cfg.exit_code == 2
    assert "Configuration:" in res_cfg.stderr


def test_budget_reports_the_reservations_apart_from_the_spend(guard: CostGuard) -> None:
    empty = budget_json()
    assert (empty["reserved_usd"], empty["reserved_call_count"]) == (0.0, 0)
    assert not ReservationStore(LEDGER).path().exists()

    guard.record_usage(MODEL, TokenUsage(input_tokens=0, output_tokens=CALL_TOKENS))
    reserve(guard)
    reserve(guard)

    data = budget_json()
    assert data["spent_usd"] == pytest.approx(0.003)
    assert data["reserved_usd"] == pytest.approx(0.006)
    assert data["reserved_call_count"] == 2
    assert data["remaining_usd"] == pytest.approx(5.0 - 0.009)
    assert data["call_count"] == 1
    assert data["warning"] is False
    text = budget().stdout
    assert "spent=$0.003000 reserved=$0.006000 remaining=$4.991000" in text
    assert "reserved_calls=2" in text


def test_reservations_alone_can_raise_the_warning_and_use_the_whole_budget(
    guard: CostGuard,
) -> None:
    reserve(guard)
    pricing = load_pricing(ROOT / "configs/pricing.yaml")
    # The warning starts at 80% of the limit, and $0.003 is reserved.
    for limit, warning in ((0.0038, False), (0.0037, True), (0.002, True)):
        summary = CostGuard(pricing, LEDGER, limit, 0.001).budget_summary()
        assert (summary.spent_usd, summary.warning) == (0.0, warning)
    assert summary.remaining_usd == 0.0


def test_release_turns_only_stale_reservations_into_estimated_spend(guard: CostGuard) -> None:
    guard.record_usage(MODEL, TokenUsage(input_tokens=0, output_tokens=CALL_TOKENS))
    reserve(guard, age=timedelta(hours=2))
    reserve(guard, age=timedelta(days=3))
    reserve(guard, age=timedelta(minutes=59))
    before = guard.budget_summary()
    real, *_ = LEDGER.read_text(encoding="utf-8").splitlines()

    released = budget_json("--release-stale")

    assert released == {"released_call_count": 2, "released_usd": pytest.approx(0.006)}
    first, *entries = LEDGER.read_text(encoding="utf-8").splitlines()
    assert first == real
    assert len(entries) == 2
    for entry in map(json.loads, entries):
        assert list(entry) == list(json.loads(real))
        assert datetime.now(UTC) - datetime.fromisoformat(entry.pop("timestamp")) < timedelta(
            minutes=1
        )
        assert entry == {
            "model": MODEL,
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 0,
            "cost_usd": 0.003,
            "estimated": True,
        }
    after = guard.budget_summary()
    assert after.spent_usd == pytest.approx(0.009)
    assert (after.reserved_usd, after.reserved_call_count) == (0.003, 1)
    assert after.remaining_usd == pytest.approx(before.remaining_usd)
    assert budget_json("--release-stale") == {"released_call_count": 0, "released_usd": 0.0}


def test_release_says_that_it_does_not_restore_the_budget(guard: CostGuard) -> None:
    reserve(guard, age=timedelta(hours=2))

    result = budget("--release-stale")

    assert result.exit_code == 0, result.output
    assert "released_calls=1 released=$0.003000" in result.stdout
    assert "does not restore the budget" in result.stdout


def test_a_reservation_is_stale_only_after_more_than_one_hour(guard: CostGuard) -> None:
    reserve(guard)
    with closing(sqlite3.connect(ReservationStore(LEDGER).path())) as connection:
        (text,) = connection.execute("SELECT created_at FROM reservations").fetchone()
    limit = datetime.fromisoformat(text) + timedelta(hours=1)

    assert guard.release_stale(now=limit).call_count == 0
    assert guard.release_stale(now=limit + timedelta(microseconds=1)).call_count == 1


def test_release_without_a_store_creates_nothing(guard: CostGuard) -> None:
    assert budget_json("--release-stale") == {"released_call_count": 0, "released_usd": 0.0}
    assert not LEDGER.parent.exists()


def test_a_release_that_cannot_write_the_ledger_keeps_the_reservations(
    guard: CostGuard, monkeypatch: pytest.MonkeyPatch
) -> None:
    reserve(guard, age=timedelta(hours=2))
    with monkeypatch.context() as patch:
        patch.setattr("rag_system.resilience.cost_guard.os.write", lambda _fd, _data: 0)
        result = budget("--release-stale")

    assert result.exit_code == 1
    assert "partial write" in result.stderr
    assert guard.budget_summary().reserved_call_count == 1


def test_a_release_that_cannot_remove_the_reservations_fails_on_the_safe_side(
    guard: CostGuard,
) -> None:
    for _ in range(2):
        reserve(guard, age=timedelta(hours=2))
    # Only the second removal fails: none of them may be committed.
    execute(
        "CREATE TRIGGER keep BEFORE DELETE ON reservations "
        "WHEN (SELECT COUNT(*) FROM reservations) = 1 BEGIN SELECT RAISE(ABORT, 'kept'); END"
    )

    assert budget("--release-stale").exit_code == 1

    assert guard.budget_summary().reserved_call_count == 2
    assert possible_spend(guard) == pytest.approx(0.012)


@pytest.mark.parametrize("created_at", ["yesterday", "2020-01-01T00:00:00"])
def test_an_invalid_time_releases_nothing(guard: CostGuard, created_at: str) -> None:
    reserve(guard, age=timedelta(hours=2))
    reserve(guard)
    execute(
        "UPDATE reservations SET created_at = ? WHERE rowid = (SELECT MAX(rowid) "
        "FROM reservations)",
        created_at,
    )

    with pytest.raises(CostLedgerError, match="invalid time"):
        guard.release_stale()

    assert budget("--release-stale").exit_code == 1
    assert not LEDGER.exists()
    assert guard.budget_summary().reserved_call_count == 2


def test_release_exits_1_for_a_damaged_ledger_and_does_not_append(guard: CostGuard) -> None:
    reserve(guard, age=timedelta(hours=2))
    LEDGER.write_text('{"cost_usd": 1.0}', encoding="utf-8")

    assert budget("--release-stale").exit_code == 1
    assert LEDGER.read_text(encoding="utf-8") == '{"cost_usd": 1.0}'
    LEDGER.unlink()
    assert guard.budget_summary().reserved_call_count == 1
