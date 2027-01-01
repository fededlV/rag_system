"""Parallel first writes, file locks, and paged reads of the evaluation store (S4.4, S7.2-S7.4)."""

import dataclasses
import sqlite3
import stat
import subprocess
import sys
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from rag_system.domain.errors import EvaluationStoreError
from rag_system.evaluation.comparison import find_run
from rag_system.observability.store import (
    EvaluationStore,
    RunStatus,
    StoredTrace,
    Trace,
    TraceFilters,
)
from tests.unit.test_evaluation_store import IDENTITY
from tests.unit.test_evaluation_store_resume import _KILLED_WRITER, RESULT, SCORES

WRITERS = 8
TRACE = Trace(role="viewer", language="es", model="haiku", prompt_version="v1")
_CONNECT: Any = sqlite3.connect


def user_version(path: Path) -> int:
    with closing(_CONNECT(path)) as connection:
        return int(connection.execute("PRAGMA user_version").fetchone()[0])


@pytest.mark.parametrize("attempt", range(5))
def test_parallel_first_writes_lose_no_trace(tmp_path: Path, attempt: int) -> None:
    path = tmp_path / "data" / "eval.sqlite3"
    barrier = threading.Barrier(WRITERS)

    def write(_: int) -> None:
        barrier.wait()
        EvaluationStore(path).save_trace(TRACE)

    with ThreadPoolExecutor(WRITERS) as pool:
        list(pool.map(write, range(WRITERS)))

    assert EvaluationStore(path).traces() == (TRACE,) * WRITERS
    assert user_version(path) == 1
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert [item.name for item in path.parent.iterdir()] == [path.name]


def intercept(monkeypatch: pytest.MonkeyPatch, statement: str, action: Callable[[], None]) -> None:
    """Run `action` once, just before the store executes `statement`."""
    pending = [action]

    class Connection(sqlite3.Connection):
        def execute(self, sql: str, *parameters: Any) -> sqlite3.Cursor:
            if sql == statement and pending:
                pending.pop()()
            return super().execute(sql, *parameters)

    def connect(*args: Any, **options: Any) -> Any:
        return _CONNECT(*args, **{"factory": Connection, **options})

    monkeypatch.setattr(sqlite3, "connect", connect)


@pytest.mark.parametrize(
    "statement", ["PRAGMA user_version", "SELECT name, sql FROM sqlite_master"]
)
def test_schema_committed_during_the_ownership_check_is_not_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, statement: str
) -> None:
    template = EvaluationStore(tmp_path / "template.sqlite3")
    template.save_trace(TRACE)
    with closing(_CONNECT(template.path)) as connection:
        script = "\n".join(connection.iterdump())
    script = script.replace(
        "COMMIT;", "PRAGMA application_id = 0x52414745; PRAGMA user_version = 1; COMMIT;"
    )
    store = EvaluationStore(tmp_path / "eval.sqlite3")

    def create() -> None:
        with closing(_CONNECT(store.path)) as connection:
            connection.executescript(script)

    writer = threading.Thread(target=create)

    def commit_in_the_middle() -> None:
        # The commit ends now, or waits until the check releases its read lock.
        writer.start()
        writer.join(0.3)

    intercept(monkeypatch, statement, commit_in_the_middle)
    store.save_trace(TRACE)
    writer.join()

    assert store.traces() == (TRACE, TRACE)


def test_foreign_schema_committed_after_the_first_check_is_not_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = EvaluationStore(tmp_path / "eval.sqlite3")

    def create() -> None:
        with closing(_CONNECT(store.path)) as connection:
            connection.execute("CREATE TABLE other (value TEXT)")

    intercept(monkeypatch, "PRAGMA foreign_keys = ON", create)
    with pytest.raises(EvaluationStoreError, match="not an evaluation store"):
        store.save_trace(TRACE)

    with closing(_CONNECT(store.path)) as connection:
        assert connection.execute("SELECT name FROM sqlite_master").fetchall() == [("other",)]


_TAKE_LOCK = """
import sqlite3, sys
connection = sqlite3.connect(sys.argv[1], timeout=0, isolation_level=None)
try:
    connection.execute("BEGIN IMMEDIATE")
except sqlite3.OperationalError as error:
    sys.exit(0 if "locked" in str(error) else 2)
sys.exit(1)
"""


@pytest.mark.parametrize("operation", ["read", "write"])
def test_using_the_store_keeps_the_locks_of_another_thread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    store = EvaluationStore(tmp_path / "eval.sqlite3")
    store.save_trace(TRACE)

    def use_store() -> None:
        if operation == "read":
            assert store.traces() == (TRACE,)
            return
        with pytest.raises(EvaluationStoreError):
            store.save_trace(TRACE)

    with closing(_CONNECT(store.path, isolation_level=None)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("UPDATE traces SET role = 'hr'")
        assert store.path.with_name(f"{store.path.name}-journal").exists()
        monkeypatch.setattr(
            sqlite3, "connect", lambda *args, **options: _CONNECT(*args, timeout=0.05, **options)
        )
        thread = threading.Thread(target=use_store)
        thread.start()
        thread.join()

        second = subprocess.run(  # noqa: S603 - a fixed command
            [sys.executable, "-c", _TAKE_LOCK, str(store.path)], check=False
        )
        assert second.returncode == 0
        connection.execute("ROLLBACK")


def test_commit_killed_before_the_file_grew_is_rolled_back(tmp_path: Path) -> None:
    store = EvaluationStore(tmp_path / "eval.sqlite3")
    store.save_trace(TRACE)
    subprocess.run(  # noqa: S603 - a fixed command
        [sys.executable, "-c", _KILLED_WRITER, str(store.path)], check=False
    )
    # The first page already counts pages that were never written.
    with store.path.open("r+b") as file:
        file.seek(28)
        file.write((999_999).to_bytes(4, "big"))

    assert store.traces() == (TRACE,)


@pytest.fixture
def traces(tmp_path: Path) -> EvaluationStore:
    """Five traces with the IDs 1 to 5."""
    store = EvaluationStore(tmp_path / "eval.sqlite3")
    for changes in (
        {"abstained": False, "cached": True},
        {"role": "hr", "abstained": True},
        {"language": "en", "error_type": "GenerationError"},
        {"model": "sonnet", "abstained": False},
        {"role": "hr", "language": "en", "abstained": False, "degraded": True},
    ):
        store.save_trace(dataclasses.replace(TRACE, **changes))
    return store


def ids(traces: tuple[StoredTrace, ...]) -> list[int]:
    return [trace.trace_id for trace in traces]


def test_trace_pages_have_no_gaps_or_duplicates_when_rows_are_added(
    traces: EvaluationStore,
) -> None:
    first = traces.trace_page(limit=2)
    traces.save_trace(TRACE)
    second = traces.trace_page(limit=2, before=first.next_before)
    third = traces.trace_page(limit=2, before=second.next_before)

    assert [ids(page.items) for page in (first, second, third)] == [[5, 4], [3, 2], [1]]
    assert third.next_before is None
    assert ids(traces.trace_page(limit=1).items) == [6]


def test_a_full_last_page_has_no_next_page(traces: EvaluationStore) -> None:
    assert traces.trace_page(limit=5).next_before is None
    assert traces.trace_page(limit=4).next_before == 2


def test_a_stored_trace_has_its_id_time_and_values(traces: EvaluationStore) -> None:
    oldest = traces.trace_page(limit=5).items[-1]

    assert oldest.trace_id == 1
    assert datetime.fromisoformat(oldest.created_at).tzinfo is not None
    assert oldest.trace == dataclasses.replace(TRACE, abstained=False, cached=True)
    assert oldest.trace.cached is True


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        (TraceFilters(), [5, 4, 3, 2, 1]),
        (TraceFilters(role="hr"), [5, 2]),
        (TraceFilters(language="en"), [5, 3]),
        (TraceFilters(model="sonnet"), [4]),
        (TraceFilters(model="sonn%"), []),
        (TraceFilters(model="SONNET"), []),
        (TraceFilters(model="' OR 1=1 --"), []),
        # A failed request has no `abstained`, so neither value selects it.
        (TraceFilters(abstained=True), [2]),
        (TraceFilters(abstained=False), [5, 4, 1]),
        (TraceFilters(failed=True), [3]),
        (TraceFilters(failed=False), [5, 4, 2, 1]),
        (TraceFilters(role="hr", language="en", abstained=False, failed=False), [5]),
    ],
)
def test_each_filter_selects_exact_values(
    traces: EvaluationStore, filters: TraceFilters, expected: list[int]
) -> None:
    assert ids(traces.trace_page(limit=5, filters=filters).items) == expected


def test_a_filter_applies_before_the_limit(traces: EvaluationStore) -> None:
    filters = TraceFilters(role="hr")

    first = traces.trace_page(limit=1, filters=filters)
    second = traces.trace_page(limit=1, before=first.next_before, filters=filters)

    assert (ids(first.items), ids(second.items), second.next_before) == ([5], [2], None)


def add_runs(store: EvaluationStore, **times: str) -> None:
    for run_id in times:
        store.create_run(run_id, IDENTITY, git_commit=None, git_dirty=False)
    with closing(_CONNECT(store.path)) as connection, connection:
        connection.executemany(
            "UPDATE runs SET started_at = ? WHERE run_id = ?",
            [(f"2027-01-0{day}T00:00:00+00:00", run_id) for run_id, day in times.items()],
        )


def test_run_pages_order_equal_times_by_id_and_accept_new_runs(tmp_path: Path) -> None:
    store = EvaluationStore(tmp_path / "eval.sqlite3")
    add_runs(store, b="2", z="1", c="2", a="2")

    first = store.run_page(limit=2)
    add_runs(store, new="3")
    second = store.run_page(limit=2, before=first.next_before)

    assert [[run.run_id for run in page.items] for page in (first, second)] == [
        ["c", "b"],
        ["a", "z"],
    ]
    assert first.next_before == ("2027-01-02T00:00:00+00:00", "b")
    assert second.next_before is None
    newest = store.run_page(limit=1).items[0]
    assert (newest, newest.identity) == (store.get_run("new"), IDENTITY)


@pytest.mark.parametrize("limit", [0, -1])
def test_a_page_needs_a_positive_limit(tmp_path: Path, limit: int) -> None:
    store = EvaluationStore(tmp_path / "eval.sqlite3")

    with pytest.raises(ValueError, match="limit"):
        store.trace_page(limit=limit)
    with pytest.raises(ValueError, match="limit"):
        store.run_page(limit=limit)


@pytest.mark.parametrize("state", ["missing", "being created"])
def test_a_store_without_data_has_empty_pages(tmp_path: Path, state: str) -> None:
    store = EvaluationStore(tmp_path / "data" / "eval.sqlite3")
    if state == "being created":
        store.path.parent.mkdir()
        store.path.touch()

    assert (store.trace_page(limit=1).items, store.trace_page(limit=1).next_before) == ((), None)
    assert (store.run_page(limit=1).items, store.run_page(limit=1).next_before) == ((), None)
    assert find_run(store, "run") is None

    assert store.exists() is (state == "being created")
    assert store.path.parent.exists() is (state == "being created")


def test_a_foreign_file_is_an_error_and_not_an_empty_page(tmp_path: Path) -> None:
    store = EvaluationStore(tmp_path / "eval.sqlite3")
    store.path.write_bytes(b"plain text, long enough to be read as a header" * 40)

    for read in (store.trace_page, store.run_page):
        with pytest.raises(EvaluationStoreError):
            read(limit=1)
    with pytest.raises(EvaluationStoreError):
        find_run(store, "run")


@pytest.mark.parametrize(
    ("status", "finished"),
    [
        ("running", False),
        ("stopped_budget", False),
        ("failed", False),
        ("completed", True),
        ("completed_with_errors", True),
    ],
)
def test_a_run_is_found_in_every_state(
    store: EvaluationStore, status: RunStatus, finished: bool
) -> None:
    store.save_case("run", RESULT, SCORES)
    store.set_status("run", status)

    data = find_run(store, "run")

    assert data is not None
    assert (data.run.status, data.finished) == (status, finished)
    assert (data.cases, data.scores, data.calls) == ((RESULT,), SCORES, ())
    assert find_run(store, "missing") is None
