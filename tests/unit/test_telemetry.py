"""One JSON line per record, with redaction by default (S4)."""

import asyncio
import io
import json
import logging
import sys
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from typing import Any

import pytest

from rag_system.observability import telemetry
from rag_system.observability.telemetry import (
    ALLOWED_FIELDS,
    REDACTED,
    bind_correlation_id,
    configure_logging,
    get_logger,
)

SENTINEL = "sentinel_3f9a1c"

Lines = Callable[[], list[dict[str, Any]]]


@pytest.fixture
def lines(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> Iterator[Lines]:
    # An own stream: pytest replaces `sys.stderr` between the setup and the test.
    stream = io.StringIO()
    root = logging.getLogger()
    level = root.level
    with monkeypatch.context() as patch:
        patch.setattr(sys, "stderr", stream)
        configure_logging("DEBUG")
    [handler] = root.handlers

    def read() -> list[dict[str, Any]]:
        assert capsys.readouterr() == ("", "")
        assert SENTINEL not in stream.getvalue()
        output = stream.getvalue().splitlines()
        return [json.loads(line, parse_constant=pytest.fail) for line in output]

    yield read
    root.removeHandler(handler)
    root.setLevel(level)


def test_event_is_one_json_line_with_the_envelope(lines: Lines) -> None:
    with bind_correlation_id("request-1"):
        get_logger("rag_system.test").info("doctor.check", component="a\nb\u2028c", attempt=2)

    [line] = lines()
    moment = datetime.fromisoformat(line.pop("timestamp"))
    assert moment.utcoffset() == timedelta(0)
    assert line == {
        "level": "INFO",
        "event": "doctor.check",
        "logger": "rag_system.test",
        "correlation_id": "request-1",
        "fields": {"component": "a\nb\u2028c", "attempt": 2},
    }


def test_correlation_id_is_null_outside_its_context(lines: Lines) -> None:
    logger = get_logger("rag_system.test")
    with bind_correlation_id("outer"):
        with bind_correlation_id("inner"):
            logger.info("first")
        logger.info("second")
    logger.info("third")

    assert [line["correlation_id"] for line in lines()] == ["inner", "outer", None]


def test_concurrent_tasks_keep_their_own_correlation_id(lines: Lines) -> None:
    logger = get_logger("rag_system.test")

    async def work(name: str, barrier: asyncio.Barrier) -> None:
        with bind_correlation_id(name):
            for _ in range(3):
                await barrier.wait()
                logger.info("step", component=name)

    async def main() -> None:
        barrier = asyncio.Barrier(2)
        await asyncio.gather(work("a", barrier), work("b", barrier))

    asyncio.run(main())

    output = [line for line in lines() if line["logger"] == "rag_system.test"]
    assert len(output) == 6
    assert {line["correlation_id"] for line in output} == {"a", "b"}
    assert all(line["correlation_id"] == line["fields"]["component"] for line in output)


@pytest.mark.parametrize("level", ["debug", "info", "warning", "error", "critical", "exception"])
@pytest.mark.parametrize("name", ["query", "text", "salary", "event", "level", "self", "exc_info"])
def test_field_outside_the_allowlist_is_redacted(lines: Lines, level: str, name: str) -> None:
    getattr(get_logger("rag_system.test"), level)("search", **{name: SENTINEL})

    [line] = lines()
    assert line["fields"] == {name: REDACTED}
    assert line["event"] == "search"
    assert line["level"] == ("ERROR" if level == "exception" else level.upper())


@pytest.mark.parametrize(
    "value",
    [
        {"a": SENTINEL},
        [SENTINEL],
        (SENTINEL,),
        SENTINEL.encode(),
        ValueError(SENTINEL),
        float("nan"),
        float("inf"),
        float("-inf"),
        10**5000,
    ],
    ids=lambda value: type(value).__name__,
)
def test_allowlisted_field_with_an_unsafe_value_is_redacted(lines: Lines, value: object) -> None:
    get_logger("rag_system.test").info("search", status=value)

    [line] = lines()
    assert line["fields"] == {"status": REDACTED}


@pytest.mark.parametrize("value", ["ok", 3, 1.5, True, None])
def test_allowlisted_scalar_is_emitted(lines: Lines, value: object) -> None:
    get_logger("rag_system.test").info("search", status=value)

    [line] = lines()
    assert line["fields"] == {"status": value}


@pytest.mark.parametrize("event", [f"Found {SENTINEL}", f"{SENTINEL}\n", "", "1a", "Search"])
def test_event_that_is_not_a_static_name_is_redacted(lines: Lines, event: str) -> None:
    get_logger("rag_system.test").info(event)

    [line] = lines()
    assert line["event"] == REDACTED


def raise_chain() -> None:
    try:
        try:
            raise KeyError(SENTINEL)
        except KeyError:
            raise ValueError(SENTINEL)  # noqa: B904
    except ValueError as error:
        members = [OSError(SENTINEL), ExceptionGroup(SENTINEL, [TypeError(SENTINEL)])]
        raise ExceptionGroup(SENTINEL, members) from error


def test_exception_shows_types_and_frames_without_messages(lines: Lines) -> None:
    try:
        raise_chain()
    except ExceptionGroup as error:
        error.add_note(SENTINEL)
        get_logger("rag_system.test").exception("search.failed")

    [line] = lines()
    chain = line["exceptions"]
    assert [(item["type"], item["relation"], item["parent"]) for item in chain] == [
        ("ExceptionGroup", "raised", None),
        ("ValueError", "cause", 0),
        ("KeyError", "context", 1),
        ("OSError", "member", 0),
        ("ExceptionGroup", "member", 0),
        ("TypeError", "member", 4),
    ]
    functions = [frame["function"] for frame in chain[0]["frames"]]
    assert functions == ["test_exception_shows_types_and_frames_without_messages", "raise_chain"]
    for frame in chain[0]["frames"] + chain[1]["frames"] + chain[2]["frames"]:
        assert frame["file"] == __file__
        assert isinstance(frame["line"], int)


def test_suppressed_context_is_not_shown(lines: Lines) -> None:
    try:
        try:
            raise KeyError(SENTINEL)
        except KeyError:
            raise ValueError(SENTINEL) from None
    except ValueError:
        get_logger("rag_system.test").exception("search.failed")

    [line] = lines()
    assert [item["type"] for item in line["exceptions"]] == ["ValueError"]


def test_long_and_cyclic_exception_chains_are_logged(lines: Lines) -> None:
    first = error = ValueError(SENTINEL)
    for _ in range(3000):
        error.__context__ = ValueError(SENTINEL)
        error = error.__context__
    error.__context__ = first
    logger = get_logger("rag_system.test")
    try:
        raise first
    except ValueError:
        logger.exception("search.failed")

    [line] = lines()
    assert len(line["exceptions"]) == 3001


@pytest.mark.parametrize("message", [SENTINEL, f"GET {SENTINEL}\n%s", "%d %d"])
def test_third_party_record_is_always_redacted(
    lines: Lines, monkeypatch: pytest.MonkeyPatch, message: str
) -> None:
    # Without the handlers of pytest, which fail on arguments that do not match the message.
    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", root.handlers[:1])
    logger = logging.getLogger("third.party")
    logger.warning(message, SENTINEL, extra={"query": SENTINEL, "status": SENTINEL})
    try:
        raise ValueError(SENTINEL)
    except ValueError:
        logger.exception(SENTINEL, stack_info=True)

    first, second = lines()
    assert (first["logger"], first["level"], first["event"]) == ("third.party", "WARNING", REDACTED)
    assert first["fields"] == {}
    assert second["exceptions"][0]["type"] == "ValueError"


def test_standard_logging_under_the_package_name_is_also_redacted(lines: Lines) -> None:
    logging.getLogger("rag_system.test").info(SENTINEL)

    [line] = lines()
    assert line["event"] == REDACTED


def test_record_that_cannot_be_written_leaves_a_safe_trace(
    lines: Lines, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_: object) -> list[dict[str, object]]:
        raise RuntimeError(SENTINEL)

    monkeypatch.setattr(telemetry, "_describe_exceptions", fail)
    try:
        raise ValueError(SENTINEL)
    except ValueError:
        logging.getLogger("third.party").exception(SENTINEL)

    [line] = lines()
    assert (line["event"], line["logger"]) == ("telemetry.record_dropped", "third.party")
    assert line["fields"] == {"error_type": "RuntimeError"}


def test_broken_stream_does_not_break_the_caller(
    lines: Lines, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_: object) -> int:
        raise BrokenPipeError(SENTINEL)

    handler = logging.getLogger().handlers[0]
    assert isinstance(handler, logging.StreamHandler)
    monkeypatch.setattr(handler.stream, "write", fail)

    get_logger("rag_system.test").info("search")

    assert lines() == []


def test_level_filters_and_reconfiguration_does_not_duplicate_lines(
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    try:
        configure_logging("DEBUG")
        configure_logging("WARNING")
        logger = get_logger("rag_system.test")
        logger.info("ignored")
        logger.warning("shown")
    finally:
        root.handlers[:] = handlers
        root.setLevel(level)

    output = capsys.readouterr()
    assert output.out == ""
    assert [json.loads(line)["event"] for line in output.err.splitlines()] == ["shown"]


def test_phase3_metadata_fields_are_allowed_and_content_fields_stay_redacted(lines: Lines) -> None:
    get_logger("rag_system.test").info(
        "ask.completed",
        role="viewer",
        model="claude-haiku-5-5",
        input_tokens=100,
        output_tokens=20,
        cost_usd=0.0001,
        abstained=False,
        citation_count=2,
        retrieved_count=5,
        split="calibration",
        case_count=16,
        question=SENTINEL,
        answer=SENTINEL,
        cited_text=SENTINEL,
        text=SENTINEL,
        api_key=SENTINEL,
    )

    [line] = lines()
    assert line["fields"] == {
        "role": "viewer",
        "model": "claude-haiku-5-5",
        "input_tokens": 100,
        "output_tokens": 20,
        "cost_usd": 0.0001,
        "abstained": False,
        "citation_count": 2,
        "retrieved_count": 5,
        "split": "calibration",
        "case_count": 16,
        "question": REDACTED,
        "answer": REDACTED,
        "cited_text": REDACTED,
        "text": REDACTED,
        "api_key": REDACTED,
    }


def test_phase4_retrieval_metadata_fields_are_allowed_and_expanded_terms_redacted(
    lines: Lines,
) -> None:
    get_logger("rag_system.test").warning(
        "retrieval.reranker_degraded",
        mode="hybrid",
        degraded=True,
        reranked=False,
        embedder="e5-small",
        collection="insurellm_multilingual_e5_small_384",
        expanded_term_count=3,
        p50_ms=12.5,
        p95_ms=25.0,
        expanded_terms=SENTINEL,
        sparse_query=SENTINEL,
    )

    [line] = lines()
    assert line["fields"] == {
        "mode": "hybrid",
        "degraded": True,
        "reranked": False,
        "embedder": "e5-small",
        "collection": "insurellm_multilingual_e5_small_384",
        "expanded_term_count": 3,
        "p50_ms": 12.5,
        "p95_ms": 25.0,
        "expanded_terms": REDACTED,
        "sparse_query": REDACTED,
    }


def test_phase5_resilience_fields_are_allowed_and_sensitive_values_redacted(
    lines: Lines,
) -> None:
    get_logger("rag_system.test").warning(
        "resilience.retry",
        prompt_version="v1",
        cached=False,
        budget_warning=True,
        circuit_state="open",
        retry_after_seconds=1.5,
        rule_id="instruction_override",
        query=SENTINEL,
        answer=SENTINEL,
    )

    [line] = lines()
    assert line["fields"] == {
        "prompt_version": "v1",
        "cached": False,
        "budget_warning": True,
        "circuit_state": "open",
        "retry_after_seconds": 1.5,
        "rule_id": "instruction_override",
        "query": REDACTED,
        "answer": REDACTED,
    }


def test_allowed_fields_are_an_explicit_list() -> None:
    """A new name makes its values visible in the logs, so it must change this test."""
    assert sorted(ALLOWED_FIELDS) == [
        "abstained",
        "attempt",
        "budget_warning",
        "cached",
        "case_count",
        "circuit_state",
        "citation_count",
        "collection",
        "component",
        "cost_usd",
        "degraded",
        "duration_ms",
        "embedder",
        "error_type",
        "expanded_term_count",
        "input_tokens",
        "judge_model",
        "key_id",
        "method",
        "metric",
        "mode",
        "model",
        "operation",
        "output_tokens",
        "p50_ms",
        "p95_ms",
        "prompt_version",
        "qdrant_version",
        "reranked",
        "retrieved_count",
        "retry_after_seconds",
        "role",
        "route",
        "rule_id",
        "run_id",
        "split",
        "status",
        "status_code",
        "system",
    ]
