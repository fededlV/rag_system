"""Durable budget reservations, stored in SQLite next to the cost ledger (`ADR-0007`).

Its exclusive transaction is also the lock of the ledger, across threads and processes.

A `close()` on any descriptor of a SQLite file drops the POSIX locks that the process holds on
it. So this module never opens the store outside SQLite, and creates it under another name.
"""

from __future__ import annotations

import math
import os
import sqlite3
import tempfile
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from rag_system.domain.errors import CostLedgerError

LOCK_TIMEOUT_SECONDS = 5.0
_SUFFIX = ".reservations.sqlite3"
_SCHEMA = """
CREATE TABLE reservations (
    reservation_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    model TEXT NOT NULL,
    estimated_cost_usd REAL NOT NULL
)
"""


@dataclass(frozen=True)
class StoredReservation:
    """A reservation whose call was not settled."""

    reservation_id: str
    model: str
    estimated_cost_usd: float


class ReservationSection:
    """An exclusive section. Every method that writes ends it: call one of them, and last."""

    def __init__(self, connection: sqlite3.Connection, path: Path) -> None:
        self._connection = connection
        self._path = path
        with _failing_closed(path):
            rows = connection.execute("SELECT estimated_cost_usd FROM reservations").fetchall()
        self.reserved_call_count = len(rows)
        self.reserved_usd = 0.0
        for (estimate,) in rows:
            if not isinstance(estimate, float) or not math.isfinite(estimate) or estimate < 0.0:
                raise CostLedgerError(f"{path}: reservation store has an invalid estimate")
            self.reserved_usd += estimate

    def add(self, *, model: str, estimated_cost_usd: float) -> str:
        """Commit a reservation and return its ID, which is never reused."""
        reservation_id = uuid4().hex
        created_at = datetime.now(UTC).isoformat(timespec="microseconds")
        with _failing_closed(self._path):
            self._connection.execute(
                "INSERT INTO reservations VALUES (?, ?, ?, ?)",
                (reservation_id, created_at, model, estimated_cost_usd),
            )
            self._connection.execute("COMMIT")
        return reservation_id

    def check_writable(self) -> None:
        """Insert a reservation and roll it back, or fail if the store cannot hold one."""
        with _failing_closed(self._path):
            self._connection.execute(
                "INSERT INTO reservations VALUES (?, ?, ?, ?)", (uuid4().hex, "", "", 0.0)
            )
            self._connection.execute("ROLLBACK")

    def older_than(self, limit: datetime) -> list[StoredReservation]:
        """Return the reservations created before `limit`, or fail if any time is invalid."""
        with _failing_closed(self._path):
            rows = self._connection.execute(
                "SELECT reservation_id, model, estimated_cost_usd, created_at "
                "FROM reservations ORDER BY created_at, reservation_id"
            ).fetchall()
        return [
            StoredReservation(reservation_id, str(model), estimate)
            for reservation_id, model, estimate, created_at in rows
            if self._parse_time(created_at) < limit
        ]

    def _parse_time(self, value: object) -> datetime:
        try:
            created_at = datetime.fromisoformat(str(value))
        except ValueError:
            created_at = None
        if created_at is None or created_at.tzinfo is None:
            raise CostLedgerError(f"{self._path}: reservation store has an invalid time")
        return created_at

    def remove(self, *reservation_ids: str) -> None:
        """Remove all of them or none."""
        with _failing_closed(self._path):
            self._connection.executemany(
                "DELETE FROM reservations WHERE reservation_id = ?",
                [(reservation_id,) for reservation_id in reservation_ids],
            )
            self._connection.execute("COMMIT")


class ReservationStore:
    """Opens the exclusive sections of the reservations that belong to one ledger."""

    def __init__(
        self, ledger_path: Path | str, *, lock_timeout_seconds: float = LOCK_TIMEOUT_SECONDS
    ) -> None:
        self._ledger_path = Path(ledger_path)
        self._lock_timeout_seconds = lock_timeout_seconds

    def path(self) -> Path:
        """Return the path next to the real ledger, so that links to one ledger share it."""
        try:
            ledger = self._ledger_path.resolve()
        except (OSError, RuntimeError) as error:
            raise CostLedgerError(
                f"{self._ledger_path}: cannot resolve ledger path ({type(error).__name__})"
            ) from None
        return ledger.with_name(ledger.name + _SUFFIX)

    @contextmanager
    def exclusive(self, *, create: bool) -> Iterator[ReservationSection | None]:
        """Hold the lock of the ledger, or yield `None` if the store is missing.

        Only `create` creates a missing store. Any failure raises `CostLedgerError`.
        """
        path = self.path()
        with _failing_closed(path):
            missing = not _exists(path)
            if missing and create:
                _create(path)
        if missing and not create:
            yield None
            return
        # SQLite would silently open a read-only file without the exclusive lock.
        if not os.access(path, os.W_OK):
            raise CostLedgerError(f"{path}: reservation store is not writable")
        with _failing_closed(path):
            connection = sqlite3.connect(
                f"{path.as_uri()}?mode=rw",
                uri=True,
                timeout=self._lock_timeout_seconds,
                isolation_level=None,
            )
        # Closing the connection rolls back a section that did not commit.
        with closing(connection):
            with _failing_closed(path):
                connection.execute("BEGIN EXCLUSIVE")
            yield ReservationSection(connection, path)


def _exists(path: Path) -> bool:
    try:
        path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return False
    return True


def _create(path: Path) -> None:
    """Publish a complete, private store in one step. Another creator can win the race."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    os.close(descriptor)
    draft = Path(name)
    try:
        with closing(sqlite3.connect(draft)) as connection:
            connection.execute(_SCHEMA)
            connection.commit()
        try:
            os.link(draft, path)
        except FileExistsError:
            return
    finally:
        draft.unlink()


@contextmanager
def _failing_closed(path: Path) -> Iterator[None]:
    try:
        yield
    except (OSError, sqlite3.Error) as error:
        reason = getattr(error, "sqlite_errorname", type(error).__name__)
        raise CostLedgerError(f"{path}: reservation store is not usable ({reason})") from None
