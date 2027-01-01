"""Ingestion in the background of a service, and the queries that overlap with it."""

from __future__ import annotations

import threading
from collections.abc import Callable
from contextvars import copy_context
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Literal

from rag_system.domain.errors import CorpusError, VectorStoreError
from rag_system.domain.models import CachedAnswer
from rag_system.domain.ports import ResponseCache
from rag_system.ingestion.pipeline import IngestionReport
from rag_system.observability.telemetry import get_logger
from rag_system.retrieval.model_files import ModelFilesError

type IngestionState = Literal["idle", "running", "succeeded", "failed"]
type IngestionError = Literal[
    "corpus_invalid", "index_unavailable", "model_unavailable", "internal_error"
]

_LOGGER = get_logger("rag_system.application.ingestion")


class IndexActivity:
    """Tells each query if an ingestion of this process overlapped with it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running = False
        self._started = 0

    def begin(self) -> None:
        """Mark the start of an ingestion. It waits for an answer that is being stored."""
        with self._lock:
            self._running = True
            self._started += 1

    def end(self) -> None:
        with self._lock:
            self._running = False

    def watch(self) -> QueryWindow:
        """Return the window of a query that starts now."""
        with self._lock:
            return QueryWindow(self, self._lock, self._started, self._running)

    def changed_since(self, started: int) -> bool:
        return self._started != started


class QueryWindow:
    """The time from the start of a query until its answer is stored or returned."""

    def __init__(
        self, activity: IndexActivity, lock: threading.Lock, started: int, overlapped: bool
    ) -> None:
        self._activity = activity
        self._lock = lock
        self._started = started
        self._overlapped = overlapped
        self._is_stored = False

    def store(self, write: Callable[[], None]) -> None:
        """Run `write` unless an ingestion overlapped. None can start until it returns."""
        with self._lock:
            if not self._check():
                write()
                self._is_stored = True

    def overlapped(self) -> bool:
        with self._lock:
            return self._check()

    def _check(self) -> bool:
        # A stored answer is complete, so a later ingestion does not affect it.
        if not self._is_stored and self._activity.changed_since(self._started):
            self._overlapped = True
        return self._overlapped


class WindowedCache:
    """A `ResponseCache` that does not store the answer of a query that overlapped."""

    def __init__(self, cache: ResponseCache, window: QueryWindow) -> None:
        self._cache = cache
        self._window = window

    def get(self, key: str) -> CachedAnswer | None:
        return self._cache.get(key)

    def set(self, key: str, value: CachedAnswer, *, ttl_seconds: int) -> None:
        self._window.store(lambda: self._cache.set(key, value, ttl_seconds=ttl_seconds))

    def clear(self) -> int:
        return self._cache.clear()


@dataclass(frozen=True)
class IngestionStatus:
    """The last ingestion of this process. It holds no text of the corpus."""

    state: IngestionState = "idle"
    started_at: datetime | None = None
    finished_at: datetime | None = None
    report: IngestionReport | None = None
    error: IngestionError | None = None


class IngestionRunner:
    """Runs one ingestion at a time, in its own thread. Only one runner can use an activity."""

    def __init__(self, ingest: Callable[[], IngestionReport], activity: IndexActivity) -> None:
        self._ingest = ingest
        self._activity = activity
        self._lock = threading.Lock()
        self._status = IngestionStatus()
        self._thread: threading.Thread | None = None

    def start(self) -> IngestionStatus | None:
        """Start an ingestion and return its status, or `None` if one is running."""
        with self._lock:
            previous = self._status
            if previous.state == "running":
                return None
            # The context holds the request ID of the log lines. A daemon does not delay the exit.
            thread = threading.Thread(
                target=copy_context().run, args=(self._run,), name="rag-ingest", daemon=True
            )
            self._activity.begin()
            self._status = running = IngestionStatus("running", started_at=datetime.now(UTC))
            try:
                thread.start()
            except BaseException:
                self._activity.end()
                self._status = previous
                raise
            self._thread = thread
            return running

    def status(self) -> IngestionStatus:
        with self._lock:
            return self._status

    def wait(self, timeout_seconds: float) -> None:
        """Wait until the running ingestion ends, or until the timeout."""
        with self._lock:
            thread = self._thread
        if thread is not None:
            thread.join(timeout_seconds)

    def _run(self) -> None:
        report: IngestionReport | None = None
        error_code: IngestionError | None = None
        try:
            report = self._ingest()
        except BaseException as error:  # noqa: BLE001
            # The thread has no caller, and its state must never stay `running`.
            error_code = _error_code(error)
            _LOGGER.exception("ingest.failed", error_type=type(error).__name__)
        with self._lock:
            self._activity.end()
            self._status = replace(
                self._status,
                state="succeeded" if error_code is None else "failed",
                finished_at=datetime.now(UTC),
                report=report,
                error=error_code,
            )


def _error_code(error: BaseException) -> IngestionError:
    match error:
        case CorpusError():
            return "corpus_invalid"
        case VectorStoreError():
            return "index_unavailable"
        case ModelFilesError():
            return "model_unavailable"
        case _:
            return "internal_error"
