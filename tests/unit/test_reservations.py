"""Durable budget reservations next to the cost ledger (S5.1, S5.3)."""

import os
import sqlite3
import stat
import subprocess
import sys
import threading
from contextlib import closing
from pathlib import Path

import pytest

from rag_system.domain.errors import CostLedgerError
from rag_system.resilience.reservations import ReservationStore

MODEL = "claude-haiku-5-5"
STORE_NAME = "ledger.jsonl.reservations.sqlite3"
# Exits with 0 if it gets the exclusive lock at once, and with 3 if another process has it.
LOCK_PROBE = """
import sqlite3, sys
connection = sqlite3.connect(sys.argv[1], timeout=0, isolation_level=None)
try:
    connection.execute("BEGIN EXCLUSIVE")
except sqlite3.OperationalError:
    sys.exit(3)
"""


def make_store(tmp_path: Path, *, lock_timeout_seconds: float = 5.0) -> ReservationStore:
    return ReservationStore(tmp_path / "ledger.jsonl", lock_timeout_seconds=lock_timeout_seconds)


def add(store: ReservationStore, estimated_cost_usd: float) -> str:
    with store.exclusive(create=True) as section:
        assert section is not None
        return section.add(model=MODEL, estimated_cost_usd=estimated_cost_usd)


def reserved(store: ReservationStore) -> float:
    with store.exclusive(create=False) as section:
        return 0.0 if section is None else section.reserved_usd


def other_process_gets_lock(path: Path) -> bool:
    probe = subprocess.run(  # noqa: S603
        [sys.executable, "-c", LOCK_PROBE, str(path)], check=False
    )
    assert probe.returncode in (0, 3)
    return probe.returncode == 0


def test_a_read_of_a_missing_store_creates_nothing(tmp_path: Path) -> None:
    store = make_store(tmp_path / "absent")

    with store.exclusive(create=False) as section:
        assert section is None
    assert list(tmp_path.iterdir()) == []


def test_the_first_reservation_creates_a_private_file(tmp_path: Path) -> None:
    store = make_store(tmp_path / "new")
    previous = os.umask(0)
    try:
        reservation_id = add(store, 0.25)
    finally:
        os.umask(previous)

    path = tmp_path / "new" / STORE_NAME
    assert store.path() == path
    assert [entry.name for entry in path.parent.iterdir()] == [STORE_NAME]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    with closing(sqlite3.connect(path)) as connection:
        rows = connection.execute("SELECT * FROM reservations").fetchall()
        columns = [row[1] for row in connection.execute("PRAGMA table_info(reservations)")]
    assert columns == ["reservation_id", "created_at", "model", "estimated_cost_usd"]
    assert len(rows) == 1
    assert (rows[0][0], rows[0][2], rows[0][3]) == (reservation_id, MODEL, 0.25)


def test_reservations_survive_until_they_are_removed(tmp_path: Path) -> None:
    first = add(make_store(tmp_path), 0.25)
    second = add(make_store(tmp_path), 0.5)
    assert first != second
    assert reserved(make_store(tmp_path)) == 0.75

    with make_store(tmp_path).exclusive(create=False) as section:
        assert section is not None
        section.remove(first)
    assert reserved(make_store(tmp_path)) == 0.5


def test_an_error_in_the_section_releases_the_lock(tmp_path: Path) -> None:
    store = make_store(tmp_path, lock_timeout_seconds=0.05)
    add(store, 0.25)

    with pytest.raises(RuntimeError, match="boom"), store.exclusive(create=False):
        raise RuntimeError("boom")
    assert reserved(store) == 0.25


def test_a_symbolic_link_to_the_ledger_shares_the_store(tmp_path: Path) -> None:
    link = tmp_path / "checkout" / "linked.jsonl"
    link.parent.mkdir()
    link.symlink_to(tmp_path / "ledger.jsonl")

    add(ReservationStore(link), 0.25)

    assert reserved(make_store(tmp_path)) == 0.25
    assert list(link.parent.iterdir()) == [link]


def test_a_loop_of_symbolic_links_fails_closed(tmp_path: Path) -> None:
    ledger = tmp_path / "ledger.jsonl"
    ledger.symlink_to(ledger)

    with pytest.raises(CostLedgerError), make_store(tmp_path).exclusive(create=True):
        pass


@pytest.mark.parametrize("create", [True, False])
@pytest.mark.parametrize("content", [b"", b"garbage", b"garbage" * 1000])
def test_a_corrupt_store_fails_closed_and_is_kept(
    tmp_path: Path, content: bytes, create: bool
) -> None:
    path = tmp_path / STORE_NAME
    path.write_bytes(content)

    with (
        pytest.raises(CostLedgerError, match="reservation store"),
        make_store(tmp_path).exclusive(create=create),
    ):
        pass
    assert path.read_bytes() == content


@pytest.mark.parametrize("estimate", ["'text'", "-0.5", "9e999", "NULL"])
def test_an_invalid_estimate_fails_closed(tmp_path: Path, estimate: str) -> None:
    path = tmp_path / STORE_NAME
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("CREATE TABLE reservations (estimated_cost_usd)")
        connection.execute(f"INSERT INTO reservations VALUES ({estimate})")  # noqa: S608
        connection.commit()

    with pytest.raises(CostLedgerError, match="reservation store"):
        reserved(make_store(tmp_path))


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file modes")
@pytest.mark.parametrize("create", [True, False])
def test_a_read_only_store_fails_closed(tmp_path: Path, create: bool) -> None:
    store = make_store(tmp_path)
    add(store, 0.25)
    store.path().chmod(0o400)

    with (
        pytest.raises(CostLedgerError, match="not writable"),
        store.exclusive(create=create),
    ):
        pass


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file modes")
def test_a_directory_that_is_not_writable_fails_closed(tmp_path: Path) -> None:
    tmp_path.chmod(0o500)
    try:
        with pytest.raises(CostLedgerError, match="reservation store"):
            add(make_store(tmp_path), 0.25)
    finally:
        tmp_path.chmod(0o700)


@pytest.mark.parametrize("create", [True, False])
def test_a_locked_store_fails_after_the_timeout(tmp_path: Path, create: bool) -> None:
    store = make_store(tmp_path, lock_timeout_seconds=0.05)
    add(store, 0.25)

    with closing(sqlite3.connect(store.path(), isolation_level=None)) as holder:
        holder.execute("BEGIN EXCLUSIVE")
        with (
            pytest.raises(CostLedgerError, match="SQLITE_BUSY"),
            store.exclusive(create=create),
        ):
            pass
    assert reserved(store) == 0.25


def test_an_opening_in_another_thread_keeps_the_lock_of_the_process(tmp_path: Path) -> None:
    # Closing any descriptor of the file would drop the POSIX locks of the whole process.
    errors: list[CostLedgerError] = []

    def open_again() -> None:
        try:
            add(make_store(tmp_path, lock_timeout_seconds=0.05), 0.5)
        except CostLedgerError as error:
            errors.append(error)

    store = make_store(tmp_path)
    with store.exclusive(create=True):
        thread = threading.Thread(target=open_again)
        thread.start()
        thread.join()
        assert len(errors) == 1
        assert not other_process_gets_lock(store.path())
    assert other_process_gets_lock(store.path())


def test_parallel_first_reservations_lose_none(tmp_path: Path) -> None:
    barrier = threading.Barrier(8)

    def first() -> None:
        store = make_store(tmp_path)
        barrier.wait()
        add(store, 0.25)

    threads = [threading.Thread(target=first) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert reserved(make_store(tmp_path)) == 2.0
    assert [entry.name for entry in tmp_path.iterdir()] == [STORE_NAME]


def test_a_write_check_changes_nothing(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    add(store, 0.25)

    with store.exclusive(create=False) as section:
        assert section is not None
        section.check_writable()

    assert reserved(store) == 0.25
    assert [entry.name for entry in tmp_path.iterdir()] == [STORE_NAME]


def test_a_store_that_cannot_hold_a_reservation_fails_the_write_check(tmp_path: Path) -> None:
    with closing(sqlite3.connect(tmp_path / STORE_NAME)) as connection:
        connection.execute("CREATE TABLE reservations (estimated_cost_usd REAL)")

    with make_store(tmp_path).exclusive(create=False) as section:
        assert section is not None
        with pytest.raises(CostLedgerError, match="reservation store"):
            section.check_writable()
