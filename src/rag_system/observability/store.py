"""SQLite store of evaluation runs and request traces (`ADR-0006`).

It holds identifiers, numbers, and static codes. It must never receive a question, an answer,
corpus text, a query hash, or a document name, because those can reveal confidential data.
"""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from rag_system.domain.errors import EvaluationStoreError
from rag_system.domain.models import TokenUsage

SCHEMA_VERSION = 1
# "RAGE". A version number is common, so it does not identify the files of this project.
APPLICATION_ID = 0x52414745
# The header of a SQLite file, and the places of both numbers in it.
_HEADER_BYTES = 100
_VERSION_FIELD = slice(60, 64)
_APPLICATION_FIELD = slice(68, 72)

type CallKind = Literal["generation", "judge"]
type ScoreSource = Literal["judge", "deterministic"]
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


@dataclass(frozen=True)
class PaidCall:
    """A request to the Messages API. Its cost is an estimate until it is settled."""

    kind: str
    model: str
    case_id: str
    role: str
    status: str
    cost_usd: float
    estimated: bool
    input_tokens: int
    output_tokens: int
    cache_write_tokens: int
    cache_read_tokens: int


@dataclass(frozen=True)
class CaseResult:
    """The measurements of one case. `error_type` is set when the generation failed."""

    case_id: str
    position: int
    language: str
    role: str
    category: str
    expected_behavior: str
    error_type: str | None = None
    abstained: bool | None = None
    degraded: bool = False
    supplied_count: int = 0
    unauthorized_count: int = 0
    citation_count: int = 0
    valid_citation_count: int = 0
    rejected_citation_count: int = 0
    recall: float | None = None
    precision: float | None = None
    hit_rate: float | None = None
    mrr: float | None = None
    ndcg: float | None = None
    retrieval_ms: float | None = None
    generation_ms: float | None = None
    generation_cost_usd: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0


@dataclass(frozen=True)
class JudgeScore:
    """One metric of one case. A failed metric has an `error_type` instead of a score."""

    case_id: str
    judge_model: str
    metric: str
    score: float | None
    error_type: str | None = None
    source: ScoreSource = "judge"


@dataclass(frozen=True)
class Trace:
    """One request of `rag ask`. A value that does not exist is `None`, and never zero."""

    role: str
    language: str
    model: str
    prompt_version: str
    error_type: str | None = None
    abstained: bool | None = None
    degraded: bool | None = None
    cached: bool | None = None
    retrieved_count: int | None = None
    citation_count: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_write_tokens: int | None = None
    cache_read_tokens: int | None = None
    cost_usd: float | None = None
    retrieval_ms: float | None = None
    generation_ms: float | None = None


class EvaluationStore:
    """Creates the database on the first write, and never changes a file it does not own."""

    def __init__(self, path: Path | str) -> None:
        self._path = Path(path)

    @property
    def path(self) -> Path:
        return self._path

    def exists(self) -> bool:
        try:
            return self._path.exists()
        except OSError as error:
            raise self._failure(error) from None

    def prepare(self) -> None:
        """Create or check the database, and verify that it can be written."""
        with self._write() as connection:
            connection.execute(f"PRAGMA application_id = {APPLICATION_ID}")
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
            updated = connection.execute(
                "UPDATE runs SET status = ? WHERE run_id = ?", (status, run_id)
            )
            if updated.rowcount != 1:
                raise EvaluationStoreError(f"{self._path}: unknown run")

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

    def reserve_call(
        self, run_id: str, *, kind: CallKind, model: str, case_id: str, role: str, cost_usd: float
    ) -> int:
        """Record the estimated cost of a call before it is sent, and return its ID."""
        with self._write() as connection:
            cursor = connection.execute(
                "INSERT INTO paid_calls (run_id, kind, model, case_id, role, status, cost_usd,"
                " estimated) VALUES (?, ?, ?, ?, ?, 'reserved', ?, 1)",
                (run_id, kind, model, case_id, role, cost_usd),
            )
            assert cursor.lastrowid is not None
            return cursor.lastrowid

    def settle_call(
        self, call_id: int, *, usage: TokenUsage, cost_usd: float, estimated: bool
    ) -> None:
        """Replace the estimate of a call with the cost that is in the ledger."""
        with self._write() as connection:
            updated = connection.execute(
                "UPDATE paid_calls SET status = 'settled', cost_usd = ?, estimated = ?,"
                " input_tokens = ?, output_tokens = ?, cache_write_tokens = ?,"
                " cache_read_tokens = ? WHERE call_id = ?",
                (
                    cost_usd,
                    estimated,
                    usage.input_tokens,
                    usage.output_tokens,
                    usage.cache_creation_input_tokens,
                    usage.cache_read_input_tokens,
                    call_id,
                ),
            )
            if updated.rowcount != 1:
                raise EvaluationStoreError(f"{self._path}: unknown call")

    def run_spent(self, run_id: str) -> float:
        """Return the cost of every call of the run, with the reserved ones at their estimate."""
        with self._read() as connection:
            row = connection.execute(
                "SELECT coalesce(sum(cost_usd), 0.0) FROM paid_calls WHERE run_id = ?", (run_id,)
            ).fetchone()
        return float(row[0])

    def paid_calls(self, run_id: str) -> tuple[PaidCall, ...]:
        with self._read() as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                "SELECT kind, model, case_id, role, status, cost_usd, estimated, input_tokens,"
                " output_tokens, cache_write_tokens, cache_read_tokens"
                " FROM paid_calls WHERE run_id = ? ORDER BY call_id",
                (run_id,),
            ).fetchall()
        return tuple(PaidCall(**{**row, "estimated": bool(row["estimated"])}) for row in rows)

    def save_case(self, run_id: str, result: CaseResult, scores: Sequence[JudgeScore]) -> None:
        """Store a finished case and its scores together, replacing an earlier attempt."""
        with self._write() as connection:
            connection.execute(
                "DELETE FROM case_results WHERE run_id = ? AND case_id = ?",
                (run_id, result.case_id),
            )
            connection.execute(
                "INSERT INTO case_results VALUES (:run_id, :case_id, :position, :language, :role,"
                " :category, :expected_behavior, :error_type, :abstained, :degraded,"
                " :supplied_count, :unauthorized_count, :citation_count, :valid_citation_count,"
                " :rejected_citation_count, :recall, :precision, :hit_rate, :mrr, :ndcg,"
                " :retrieval_ms, :generation_ms, :generation_cost_usd, :input_tokens,"
                " :output_tokens, :cache_write_tokens, :cache_read_tokens)",
                {"run_id": run_id, **asdict(result)},
            )
            connection.executemany(
                "INSERT INTO judge_scores VALUES (:run_id, :case_id, :judge_model, :metric,"
                " :score, :error_type, :source)",
                [{"run_id": run_id, **asdict(score)} for score in scores],
            )

    def case_results(self, run_id: str) -> tuple[CaseResult, ...]:
        """Return the stored cases of the run in the order of its case selection."""
        with self._read() as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                "SELECT * FROM case_results WHERE run_id = ? ORDER BY position", (run_id,)
            ).fetchall()
        results = []
        for row in rows:
            values = dict(row)
            del values["run_id"]
            values["degraded"] = bool(values["degraded"])
            if values["abstained"] is not None:
                values["abstained"] = bool(values["abstained"])
            results.append(CaseResult(**values))
        return tuple(results)

    def judge_scores(self, run_id: str) -> tuple[JudgeScore, ...]:
        with self._read() as connection:
            rows = connection.execute(
                "SELECT case_id, judge_model, metric, score, error_type, source FROM judge_scores"
                " WHERE run_id = ? ORDER BY case_id, judge_model, metric",
                (run_id,),
            ).fetchall()
        return tuple(JudgeScore(*row) for row in rows)

    def save_trace(self, trace: Trace) -> None:
        with self._write() as connection:
            connection.execute(
                "INSERT INTO traces VALUES (NULL, :created_at, :role, :language, :model,"
                " :prompt_version, :error_type, :abstained, :degraded, :cached,"
                " :retrieved_count, :citation_count, :input_tokens, :output_tokens,"
                " :cache_write_tokens, :cache_read_tokens, :cost_usd, :retrieval_ms,"
                " :generation_ms)",
                {"created_at": _now(), **asdict(trace)},
            )

    def traces(self, *, since: datetime | None = None) -> tuple[Trace, ...]:
        """Return the traces from `since`, an aware time, or all of them."""
        start = "" if since is None else since.astimezone(UTC).isoformat()
        with self._read() as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                "SELECT * FROM traces WHERE created_at >= ? ORDER BY trace_id", (start,)
            ).fetchall()
        traces = []
        for row in rows:
            values = dict(row)
            del values["trace_id"], values["created_at"]
            for name in ("abstained", "degraded", "cached"):
                if values[name] is not None:
                    values[name] = bool(values[name])
            traces.append(Trace(**values))
        return tuple(traces)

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
                        f"BEGIN; {_SCHEMA} PRAGMA application_id = {APPLICATION_ID};"
                        f" PRAGMA user_version = {SCHEMA_VERSION}; COMMIT;"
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
        self._recover()
        with closing(self._open_read_only()) as connection:
            application = connection.execute("PRAGMA application_id").fetchone()[0]
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            objects = _schema_of(connection)
        if application == 0 and version == 0 and not objects:
            return True
        # The first stores have no application ID. `prepare` adds it if the schema is exact.
        owned = application == APPLICATION_ID or (application == 0 and objects == _own_schema())
        if not owned or version != SCHEMA_VERSION:
            raise EvaluationStoreError(
                f"{self._path}: not an evaluation store with schema version {SCHEMA_VERSION}"
            )
        return False

    def _recover(self) -> None:
        """Roll back the transaction of a killed process, which needs a writable connection.

        The header is read as bytes, so that the file of another program is never changed.
        """
        if not self._path.with_name(f"{self._path.name}-journal").exists():
            return
        with self._path.open("rb") as file:
            header = file.read(_HEADER_BYTES)
        if (
            header.startswith(b"SQLite format 3\x00")
            and int.from_bytes(header[_APPLICATION_FIELD], "big") == APPLICATION_ID
            and int.from_bytes(header[_VERSION_FIELD], "big") == SCHEMA_VERSION
        ):
            with closing(sqlite3.connect(self._path)) as connection:
                connection.execute("SELECT count(*) FROM sqlite_master").fetchone()

    def _open_read_only(self) -> sqlite3.Connection:
        return sqlite3.connect(f"{self._path.resolve().as_uri()}?mode=ro", uri=True)

    def _failure(self, error: Exception) -> EvaluationStoreError:
        return EvaluationStoreError(
            f"{self._path}: cannot use the evaluation store ({type(error).__name__})"
        )


def _schema_of(connection: sqlite3.Connection) -> set[tuple[str, str | None]]:
    return set(connection.execute("SELECT name, sql FROM sqlite_master"))


def _own_schema() -> set[tuple[str, str | None]]:
    with closing(sqlite3.connect(":memory:")) as connection:
        connection.executescript(_SCHEMA)
        return _schema_of(connection)


def _now() -> str:
    return datetime.now(UTC).isoformat()
