"""Unit tests for RetryPolicy and thread-safe CircuitBreaker (S4.1, S4.2)."""

from __future__ import annotations

import logging
from io import StringIO
from typing import Any

import pytest

from rag_system.domain.errors import CircuitOpenError
from rag_system.observability.telemetry import configure_logging
from rag_system.resilience.policies import CircuitBreaker, RetryPolicy, parse_retry_after


def test_retry_policy_exponential_backoff_and_jitter_bounds() -> None:
    policy = RetryPolicy(
        max_attempts=4,
        base_delay_seconds=0.5,
        max_delay_seconds=2.0,
        jitter_ratio=0.25,
    )
    # rng=0.5 -> midpoint (0 jitter): 0.5, 1.0, 2.0, 2.0 (capped)
    assert policy.delay_seconds(1, rng=lambda: 0.5) == pytest.approx(0.5)
    assert policy.delay_seconds(2, rng=lambda: 0.5) == pytest.approx(1.0)
    assert policy.delay_seconds(3, rng=lambda: 0.5) == pytest.approx(2.0)
    assert policy.delay_seconds(4, rng=lambda: 0.5) == pytest.approx(2.0)

    # rng=0.0 -> -25% jitter, rng=1.0 -> +25% jitter (clamped to max_delay_seconds)
    assert policy.delay_seconds(1, rng=lambda: 0.0) == pytest.approx(0.375)
    assert policy.delay_seconds(1, rng=lambda: 1.0) == pytest.approx(0.625)
    assert policy.delay_seconds(3, rng=lambda: 1.0) == pytest.approx(2.0)


def test_retry_policy_respects_numeric_retry_after_and_ignores_invalid() -> None:
    policy = RetryPolicy(
        max_attempts=3,
        base_delay_seconds=0.5,
        max_delay_seconds=5.0,
        jitter_ratio=0.0,
    )
    assert policy.delay_seconds(1, retry_after=1.5, rng=lambda: 0.5) == pytest.approx(1.5)
    assert policy.delay_seconds(1, retry_after=60.0, rng=lambda: 0.5) == pytest.approx(5.0)
    assert policy.delay_seconds(1, retry_after=0.0, rng=lambda: 0.5) == pytest.approx(0.0)
    assert policy.delay_seconds(1, retry_after=-2.0, rng=lambda: 0.5) == pytest.approx(0.5)
    assert parse_retry_after("2.5") == pytest.approx(2.5)
    assert parse_retry_after("0") == pytest.approx(0.0)
    assert parse_retry_after("-1") is None
    assert parse_retry_after("Wed, 21 Oct 2026 07:28:00 GMT") is None
    assert parse_retry_after(None) is None


def _state(cb: CircuitBreaker) -> str:
    return cb.state


def test_circuit_breaker_closed_open_half_open_and_recovery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [100.0]
    buf = StringIO()
    configure_logging("DEBUG")
    handler = logging.getLogger().handlers[0]
    monkeypatch.setattr(handler, "stream", buf)

    cb = CircuitBreaker(
        component="anthropic",
        failure_threshold=2,
        recovery_timeout_seconds=30.0,
        half_open_max_calls=1,
        clock=lambda: now[0],
    )
    assert _state(cb) == "closed"

    # One failure then success resets consecutive failure count.
    g1 = cb.allow_request()
    cb.record_failure(g1)
    assert _state(cb) == "closed"
    g2 = cb.allow_request()
    cb.record_success(g2)
    assert _state(cb) == "closed"

    # Two consecutive failures open the circuit.
    cb.record_failure(cb.allow_request())
    cb.record_failure(cb.allow_request())
    assert _state(cb) == "open"

    # Before recovery_timeout_seconds -> fast rejection.
    now[0] += 10.0
    with pytest.raises(CircuitOpenError, match="anthropic"):
        cb.allow_request()

    # After recovery_timeout_seconds -> half_open admits 1 probe, rejects concurrent second.
    now[0] += 20.0
    probe = cb.allow_request()
    assert _state(cb) == "half_open"
    with pytest.raises(CircuitOpenError):
        cb.allow_request()

    # Probe failure re-opens circuit and resets timer.
    cb.record_failure(probe)
    assert _state(cb) == "open"
    now[0] += 29.0
    with pytest.raises(CircuitOpenError):
        cb.allow_request()

    # After recovery timeout again, probe succeeds -> closed.
    now[0] += 1.0
    probe2 = cb.allow_request()
    assert _state(cb) == "half_open"
    cb.record_success(probe2)
    assert _state(cb) == "closed"

    logs = buf.getvalue()
    assert "resilience.circuit_opened" in logs
    assert "resilience.circuit_rejected" in logs
    assert "resilience.circuit_closed" in logs


def test_circuit_breaker_release_frees_half_open_slot_without_state_change() -> None:
    now = [0.0]
    cb = CircuitBreaker(
        component="anthropic",
        failure_threshold=1,
        recovery_timeout_seconds=10.0,
        half_open_max_calls=1,
        clock=lambda: now[0],
    )
    cb.record_failure(cb.allow_request())
    assert _state(cb) == "open"

    now[0] += 10.0
    probe = cb.allow_request()
    assert _state(cb) == "half_open"
    cb.release(probe)
    assert _state(cb) == "half_open"

    # Next probe is admitted because release() freed the slot.
    probe2 = cb.allow_request()
    cb.record_success(probe2)
    assert _state(cb) == "closed"


def test_circuit_breaker_ignores_stale_generation_results() -> None:
    now = [0.0]
    cb = CircuitBreaker(
        component="anthropic",
        failure_threshold=2,
        recovery_timeout_seconds=10.0,
        half_open_max_calls=1,
        clock=lambda: now[0],
    )
    stale_closed = cb.allow_request()
    cb.record_failure(cb.allow_request())
    cb.record_failure(cb.allow_request())
    assert _state(cb) == "open"

    # Late success from earlier closed generation must not close the open breaker.
    cb.record_success(stale_closed)
    assert _state(cb) == "open"

    # Late failure from earlier closed generation must not extend opened_at.
    now[0] += 5.0
    cb.record_failure(stale_closed)
    now[0] += 5.0
    probe = cb.allow_request()
    assert _state(cb) == "half_open"

    # Late release from earlier closed generation must not free the active half-open probe slot.
    cb.release(stale_closed)
    with pytest.raises(CircuitOpenError):
        cb.allow_request()

    cb.record_success(probe)
    assert _state(cb) == "closed"
    # Clamping: extra release in closed state never goes negative.
    cb.release()
    assert _state(cb) == "closed"


def test_rejected_request_has_the_remaining_recovery_time() -> None:
    now = [0.0]
    cb = CircuitBreaker(
        component="anthropic",
        failure_threshold=1,
        recovery_timeout_seconds=30.0,
        clock=lambda: now[0],
    )
    cb.record_failure(cb.allow_request())

    now[0] += 12.5
    with pytest.raises(CircuitOpenError) as rejected:
        cb.allow_request()
    assert rejected.value.retry_after == pytest.approx(17.5)

    # The recovery time is over, and only the probe decides.
    now[0] += 17.5
    cb.allow_request()
    with pytest.raises(CircuitOpenError) as probing:
        cb.allow_request()
    assert probing.value.retry_after == 0.0


def test_policies_validate_arguments() -> None:
    with pytest.raises(ValueError, match="max_attempts"):
        RetryPolicy(max_attempts=0, base_delay_seconds=0.5, max_delay_seconds=1.0, jitter_ratio=0.0)
    with pytest.raises(ValueError, match="failure_threshold"):
        CircuitBreaker(component="anthropic", failure_threshold=0, recovery_timeout_seconds=1.0)
    with pytest.raises(ValueError, match="half_open_max_calls"):
        CircuitBreaker(
            component="anthropic",
            failure_threshold=1,
            recovery_timeout_seconds=1.0,
            half_open_max_calls=0,
        )
    _: Any = RetryPolicy(
        max_attempts=1, base_delay_seconds=0.5, max_delay_seconds=0.5, jitter_ratio=0.0
    )
