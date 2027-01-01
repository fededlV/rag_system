"""Parallel first writes, file locks, and paged reads of the evaluation store (S4.4, S7.2-S7.4)."""

import sqlite3
import stat
import subprocess
import sys
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from rag_system.domain.errors import EvaluationStoreError
from rag_system.observability.store import EvaluationStore, Trace
from tests.unit.test_evaluation_store_resume import _KILLED_WRITER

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
