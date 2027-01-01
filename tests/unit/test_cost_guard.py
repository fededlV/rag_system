"""Append-only cost ledger and hard budget guard (S3.2, S3.3, S3.4)."""

import json
import logging
import math
import sqlite3
import subprocess
import sys
import threading
from contextlib import closing
from io import StringIO
from pathlib import Path

import pytest

from rag_system.domain.errors import BudgetExceededError, CostLedgerError
from rag_system.domain.models import TokenUsage
from rag_system.observability.telemetry import configure_logging
from rag_system.resilience.cost_guard import BudgetSummary, CostGuard
from rag_system.resilience.pricing import load_pricing
from rag_system.resilience.reservations import ReservationStore

ROOT = Path(__file__).resolve().parents[2]
MODEL = "claude-haiku-5-5"
# The output tokens that cost $0.003, so that three calls fit in a cap of $0.01.
CALL_TOKENS = 6_000
# Waits for a line on stdin, then tries four reservations and prints how many were accepted.
RESERVING_PROCESS = """
import sys
from pathlib import Path
from rag_system.domain.errors import BudgetExceededError
from rag_system.resilience.cost_guard import CostGuard
from rag_system.resilience.pricing import load_pricing

guard = CostGuard(load_pricing(Path(sys.argv[1])), sys.argv[2], 0.01, 0.01)
print("ready", flush=True)
sys.stdin.readline()
accepted = 0
for _ in range(4):
    try:
        guard.reserve("claude-haiku-5-5", 0, 6_000)
        accepted += 1
    except BudgetExceededError:
        pass
print(accepted)
"""


def make_guard(
    tmp_path: Path,
    *,
    max_budget_usd: float = 5.0,
    max_cost_per_query_usd: float = 0.05,
    ledger_path: Path | None = None,
    lock_timeout_seconds: float = 5.0,
) -> CostGuard:
    pricing = load_pricing(ROOT / "configs/pricing.yaml")
    return CostGuard(
        pricing=pricing,
        ledger_path=ledger_path or (tmp_path / ".rag/cost_ledger.jsonl"),
        max_budget_usd=max_budget_usd,
        max_cost_per_query_usd=max_cost_per_query_usd,
        lock_timeout_seconds=lock_timeout_seconds,
    )


def reserved_usd(guard: CostGuard) -> float:
    with ReservationStore(guard.ledger_path).exclusive(create=False) as section:
        return 0.0 if section is None else section.reserved_usd


def test_check_budget_does_not_create_file_and_record_usage_logs_creation(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    guard = make_guard(tmp_path)
    assert not guard.ledger_path.exists()
    assert guard.total_spent() == 0.0

    with caplog.at_level(logging.INFO):
        guard.check_budget(MODEL, estimated_input_tokens=1_000, max_output_tokens=1_024)
        assert not guard.ledger_path.exists()

        cost, total = guard.record_usage(
            MODEL, TokenUsage(input_tokens=1_000, output_tokens=200), estimated=False
        )

    assert guard.ledger_path.exists()
    assert any(rec.msg == "cost_ledger.created" for rec in caplog.records)
    expected = (1_000 * 0.10 + 200 * 0.50) / 1_000_000
    assert math.isclose(cost, expected, abs_tol=1e-12)
    assert math.isclose(total, expected, abs_tol=1e-12)
    assert math.isclose(guard.total_spent(), expected, abs_tol=1e-12)

    raw_lines = guard.ledger_path.read_text(encoding="utf-8").splitlines()
    assert len(raw_lines) == 1
    entry = json.loads(raw_lines[0])
    assert set(entry) == {
        "timestamp",
        "model",
        "input_tokens",
        "output_tokens",
        "cache_creation_input_tokens",
        "cache_read_input_tokens",
        "cost_usd",
        "estimated",
    }
    assert entry["estimated"] is False


def test_record_usage_appends_estimated_entries_and_accumulates(tmp_path: Path) -> None:
    guard = make_guard(tmp_path)
    c1, t1 = guard.record_usage(
        MODEL, TokenUsage(input_tokens=10_000, output_tokens=1_000), estimated=False
    )
    c2, t2 = guard.record_usage(
        MODEL, TokenUsage(input_tokens=5_000, output_tokens=1_024), estimated=True
    )

    assert math.isclose(t2, c1 + c2, abs_tol=1e-12)
    assert math.isclose(guard.total_spent(), t2, abs_tol=1e-12)
    entries = [
        json.loads(line) for line in guard.ledger_path.read_text(encoding="utf-8").splitlines()
    ]
    assert [e["estimated"] for e in entries] == [False, True]
    assert t1 < t2


def test_per_query_cap_blocks_before_call(tmp_path: Path) -> None:
    guard = make_guard(tmp_path, max_budget_usd=5.0, max_cost_per_query_usd=0.001)

    with pytest.raises(BudgetExceededError, match="per-query"):
        guard.check_budget(MODEL, estimated_input_tokens=20_000, max_output_tokens=1_024)


def test_total_budget_cap_blocks_when_spent_or_projected_exceeds_limit(tmp_path: Path) -> None:
    guard = make_guard(tmp_path, max_budget_usd=0.002, max_cost_per_query_usd=0.002)
    guard.record_usage(MODEL, TokenUsage(input_tokens=10_000, output_tokens=1_000))

    with pytest.raises(BudgetExceededError, match="total budget"):
        guard.check_budget(MODEL, estimated_input_tokens=5_000, max_output_tokens=1_024)


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("not json\n", "line 1"),
        ('{"cost_usd": 0.01}\n{bad}\n', "line 2"),
        ('{"model": "claude-haiku-5-5"}\n', "line 1"),
        ('{"cost_usd": -0.01}\n', "line 1"),
        ('{"cost_usd": true}\n', "line 1"),
        ('{"cost_usd": "0.01"}\n', "line 1"),
        ('{"cost_usd": NaN}\n', "line 1"),
        ('{"cost_usd": Infinity}\n', "line 1"),
        (f'{{"cost_usd": {"9" * 400}}}\n', "line 1"),
        ("[" * 2000 + "]" * 2000 + "\n", "line 1"),
        ('{"cost_usd": 0.01}', "newline"),
    ],
)
def test_corrupt_ledger_fails_closed_with_repair_hint(
    tmp_path: Path, content: str, expected: str
) -> None:
    ledger = tmp_path / ".rag/cost_ledger.jsonl"
    ledger.parent.mkdir(parents=True)
    ledger.write_text(content, encoding="utf-8")
    guard = make_guard(tmp_path, ledger_path=ledger)

    with pytest.raises(CostLedgerError) as caught:
        guard.total_spent()

    msg = str(caught.value)
    assert expected in msg
    assert "repair" in msg.lower()


def test_unwritable_ledger_fails_closed_before_and_after_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A directory where the ledger file is expected cannot be read or written as a file.
    bad_path = tmp_path / "is_a_dir"
    bad_path.mkdir()
    guard = make_guard(tmp_path, ledger_path=bad_path)

    with pytest.raises(CostLedgerError):
        guard.total_spent()

    ledger = tmp_path / ".rag/cost_ledger.jsonl"
    guard2 = make_guard(tmp_path, ledger_path=ledger)
    monkeypatch.setattr("rag_system.resilience.cost_guard.os.access", lambda *_a, **_kw: False)
    with pytest.raises(CostLedgerError, match="writable"):
        guard2.check_budget(MODEL, estimated_input_tokens=100, max_output_tokens=100)


def test_read_error_append_error_and_short_write_raise_cost_ledger_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger = tmp_path / ".rag/cost_ledger.jsonl"
    ledger.parent.mkdir(parents=True)
    ledger.write_text('{"cost_usd": 0.01}\n', encoding="utf-8")
    guard = make_guard(tmp_path, ledger_path=ledger)

    # Read OSError.
    def fail_read(*_a: object, **_kw: object) -> str:
        raise OSError("permission denied")

    monkeypatch.setattr(Path, "read_text", fail_read)
    with pytest.raises(CostLedgerError, match="cannot read ledger"):
        guard.total_spent()
    monkeypatch.undo()

    # Append OSError.
    def fail_open(*_a: object, **_kw: object) -> int:
        raise OSError("disk full")

    monkeypatch.setattr("rag_system.resilience.cost_guard.os.open", fail_open)
    with pytest.raises(CostLedgerError, match="failed to append"):
        guard.record_usage(MODEL, TokenUsage(input_tokens=10, output_tokens=5))
    monkeypatch.undo()

    # Partial write (short os.write).
    monkeypatch.setattr("rag_system.resilience.cost_guard.os.write", lambda _fd, _data: 1)
    with pytest.raises(CostLedgerError, match="partial write"):
        guard.record_usage(MODEL, TokenUsage(input_tokens=10, output_tokens=5))


def test_unsearchable_parent_dir_and_readonly_file_raise_cost_ledger_error(
    tmp_path: Path,
) -> None:
    # Real chmod 0o000 on parent dir -> Python 3.12 Path.exists() raises PermissionError.
    locked_dir = tmp_path / "locked"
    locked_dir.mkdir()
    locked_ledger = locked_dir / "cost_ledger.jsonl"
    locked_dir.chmod(0o000)
    try:
        guard = make_guard(tmp_path, ledger_path=locked_ledger)
        with pytest.raises(CostLedgerError, match="cost_ledger.jsonl"):
            guard.total_spent()
        with pytest.raises(CostLedgerError, match="cost_ledger.jsonl"):
            guard.check_writable()
    finally:
        locked_dir.chmod(0o700)

    # Existing read-only ledger file -> check_writable raises CostLedgerError.
    ro_ledger = tmp_path / "ro_ledger.jsonl"
    ro_ledger.write_text('{"cost_usd": 0.01}\n', encoding="utf-8")
    ro_ledger.chmod(0o400)
    try:
        ro_guard = make_guard(tmp_path, ledger_path=ro_ledger)
        with pytest.raises(CostLedgerError, match="not writable"):
            ro_guard.check_writable()
    finally:
        ro_ledger.chmod(0o600)

    # Parent path blocked by a regular file -> mkdir fails with CostLedgerError.
    blocker = tmp_path / "blocker_file"
    blocker.write_text("x", encoding="utf-8")
    bad_guard = make_guard(tmp_path, ledger_path=blocker / "cost_ledger.jsonl")
    with pytest.raises(CostLedgerError, match="cannot prepare"):
        bad_guard.check_writable()


def test_budget_summary_warning_and_exceeded_logs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    buf = StringIO()
    configure_logging("DEBUG")
    handler = logging.getLogger().handlers[0]
    monkeypatch.setattr(handler, "stream", buf)

    ledger = tmp_path / ".rag/cost_ledger.jsonl"
    pricing = load_pricing(ROOT / "configs/pricing.yaml")
    guard = CostGuard(
        pricing=pricing,
        ledger_path=ledger,
        max_budget_usd=0.001,
        max_cost_per_query_usd=0.001,
        warn_threshold_ratio=0.80,
    )
    empty = guard.budget_summary()
    assert empty == BudgetSummary(
        spent_usd=0.0,
        remaining_usd=0.001,
        max_budget_usd=0.001,
        max_cost_per_query_usd=0.001,
        warn_threshold_ratio=0.80,
        warning=False,
        call_count=0,
        estimated_call_count=0,
    )
    assert guard.is_warning() is False

    # First call: 1000 input + 1000 output on haiku = $0.0001 + $0.0005 = $0.0006 (< $0.0008).
    guard.record_usage(MODEL, TokenUsage(input_tokens=1000, output_tokens=1000), estimated=False)
    assert guard.is_warning() is False
    assert "budget.warning" not in buf.getvalue()

    # Second call (estimated): +$0.0003 -> $0.0009 (>= $0.0008 -> warning!).
    guard.record_usage(MODEL, TokenUsage(input_tokens=500, output_tokens=500), estimated=True)
    summary = guard.budget_summary()
    assert summary.spent_usd == pytest.approx(0.0009)
    assert summary.remaining_usd == pytest.approx(0.0001)
    assert summary.warning is True
    assert summary.call_count == 2
    assert summary.estimated_call_count == 1
    assert "budget.warning" in buf.getvalue()

    # Exceeding budget logs budget.exceeded before raising BudgetExceededError.
    with pytest.raises(BudgetExceededError):
        guard.check_budget(MODEL, estimated_input_tokens=1000, max_output_tokens=1000)
    assert "budget.exceeded" in buf.getvalue()

    # Corrupt ledger fails closed in budget_summary() too.
    ledger.write_text("{bad\n", encoding="utf-8")
    with pytest.raises(CostLedgerError):
        guard.budget_summary()


@pytest.mark.parametrize(
    ("cache_write_tokens", "expected"),
    [
        # Up to 100,000 input tokens: 0.125 USD per MTok. Above it: five times as much.
        (100_000, 0.0125),
        (100_001, 0.062500625),
    ],
)
def test_cache_writes_are_estimated_at_the_rate_of_their_tier(
    tmp_path: Path, cache_write_tokens: int, expected: float
) -> None:
    guard = CostGuard(
        pricing=load_pricing(ROOT / "configs/pricing.yaml"),
        ledger_path=tmp_path / "ledger.jsonl",
        max_budget_usd=5.0,
        max_cost_per_query_usd=0.05,
    )

    estimate = guard.check_budget(
        "claude-haiku-5-5",
        0,
        0,
        estimated_cache_write_tokens=cache_write_tokens,
        max_cost_per_call_usd=0.10,
    )

    assert math.isclose(estimate, expected, abs_tol=1e-12)


def test_call_limit_replaces_the_query_cap_and_is_inclusive(tmp_path: Path) -> None:
    guard = CostGuard(
        pricing=load_pricing(ROOT / "configs/pricing.yaml"),
        ledger_path=tmp_path / "ledger.jsonl",
        max_budget_usd=0.09,
        max_cost_per_query_usd=0.05,
    )
    sonnet = "claude-sonnet-5-6"

    # 8,000 output tokens of Sonnet cost 0.08 USD.
    assert math.isclose(guard.check_budget(sonnet, 0, 8000, max_cost_per_call_usd=0.08), 0.08)
    with pytest.raises(BudgetExceededError, match=r"per-call cap \(\$0\.07\)"):
        guard.check_budget(sonnet, 0, 8000, max_cost_per_call_usd=0.07)
    with pytest.raises(BudgetExceededError, match=r"per-query cap \(\$0\.05\)"):
        guard.check_budget(sonnet, 0, 8000)
    with pytest.raises(BudgetExceededError, match="total budget cap"):
        guard.check_budget(sonnet, 0, 9500, max_cost_per_call_usd=0.10)


def test_parallel_threads_reserve_only_the_calls_that_fit(tmp_path: Path) -> None:
    barrier = threading.Barrier(8)
    outcomes: list[str] = []

    def call() -> None:
        # One guard for each thread, as in separate commands.
        guard = make_guard(tmp_path, max_budget_usd=0.01)
        barrier.wait()
        try:
            guard.reserve(MODEL, 0, CALL_TOKENS)
            outcomes.append("reserved")
        except BudgetExceededError:
            outcomes.append("rejected")

    threads = [threading.Thread(target=call) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(outcomes) == ["rejected"] * 5 + ["reserved"] * 3
    assert reserved_usd(make_guard(tmp_path)) == pytest.approx(0.009)


def test_two_processes_reserve_only_the_calls_that_fit(tmp_path: Path) -> None:
    ledger = tmp_path / "ledger.jsonl"
    command = [
        sys.executable,
        "-c",
        RESERVING_PROCESS,
        str(ROOT / "configs/pricing.yaml"),
        str(ledger),
    ]
    processes = [
        subprocess.Popen(  # noqa: S603 - a fixed command
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        )
        for _ in range(2)
    ]
    for process in processes:
        assert process.stdout is not None
        assert process.stdout.readline() == "ready\n"
    for process in processes:
        assert process.stdin is not None
        process.stdin.write("go\n")
        process.stdin.flush()
    accepted = [int(process.communicate(timeout=30)[0]) for process in processes]

    assert sum(accepted) == 3
    assert reserved_usd(make_guard(tmp_path, ledger_path=ledger)) == pytest.approx(0.009)


def test_reservation_at_the_exact_limit_fits_and_one_step_over_does_not(tmp_path: Path) -> None:
    # The same additions as in the guard: spent, plus reserved, plus the estimate.
    limit = 0.003 + 0.003 + 0.003
    exact = make_guard(tmp_path / "exact", max_budget_usd=limit)
    below = make_guard(tmp_path / "below", max_budget_usd=math.nextafter(limit, 0.0))
    for guard in (exact, below):
        guard.record_usage(MODEL, TokenUsage(input_tokens=0, output_tokens=CALL_TOKENS))
        guard.reserve(MODEL, 0, CALL_TOKENS)

    assert exact.reserve(MODEL, 0, CALL_TOKENS).estimated_cost_usd == 0.003
    with pytest.raises(BudgetExceededError, match="total budget cap"):
        below.reserve(MODEL, 0, CALL_TOKENS)
    assert reserved_usd(below) == 0.003
    # A reservation is not spend, and a plain check counts it too.
    assert exact.total_spent() == 0.003
    with pytest.raises(BudgetExceededError, match="total budget cap"):
        exact.check_budget(MODEL, 0, 10)


def test_reserve_keeps_the_caps_of_a_query_and_of_a_call(tmp_path: Path) -> None:
    guard = make_guard(tmp_path, max_cost_per_query_usd=0.002)

    with pytest.raises(BudgetExceededError, match="per-query cap"):
        guard.reserve(MODEL, 0, CALL_TOKENS)
    with pytest.raises(BudgetExceededError, match="per-call cap"):
        guard.reserve(MODEL, 0, CALL_TOKENS, max_cost_per_call_usd=0.0029)
    assert reserved_usd(guard) == 0.0
    guard.reserve(MODEL, 0, CALL_TOKENS, max_cost_per_call_usd=0.003)
    assert reserved_usd(guard) == 0.003


def test_reads_take_the_lock_only_if_the_store_exists(tmp_path: Path) -> None:
    guard = make_guard(tmp_path, lock_timeout_seconds=0.05)
    usage = TokenUsage(input_tokens=0, output_tokens=CALL_TOKENS)
    guard.record_usage(MODEL, usage)
    guard.check_budget(MODEL, 0, CALL_TOKENS)
    guard.budget_summary()
    assert list(guard.ledger_path.parent.iterdir()) == [guard.ledger_path]

    reservation = guard.reserve(MODEL, 0, CALL_TOKENS)
    store = ReservationStore(guard.ledger_path).path()
    with closing(sqlite3.connect(store, isolation_level=None)) as holder:
        holder.execute("BEGIN EXCLUSIVE")
        for blocked in (
            guard.total_spent,
            guard.budget_summary,
            guard.is_warning,
            lambda: guard.check_budget(MODEL, 0, CALL_TOKENS),
            lambda: guard.reserve(MODEL, 0, CALL_TOKENS),
            lambda: guard.record_usage(MODEL, usage),
            lambda: guard.record_usage(MODEL, usage, reservation_id=reservation.reservation_id),
        ):
            with pytest.raises(CostLedgerError, match="reservation store"):
                blocked()
    assert guard.total_spent() == 0.003
    assert reserved_usd(guard) == 0.003


def test_a_corrupt_store_or_ledger_reserves_nothing(tmp_path: Path) -> None:
    guard = make_guard(tmp_path)
    store = ReservationStore(guard.ledger_path).path()
    store.parent.mkdir()
    store.write_bytes(b"garbage" * 1000)
    with pytest.raises(CostLedgerError, match="reservation store"):
        guard.reserve(MODEL, 0, CALL_TOKENS)

    store.unlink()
    guard.ledger_path.write_text("{bad\n", encoding="utf-8")
    with pytest.raises(CostLedgerError, match="repair"):
        guard.reserve(MODEL, 0, CALL_TOKENS)
    assert reserved_usd(guard) == 0.0


def test_record_usage_replaces_the_reservation_with_the_ledger_entry(tmp_path: Path) -> None:
    guard = make_guard(tmp_path)
    settled = guard.reserve(MODEL, 0, CALL_TOKENS)
    released = guard.reserve(MODEL, 0, CALL_TOKENS)

    cost, spent = guard.record_usage(
        MODEL,
        TokenUsage(input_tokens=0, output_tokens=2_000),
        reservation_id=settled.reservation_id,
    )
    assert (cost, spent) == (0.001, 0.001)
    assert reserved_usd(guard) == 0.003

    guard.release(released.reservation_id)
    assert reserved_usd(guard) == 0.0
    assert guard.total_spent() == 0.001


def test_a_cost_that_cannot_be_written_stays_reserved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    guard = make_guard(tmp_path)
    reservation = guard.reserve(MODEL, 0, CALL_TOKENS)
    monkeypatch.setattr("rag_system.resilience.cost_guard.os.write", lambda _fd, _data: 0)

    with pytest.raises(CostLedgerError, match="partial write"):
        guard.record_usage(
            MODEL,
            TokenUsage(input_tokens=0, output_tokens=CALL_TOKENS),
            reservation_id=reservation.reservation_id,
        )
    assert reserved_usd(guard) == 0.003


def test_a_failed_removal_is_logged_and_keeps_the_reservation(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    guard = make_guard(tmp_path)
    reservation = guard.reserve(MODEL, 0, CALL_TOKENS)
    store = ReservationStore(guard.ledger_path).path()
    with closing(sqlite3.connect(store)) as connection:
        connection.execute(
            "CREATE TRIGGER keep BEFORE DELETE ON reservations "
            "BEGIN SELECT RAISE(ABORT, 'kept'); END"
        )
        connection.commit()

    cost, spent = guard.record_usage(
        MODEL,
        TokenUsage(input_tokens=0, output_tokens=CALL_TOKENS),
        reservation_id=reservation.reservation_id,
    )
    guard.release(reservation.reservation_id)

    assert (cost, spent) == (0.003, 0.003)
    assert guard.total_spent() == 0.003
    assert reserved_usd(guard) == 0.003
    kept = [record for record in caplog.records if record.msg == "budget.reservation_kept"]
    assert len(kept) == 2
