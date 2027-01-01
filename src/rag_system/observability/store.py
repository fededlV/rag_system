"""SQLite store of evaluation runs and request traces (`ADR-0006`).

It holds identifiers, numbers, and static codes. It must never receive a question, an answer,
corpus text, a query hash, or a document name, because those can reveal confidential data.
"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from rag_system.domain.errors import EvaluationStoreError
from rag_system.domain.models import TokenUsage

SCHEMA_VERSION = 1
_MAX_ROW_ID = 2**63 - 1
# "RAGE". A version number is common, so it does not identify the files of this project.
APPLICATION_ID = 0x52414745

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


@dataclass(frozen=True)
class StoredTrace:
    """A trace with the values that the store assigned to it."""

    trace_id: int
    created_at: str
    trace: Trace


@dataclass(frozen=True)
class TraceFilters:
    """Exact values that a trace must have. `None` accepts any value."""

    role: str | None = None
    language: str | None = None
    model: str | None = None
    abstained: bool | None = None
    failed: bool | None = None


@dataclass(frozen=True)
class Page[Item, Position]:
    """Items from newest to oldest. `next_before` is `None` on the last page."""

    items: tuple[Item, ...]
    next_before: Position | None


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

    def has_data(self) -> bool:
        """Return whether the schema exists. A missing file is not created."""
        if not self.exists():
            return False
        try:
            return not self._check_owner()
        except (sqlite3.Error, OSError) as error:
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
        return None if row is None else self._stored_run(row)

    def run_page(
        self, *, limit: int, before: tuple[str, str] | None = None
    ) -> Page[StoredRun, tuple[str, str]]:
        """Return the runs that are older than `before`, a start time and a run ID."""
        _require_positive(limit)
        if not self.has_data():
            return Page((), None)
        started_at, run_id = before or (None, None)
        with self._read() as connection:
            rows = connection.execute(
                "SELECT run_id, started_at, status, identity, git_commit, git_dirty FROM runs"
                " WHERE :started_at IS NULL OR (started_at, run_id) < (:started_at, :run_id)"
                " ORDER BY started_at DESC, run_id DESC LIMIT :limit",
                {"started_at": started_at, "run_id": run_id, "limit": limit + 1},
            ).fetchall()
        runs = tuple(self._stored_run(row) for row in rows[:limit])
        more = len(rows) > limit
        return Page(runs, (runs[-1].started_at, runs[-1].run_id) if more else None)

    def _stored_run(self, row: Sequence[Any]) -> StoredRun:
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
        return tuple(_stored_trace(row).trace for row in rows)

    def trace_page(
        self, *, limit: int, before: int | None = None, filters: TraceFilters | None = None
    ) -> Page[StoredTrace, int]:
        """Return the traces that match the filters and have an ID lower than `before`."""
        _require_positive(limit)
        if not self.has_data():
            return Page((), None)
        with self._read() as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                "SELECT * FROM traces WHERE trace_id < :before"
                " AND (:role IS NULL OR role = :role)"
                " AND (:language IS NULL OR language = :language)"
                " AND (:model IS NULL OR model = :model)"
                " AND (:abstained IS NULL OR abstained = :abstained)"
                " AND (:failed IS NULL OR (error_type IS NOT NULL) = :failed)"
                " ORDER BY trace_id DESC LIMIT :limit",
                {
                    **asdict(filters or TraceFilters()),
                    "before": _MAX_ROW_ID if before is None else before,
                    "limit": limit + 1,
                },
            ).fetchall()
        traces = tuple(_stored_trace(row) for row in rows[:limit])
        return Page(traces, traces[-1].trace_id if len(rows) > limit else None)

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        """Open one transaction, creating the database if the file is missing or empty."""
        try:
            self._create_file()
            empty = self._check_owner()
            self._path.chmod(0o600)
            with closing(sqlite3.connect(self._path)) as connection:
                connection.execute("PRAGMA foreign_keys = ON")
                if empty:
                    self._create_schema(connection)
                with connection:
                    yield connection
        except (sqlite3.Error, OSError) as error:
            raise self._failure(error) from None

    def _create_file(self) -> None:
        """Create a missing file with its final mode, without opening it at its path.

        Closing any descriptor of a SQLite file drops the locks that this process holds on it,
        so only SQLite may open the file once another thread can see it.
        """
        if self._path.exists():
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        target = os.path.realpath(self._path)
        descriptor, temporary = tempfile.mkstemp(dir=os.path.dirname(target))
        os.close(descriptor)
        try:
            os.link(temporary, target)
        except FileExistsError:
            pass  # Another writer created it first.
        finally:
            os.unlink(temporary)

    def _create_schema(self, connection: sqlite3.Connection) -> None:
        """Create the schema, unless another writer did it after the first check."""
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            if not self._is_empty(connection):
                return
            # `executescript` would commit the transaction first.
            for statement in _SCHEMA.split(";"):
                connection.execute(statement)
            connection.execute(f"PRAGMA application_id = {APPLICATION_ID}")
            connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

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
            # One transaction, so that a schema committed in the middle is seen whole or not at all.
            connection.execute("BEGIN")
            return self._is_empty(connection)

    def _is_empty(self, connection: sqlite3.Connection) -> bool:
        application, version = _identifiers_of(connection)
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

        Both numbers are read first without locks or recovery, so that the file of another
        program is never changed. SQLite does it, because of the locks (see `_create_file`).
        """
        if not self._path.with_name(f"{self._path.name}-journal").exists():
            return
        with closing(self._open_read_only("&immutable=1")) as connection:
            # Accepts a file that is shorter than its header says, after an interrupted commit.
            connection.execute("PRAGMA writable_schema = ON")
            owned = _identifiers_of(connection) == (APPLICATION_ID, SCHEMA_VERSION)
        if owned:
            with closing(sqlite3.connect(self._path)) as connection:
                connection.execute("SELECT count(*) FROM sqlite_master").fetchone()

    def _open_read_only(self, options: str = "") -> sqlite3.Connection:
        return sqlite3.connect(f"{self._path.resolve().as_uri()}?mode=ro{options}", uri=True)

    def _failure(self, error: Exception) -> EvaluationStoreError:
        return EvaluationStoreError(
            f"{self._path}: cannot use the evaluation store ({type(error).__name__})"
        )


def _require_positive(limit: int) -> None:
    if limit < 1:
        raise ValueError("limit must be >= 1")


def _stored_trace(row: sqlite3.Row) -> StoredTrace:
    values = dict(row)
    trace_id, created_at = values.pop("trace_id"), values.pop("created_at")
    for name in ("abstained", "degraded", "cached"):
        if values[name] is not None:
            values[name] = bool(values[name])
    return StoredTrace(trace_id, created_at, Trace(**values))


def _identifiers_of(connection: sqlite3.Connection) -> tuple[int, int]:
    application = connection.execute("PRAGMA application_id").fetchone()[0]
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    return application, version


def _schema_of(connection: sqlite3.Connection) -> set[tuple[str, str | None]]:
    return set(connection.execute("SELECT name, sql FROM sqlite_master"))


def _own_schema() -> set[tuple[str, str | None]]:
    with closing(sqlite3.connect(":memory:")) as connection:
        connection.executescript(_SCHEMA)
        return _schema_of(connection)


def _now() -> str:
    return datetime.now(UTC).isoformat()
