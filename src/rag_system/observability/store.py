"""SQLite store of evaluation runs and request traces (`ADR-0006`).

It holds identifiers, numbers, and static codes. It must never receive a question, an answer,
corpus text, a query hash, or a document name, because those can reveal confidential data.
"""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from rag_system.domain.errors import EvaluationStoreError

SCHEMA_VERSION = 1

type RunStatus = Literal[
    "running", "completed", "completed_with_errors", "stopped_budget", "failed"
]

_SCHEMA = """
CREATE TABLE runs (
    run_id TEXT PRIMARY KEY,
    started_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN (
        'running', 'completed', 'completed_with_errors', 'stopped_budget', 'failed'
    )),
    identity TEXT NOT NULL,
    git_commit TEXT,
    git_dirty INTEGER NOT NULL
);
CREATE TABLE paid_calls (
    call_id INTEGER PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs (run_id),
    kind TEXT NOT NULL CHECK (kind IN ('generation', 'judge')),
    model TEXT NOT NULL,
    case_id TEXT NOT NULL,
    role TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('reserved', 'settled')),
    cost_usd REAL NOT NULL,
    estimated INTEGER NOT NULL,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX paid_calls_by_run ON paid_calls (run_id);
CREATE TABLE case_results (
    run_id TEXT NOT NULL REFERENCES runs (run_id),
    case_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    language TEXT NOT NULL,
    role TEXT NOT NULL,
    category TEXT NOT NULL,
    expected_behavior TEXT NOT NULL,
    error_type TEXT,
    abstained INTEGER,
    degraded INTEGER NOT NULL,
    supplied_count INTEGER NOT NULL,
    unauthorized_count INTEGER NOT NULL,
    citation_count INTEGER NOT NULL,
    valid_citation_count INTEGER NOT NULL,
    rejected_citation_count INTEGER NOT NULL,
    recall REAL,
    precision REAL,
    hit_rate REAL,
    mrr REAL,
    ndcg REAL,
    retrieval_ms REAL,
    generation_ms REAL,
    generation_cost_usd REAL NOT NULL,
    input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    cache_write_tokens INTEGER NOT NULL,
    cache_read_tokens INTEGER NOT NULL,
    PRIMARY KEY (run_id, case_id)
);
CREATE TABLE judge_scores (
    run_id TEXT NOT NULL,
    case_id TEXT NOT NULL,
    judge_model TEXT NOT NULL,
    metric TEXT NOT NULL,
    score REAL,
    error_type TEXT,
    source TEXT NOT NULL CHECK (source IN ('judge', 'deterministic')),
    PRIMARY KEY (run_id, case_id, judge_model, metric),
    FOREIGN KEY (run_id, case_id) REFERENCES case_results (run_id, case_id) ON DELETE CASCADE
);
CREATE TABLE traces (
    trace_id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    role TEXT NOT NULL,
    language TEXT NOT NULL,
    model TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    error_type TEXT,
    abstained INTEGER,
    degraded INTEGER,
    cached INTEGER,
    retrieved_count INTEGER,
    citation_count INTEGER,
    input_tokens INTEGER,
    output_tokens INTEGER,
    cache_write_tokens INTEGER,
    cache_read_tokens INTEGER,
    cost_usd REAL,
    retrieval_ms REAL,
    generation_ms REAL
);
CREATE INDEX traces_by_time ON traces (created_at);
"""


@dataclass(frozen=True)
class RunIdentity:
    """Everything that must be equal to resume a run or to compare two runs."""

    system: str
    split: str
    case_selection: str
    case_ids_sha256: str
    judge: str
    generation_model: str
    generation_max_output_tokens: int
    routine_judge_model: str | None
    final_judge_model: str | None
    judge_max_output_tokens: int
    judge_effort: str
    judge_steps_sha256: str
    prompt_version: str
    prompt_sha256: str
    dataset_sha256: str
    corpus_sha256: str
    index_state_hash: str | None
    retrieval_settings: str | None
    role_prefix_tokens: str | None
    pricing_sha256: str
    deepeval_version: str | None

    def differences(self, other: RunIdentity) -> tuple[str, ...]:
        """Return the names of the fields that differ, without their values."""
        mine, theirs = asdict(self), asdict(other)
        return tuple(name for name in mine if mine[name] != theirs[name])


@dataclass(frozen=True)
class StoredRun:
    """A run with the data that is not part of its identity."""

    run_id: str
    started_at: str
    status: RunStatus
    identity: RunIdentity
    git_commit: str | None
    git_dirty: bool


class EvaluationStore:
    """Creates the database on the first write, and never changes a file it does not own."""

    def __init__(self, path: Path | str) -> None:
        self._path = Path(path)

    @property
    def path(self) -> Path:
        return self._path

    def exists(self) -> bool:
        return self._path.exists()

    def prepare(self) -> None:
        """Create or check the database, and verify that it can be written."""
        with self._write() as connection:
            connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def create_run(
        self, run_id: str, identity: RunIdentity, *, git_commit: str | None, git_dirty: bool
    ) -> None:
        with self._write() as connection:
            connection.execute(
                "INSERT INTO runs (run_id, started_at, status, identity, git_commit, git_dirty)"
                " VALUES (?, ?, 'running', ?, ?, ?)",
                (run_id, _now(), json.dumps(asdict(identity)), git_commit, git_dirty),
            )

    def set_status(self, run_id: str, status: RunStatus) -> None:
        with self._write() as connection:
            connection.execute("UPDATE runs SET status = ? WHERE run_id = ?", (status, run_id))

    def get_run(self, run_id: str) -> StoredRun | None:
        with self._read() as connection:
            row = connection.execute(
                "SELECT run_id, started_at, status, identity, git_commit, git_dirty"
                " FROM runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
        if row is None:
            return None
        try:
            identity = RunIdentity(**json.loads(row[3]))
        except (TypeError, ValueError):
            raise EvaluationStoreError(f"{self._path}: a stored run cannot be read") from None
        return StoredRun(row[0], row[1], row[2], identity, row[4], bool(row[5]))

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        """Open one transaction, creating the database if the file is missing or empty."""
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            os.close(os.open(self._path, os.O_CREAT | os.O_RDWR, 0o600))
            empty = self._check_owner()
            self._path.chmod(0o600)
            with closing(sqlite3.connect(self._path)) as connection:
                connection.execute("PRAGMA foreign_keys = ON")
                if empty:
                    connection.executescript(
                        f"BEGIN; {_SCHEMA} PRAGMA user_version = {SCHEMA_VERSION}; COMMIT;"
                    )
                with connection:
                    yield connection
        except (sqlite3.Error, OSError) as error:
            raise self._failure(error) from None

    @contextmanager
    def _read(self) -> Iterator[sqlite3.Connection]:
        try:
            if self._check_owner():
                raise EvaluationStoreError(f"{self._path}: the store is empty")
            with closing(self._open_read_only()) as connection:
                yield connection
        except (sqlite3.Error, OSError) as error:
            raise self._failure(error) from None

    def _check_owner(self) -> bool:
        """Return whether the database is empty, or fail if it belongs to something else."""
        with closing(self._open_read_only()) as connection:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            objects = connection.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]
        if version == 0 and objects == 0:
            return True
        if version != SCHEMA_VERSION:
            raise EvaluationStoreError(
                f"{self._path}: not an evaluation store with schema version {SCHEMA_VERSION}"
            )
        return False

    def _open_read_only(self) -> sqlite3.Connection:
        return sqlite3.connect(f"{self._path.resolve().as_uri()}?mode=ro", uri=True)

    def _failure(self, error: Exception) -> EvaluationStoreError:
        return EvaluationStoreError(
            f"{self._path}: cannot use the evaluation store ({type(error).__name__})"
        )


def _now() -> str:
    return datetime.now(UTC).isoformat()
