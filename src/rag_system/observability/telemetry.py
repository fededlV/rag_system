"""JSON logging that redacts everything that is not explicitly allowed.

Only names on `ALLOWED_FIELDS` keep their value, exception messages are never written, and
the message of any record that did not come from `get_logger` is replaced.
"""

import json
import logging
import math
import re
import sys
import traceback
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

REDACTED = "[REDACTED]"

# Adding a name here makes its values visible in the logs: review it as a security change.
ALLOWED_FIELDS = frozenset(
    {
        "component",
        "operation",
        "duration_ms",
        "status",
        "status_code",
        "attempt",
        "error_type",
        "qdrant_version",
        "role",
        "model",
        "input_tokens",
        "output_tokens",
        "cost_usd",
        "abstained",
        "citation_count",
        "retrieved_count",
        "split",
        "case_count",
        "mode",
        "degraded",
        "reranked",
        "embedder",
        "collection",
        "expanded_term_count",
        "p50_ms",
        "p95_ms",
        "prompt_version",
        "cached",
        "budget_warning",
        "circuit_state",
        "retry_after_seconds",
        "rule_id",
        "run_id",
        "system",
        "judge_model",
        "metric",
        "route",
        "method",
        "key_id",
    }
)

_EVENT_NAME = re.compile(r"[a-z][a-z0-9_.]*")
_MAX_INTEGER_BITS = 64
_RECORD_ATTRIBUTE = "rag_system_event"

_correlation_id: ContextVar[str | None] = ContextVar("correlation_id", default=None)


@dataclass(frozen=True)
class _Event:
    """Marks the records of `StructuredLogger`. Its content is already redacted."""

    name: str
    fields: Mapping[str, object]


class StructuredLogger:
    """Logs static event names with fields. Parameters are positional-only, so that no field
    name can collide with them."""

    def __init__(self, name: str) -> None:
        self._logger = logging.getLogger(name)

    def debug(self, event: str, /, **fields: object) -> None:
        self._log(logging.DEBUG, event, fields)

    def info(self, event: str, /, **fields: object) -> None:
        self._log(logging.INFO, event, fields)

    def warning(self, event: str, /, **fields: object) -> None:
        self._log(logging.WARNING, event, fields)

    def error(self, event: str, /, **fields: object) -> None:
        self._log(logging.ERROR, event, fields)

    def critical(self, event: str, /, **fields: object) -> None:
        self._log(logging.CRITICAL, event, fields)

    def exception(self, event: str, /, **fields: object) -> None:
        """Log an error with the exception that is being handled."""
        self._log(logging.ERROR, event, fields, exc_info=True)

    def _log(
        self, level: int, event: str, fields: Mapping[str, object], exc_info: bool = False
    ) -> None:
        if not self._logger.isEnabledFor(level):
            return
        safe = _Event(
            name=event if _EVENT_NAME.fullmatch(event) else REDACTED,
            fields={name: _safe_value(name, value) for name, value in fields.items()},
        )
        self._logger.log(level, safe.name, exc_info=exc_info, extra={_RECORD_ATTRIBUTE: safe})


def get_logger(name: str) -> StructuredLogger:
    return StructuredLogger(name)


@contextmanager
def bind_correlation_id(correlation_id: str) -> Iterator[None]:
    """Attach the ID to every record of the current thread or `asyncio` task."""
    token = _correlation_id.set(correlation_id)
    try:
        yield
    finally:
        _correlation_id.reset(token)


def configure_logging(level: str) -> None:
    """Send every record of the process to stderr as JSON, replacing the root handlers."""
    handler = _SafeStreamHandler(sys.stderr)
    handler.setFormatter(_JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)


class _SafeStreamHandler(logging.StreamHandler[Any]):
    def handleError(self, record: logging.LogRecord) -> None:
        """Report a dropped record safely: the standard method prints its raw message."""
        error_type = sys.exc_info()[0]
        name = error_type.__name__ if error_type else None
        dropped = _Event("telemetry.record_dropped", {"error_type": name})
        # If the stream itself is broken there is nowhere to report to, and the caller of
        # the logger must not fail because of it.
        with suppress(Exception):
            self.stream.write(_to_json(record, dropped) + self.terminator)
            self.flush()


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        event = getattr(record, _RECORD_ATTRIBUTE, None)
        if not isinstance(event, _Event):
            event = _Event(name=REDACTED, fields={})
        error = record.exc_info[1] if record.exc_info else None
        return _to_json(record, event, error)


def _to_json(record: logging.LogRecord, event: _Event, error: BaseException | None = None) -> str:
    line: dict[str, object] = {
        "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(),
        "level": record.levelname,
        "event": event.name,
        "logger": record.name,
        "correlation_id": _correlation_id.get(),
        "fields": event.fields,
    }
    if error is not None:
        line["exceptions"] = _describe_exceptions(error)
    return json.dumps(line, allow_nan=False)


def _safe_value(name: str, value: object) -> object:
    if name not in ALLOWED_FIELDS:
        return REDACTED
    match value:
        case None | bool() | str():
            return value
        case int() if value.bit_length() <= _MAX_INTEGER_BITS:
            return value
        case float() if math.isfinite(value):
            return value
        case _:
            return REDACTED


def _describe_exceptions(error: BaseException) -> list[dict[str, object]]:
    """Describe every exception that Python would display, without messages or notes.

    The list is flat, and `parent` is the position of the related exception: a nested result
    would hit the recursion limit on long chains.
    """
    described: list[dict[str, object]] = []
    seen: set[int] = set()
    pending: list[tuple[BaseException, str, int | None]] = [(error, "raised", None)]
    while pending:
        current, relation, parent = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        position = len(described)
        described.append(
            {
                "type": type(current).__qualname__,
                "relation": relation,
                "parent": parent,
                "frames": [
                    {
                        "file": frame.f_code.co_filename,
                        "line": line,
                        "function": frame.f_code.co_name,
                    }
                    for frame, line in traceback.walk_tb(current.__traceback__)
                ],
            }
        )
        # A stack, so the cause or context is pushed last to be described first.
        if isinstance(current, BaseExceptionGroup):
            pending += [(member, "member", position) for member in reversed(current.exceptions)]
        if current.__cause__ is not None:
            pending.append((current.__cause__, "cause", position))
        elif current.__context__ is not None and not current.__suppress_context__:
            pending.append((current.__context__, "context", position))
    return described
