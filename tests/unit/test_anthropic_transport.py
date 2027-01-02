"""Shared Messages API transport (S2.1 of 06-evaluation-suite)."""

import json
import logging
import math
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from typing import Any

import httpx
import pytest

from rag_system.domain.errors import (
    BudgetExceededError,
    CircuitOpenError,
    CostLedgerError,
    GenerationError,
)
from rag_system.generation.anthropic_transport import AnthropicTransport
from rag_system.resilience.cost_guard import CostGuard
from rag_system.resilience.policies import CircuitBreaker, RetryPolicy
from rag_system.resilience.pricing import load_pricing
from rag_system.resilience.reservations import ReservationStore

ROOT = Path(__file__).resolve().parents[2]
MODEL = "claude-haiku-5-5"
BODY: dict[str, Any] = {
    "model": MODEL,
    "max_tokens": 300,
    "output_config": {"effort": "low"},
    "messages": [{"role": "user", "content": "¿Año?"}],
}
PAYLOAD = {
    "stop_reason": "end_turn",
    "content": [{"type": "text", "text": "ok"}],
    "usage": {"input_tokens": 40, "output_tokens": 2, "cache_read_input_tokens": 1000},
}


# 6,000 output tokens of Haiku cost 0.003 USD, both estimated and billed.
RESERVED_BODY = {**BODY, "max_tokens": 6000}
RESERVED_USD = 0.003
RESERVED_PAYLOAD = {**PAYLOAD, "usage": {"input_tokens": 0, "output_tokens": 6000}}
TWO_ATTEMPTS = RetryPolicy(
    max_attempts=2, base_delay_seconds=1.0, max_delay_seconds=1.0, jitter_ratio=0.0
)


def make_guard(tmp_path: Path, **options: Any) -> CostGuard:
    return CostGuard(
        pricing=load_pricing(ROOT / "configs/pricing.yaml"),
        ledger_path=tmp_path / "ledger.jsonl",
        **{"max_budget_usd": 5.0, "max_cost_per_query_usd": 0.05, **options},
    )


def make_transport(
    tmp_path: Path, handler: Any, *, guard: CostGuard | None = None, **options: Any
) -> AnthropicTransport:
    return AnthropicTransport(
        api_key="key",
        api_base_url="https://api.test/",
        api_version="2023-06-01",
        timeout_seconds=5,
        cost_guard=guard or make_guard(tmp_path),
        transport=httpx.MockTransport(handler),
        **options,
    )


def ledger(tmp_path: Path) -> list[dict[str, Any]]:
    path = tmp_path / "ledger.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def reserved(tmp_path: Path) -> float:
    with ReservationStore(tmp_path / "ledger.jsonl").exclusive(create=False) as section:
        return 0.0 if section is None else section.reserved_usd


def connect(tmp_path: Path) -> sqlite3.Connection:
    """Open the reservation store, which the first reservation must have created."""
    path = tmp_path / "ledger.jsonl.reservations.sqlite3"
    return sqlite3.connect(f"{path.as_uri()}?mode=rw", uri=True, isolation_level=None)


def block_removals(tmp_path: Path) -> None:
    with closing(connect(tmp_path)) as connection:
        connection.execute(
            "CREATE TRIGGER IF NOT EXISTS keep BEFORE DELETE ON reservations "
            "BEGIN SELECT RAISE(ABORT, 'kept'); END"
        )


def kept_reservations(caplog: pytest.LogCaptureFixture) -> int:
    return [record.msg for record in caplog.records].count("budget.reservation_kept")


def test_send_posts_the_body_unchanged_and_records_the_real_usage(tmp_path: Path) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=PAYLOAD)

    response = make_transport(tmp_path, handler).send(BODY)

    assert [str(request.url) for request in requests] == ["https://api.test/v1/messages"]
    assert json.loads(requests[0].content) == BODY
    assert requests[0].headers["x-api-key"] == "key"
    assert requests[0].headers["anthropic-version"] == "2023-06-01"
    assert response.payload == PAYLOAD
    assert response.usage.input_tokens == 40
    assert response.usage.cache_read_input_tokens == 1000
    # 40 input at 0.10, 2 output at 0.50, and 1,000 cache reads at 0.01 USD per MTok.
    assert math.isclose(response.cost_usd, 15e-6, abs_tol=1e-15)
    assert response.budget_spent_usd == response.cost_usd
    (entry,) = ledger(tmp_path)
    assert (entry["model"], entry["input_tokens"], entry["estimated"]) == (MODEL, 40, False)


def test_ambiguous_failure_records_request_bytes_plus_allowance(tmp_path: Path) -> None:
    sent: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request.content)
        raise httpx.ReadTimeout("slow")

    with pytest.raises(GenerationError, match="ReadTimeout"):
        make_transport(tmp_path, handler).send(BODY)

    (entry,) = ledger(tmp_path)
    assert entry["estimated"] is True
    # The body has non-ASCII text, so bytes and characters differ.
    assert entry["input_tokens"] == len(sent[0]) + 512
    assert entry["output_tokens"] == 300


def test_budget_uses_model_and_max_tokens_of_the_body(tmp_path: Path) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json=PAYLOAD)

    # 8,000 output tokens cost 0.004 USD with Haiku and 0.08 USD with Sonnet.
    transport = make_transport(tmp_path, handler)
    transport.send({**BODY, "max_tokens": 8000})
    with pytest.raises(BudgetExceededError):
        transport.send({**BODY, "model": "claude-sonnet-5-6", "max_tokens": 8000})

    assert len(calls) == 1


def test_retry_and_circuit_breaker_apply_to_a_generic_body(tmp_path: Path) -> None:
    statuses = [529, 200, 503, 503]
    delays: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(statuses.pop(0), json=PAYLOAD)

    transport = make_transport(
        tmp_path,
        handler,
        retry_policy=RetryPolicy(
            max_attempts=2, base_delay_seconds=1.0, max_delay_seconds=2.0, jitter_ratio=0.0
        ),
        circuit_breaker=CircuitBreaker(
            component="anthropic",
            failure_threshold=2,
            recovery_timeout_seconds=60.0,
            half_open_max_calls=1,
        ),
        sleep=delays.append,
    )

    assert transport.send(BODY).payload == PAYLOAD
    with pytest.raises(GenerationError, match="HTTP 503"):
        transport.send(BODY)
    with pytest.raises(CircuitOpenError):
        transport.send(BODY)

    assert statuses == []
    assert delays == [1.0, 1.0]
    assert len(ledger(tmp_path)) == 1


def test_only_the_transport_names_the_messages_endpoint() -> None:
    users = [
        path.name
        for path in (ROOT / "src").rglob("*.py")
        if "/v1/messages" in path.read_text(encoding="utf-8")
    ]

    assert users == ["anthropic_transport.py"]


def test_supplied_estimates_reach_the_budget_check_and_the_ledger(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    transport = make_transport(tmp_path, handler)
    # 90,000 cache-write tokens cost 0.01125 USD, and 300 output tokens cost 0.00015 USD.
    limits = {"estimated_input_tokens": 0, "estimated_cache_write_tokens": 90_000}
    with pytest.raises(BudgetExceededError, match=r"0\.011400"):
        transport.send(BODY, **limits, max_cost_per_call_usd=0.0113)
    assert ledger(tmp_path) == []

    with pytest.raises(GenerationError):
        transport.send(BODY, **limits, max_cost_per_call_usd=0.0115)

    (entry,) = ledger(tmp_path)
    assert entry["estimated"] is True
    assert (entry["input_tokens"], entry["cache_creation_input_tokens"]) == (0, 90_000)
    assert math.isclose(entry["cost_usd"], 0.0114, abs_tol=1e-12)


def test_http_error_keeps_its_status_code(tmp_path: Path) -> None:
    transport = make_transport(tmp_path, lambda request: httpx.Response(401))

    with pytest.raises(GenerationError) as caught:
        transport.send(BODY)

    assert caught.value.status_code == 401
    assert GenerationError("other").status_code is None


def test_count_tokens_sends_only_the_prompt_and_is_free(tmp_path: Path) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"input_tokens": 98_765})

    body = {**BODY, "system": "rules"}
    assert make_transport(tmp_path, handler).count_tokens(body) == 98_765

    assert str(requests[0].url) == "https://api.test/v1/messages/count_tokens"
    assert json.loads(requests[0].content) == {
        key: body[key] for key in ("model", "system", "messages")
    }
    assert ledger(tmp_path) == []


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(500),
        httpx.Response(400, json={"input_tokens": 1}),
        httpx.Response(200, text="no json"),
        httpx.Response(200, json=[1]),
        httpx.Response(200, json={}),
        httpx.Response(200, json={"input_tokens": True}),
        httpx.Response(200, json={"input_tokens": -1}),
        httpx.Response(200, json={"input_tokens": 1.5}),
        httpx.ReadTimeout("slow"),
        httpx.ConnectError("down"),
    ],
)
def test_count_tokens_failure_is_a_generation_error(
    tmp_path: Path, answer: httpx.Response | httpx.HTTPError
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if isinstance(answer, httpx.HTTPError):
            raise answer
        return answer

    with pytest.raises(GenerationError, match="token count"):
        make_transport(tmp_path, handler).count_tokens(BODY)
    assert ledger(tmp_path) == []


def test_parallel_calls_send_only_what_fits_under_the_cap(tmp_path: Path) -> None:
    decided = threading.Semaphore(0)
    all_decided = threading.Event()
    sent: list[None] = []
    rejected: list[None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(None)
        decided.release()
        # No call ends before each of the 8 was either sent or rejected.
        assert all_decided.wait(timeout=30)
        return httpx.Response(200, json=RESERVED_PAYLOAD)

    def call() -> None:
        # Each thread has its own guard, as a CLI process next to the service would.
        guard = make_guard(tmp_path, max_budget_usd=0.01)
        try:
            make_transport(tmp_path, handler, guard=guard).send(
                RESERVED_BODY, estimated_input_tokens=0
            )
        except BudgetExceededError:
            rejected.append(None)
            decided.release()

    threads = [threading.Thread(target=call) for _ in range(8)]
    for thread in threads:
        thread.start()
    outcomes = [decided.acquire(timeout=30) for _ in threads]
    all_decided.set()
    for thread in threads:
        thread.join(timeout=30)

    assert all(outcomes)
    assert (len(sent), len(rejected)) == (3, 5)
    assert math.isclose(sum(entry["cost_usd"] for entry in ledger(tmp_path)), 0.009)
    assert reserved(tmp_path) == 0.0


@pytest.mark.parametrize(
    ("answer", "error", "estimated"),
    [
        (httpx.Response(200, json=RESERVED_PAYLOAD), None, False),
        (httpx.Response(200, text="no json"), GenerationError, True),
        (httpx.Response(502), GenerationError, True),
        (httpx.ReadTimeout("slow"), GenerationError, True),
        (KeyboardInterrupt(), KeyboardInterrupt, True),
        (httpx.Response(400), GenerationError, None),
        (httpx.Response(529), GenerationError, None),
        (httpx.ConnectError("down"), GenerationError, None),
        (httpx.ProxyError("proxy"), GenerationError, None),
    ],
)
def test_an_ended_call_leaves_a_ledger_entry_only_if_possibly_billed(
    tmp_path: Path,
    answer: httpx.Response | BaseException,
    error: type[BaseException] | None,
    estimated: bool | None,
) -> None:
    during: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        during.append(reserved(tmp_path))
        if isinstance(answer, BaseException):
            raise answer
        return answer

    transport = make_transport(tmp_path, handler)
    if error is None:
        transport.send(RESERVED_BODY, estimated_input_tokens=0)
    else:
        with pytest.raises(error):
            transport.send(RESERVED_BODY, estimated_input_tokens=0)

    assert during == [RESERVED_USD]
    assert reserved(tmp_path) == 0.0
    expected = [] if estimated is None else [(RESERVED_USD, estimated)]
    assert [(entry["cost_usd"], entry["estimated"]) for entry in ledger(tmp_path)] == expected


@pytest.mark.parametrize("first", [httpx.Response(529), httpx.ConnectError("down")])
def test_a_retry_holds_no_reservation_during_its_delay(
    tmp_path: Path, first: httpx.Response | httpx.HTTPError
) -> None:
    answers = [first, httpx.Response(200, json=RESERVED_PAYLOAD)]
    during_call: list[float] = []
    during_delay: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        during_call.append(reserved(tmp_path))
        answer = answers.pop(0)
        if isinstance(answer, httpx.HTTPError):
            raise answer
        return answer

    make_transport(
        tmp_path,
        handler,
        retry_policy=TWO_ATTEMPTS,
        sleep=lambda seconds: during_delay.append(reserved(tmp_path)),
    ).send(RESERVED_BODY, estimated_input_tokens=0)

    assert during_call == [RESERVED_USD, RESERVED_USD]
    assert during_delay == [0.0]
    assert reserved(tmp_path) == 0.0
    assert len(ledger(tmp_path)) == 1


@pytest.mark.parametrize("status", [200, 502])
def test_a_lock_timeout_at_settlement_keeps_the_reservation(tmp_path: Path, status: int) -> None:
    locks: list[sqlite3.Connection] = []

    def handler(request: httpx.Request) -> httpx.Response:
        locks.append(connect(tmp_path))
        locks[0].execute("BEGIN EXCLUSIVE")
        return httpx.Response(status, json=RESERVED_PAYLOAD)

    guard = make_guard(tmp_path, lock_timeout_seconds=0.05)
    with pytest.raises(CostLedgerError, match="SQLITE_BUSY"):
        make_transport(tmp_path, handler, guard=guard).send(RESERVED_BODY, estimated_input_tokens=0)
    locks[0].close()

    assert ledger(tmp_path) == []
    assert reserved(tmp_path) == RESERVED_USD


def test_an_interrupted_settlement_keeps_the_reservation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def interrupt(*_: object, **__: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(CostGuard, "record_usage", interrupt)
    transport = make_transport(tmp_path, lambda request: httpx.Response(200, json=RESERVED_PAYLOAD))

    with pytest.raises(KeyboardInterrupt):
        transport.send(RESERVED_BODY, estimated_input_tokens=0)

    assert reserved(tmp_path) == RESERVED_USD


def test_a_failed_removal_returns_the_paid_answer(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        block_removals(tmp_path)
        return httpx.Response(200, json=RESERVED_PAYLOAD)

    with caplog.at_level(logging.WARNING):
        response = make_transport(tmp_path, handler).send(RESERVED_BODY, estimated_input_tokens=0)

    assert response.payload == RESERVED_PAYLOAD
    assert len(ledger(tmp_path)) == 1
    assert reserved(tmp_path) == RESERVED_USD
    assert kept_reservations(caplog) == 1


def test_a_failed_removal_of_an_unbilled_reservation_keeps_the_error(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        block_removals(tmp_path)
        return httpx.Response(400)

    with (
        caplog.at_level(logging.WARNING),
        pytest.raises(GenerationError, match="HTTP 400") as caught,
    ):
        make_transport(tmp_path, handler).send(RESERVED_BODY, estimated_input_tokens=0)

    assert caught.value.status_code == 400
    assert ledger(tmp_path) == []
    assert reserved(tmp_path) == RESERVED_USD
    assert kept_reservations(caplog) == 1


def test_a_failed_removal_does_not_stop_the_retry(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    statuses = [529, 200]
    delays: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        block_removals(tmp_path)
        return httpx.Response(statuses.pop(0), json=RESERVED_PAYLOAD)

    transport = make_transport(tmp_path, handler, retry_policy=TWO_ATTEMPTS, sleep=delays.append)
    with caplog.at_level(logging.WARNING):
        response = transport.send(RESERVED_BODY, estimated_input_tokens=0)

    assert response.payload == RESERVED_PAYLOAD
    assert delays == [1.0]
    assert len(ledger(tmp_path)) == 1
    # Neither attempt could remove its reservation, so both still count.
    assert reserved(tmp_path) == 2 * RESERVED_USD
    assert kept_reservations(caplog) == 2
