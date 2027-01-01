"""Unit tests for thread-safe SlidingWindowRateLimiter (S5.3)."""

from __future__ import annotations

import logging
from io import StringIO

import pytest

from rag_system.domain.errors import RateLimitError
from rag_system.observability.telemetry import configure_logging
from rag_system.security.guardrails import SlidingWindowRateLimiter

CLIENT_SENTINEL = "client-ip-192.0.2.99"


def test_rate_limiter_allows_rejects_recovers_and_isolates_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [100.0]
    buf = StringIO()
    configure_logging("DEBUG")
    handler = logging.getLogger().handlers[0]
    monkeypatch.setattr(handler, "stream", buf)

    limiter = SlidingWindowRateLimiter(
        max_requests=2,
        window_seconds=10.0,
        clock=lambda: now[0],
    )
    limiter.check(CLIENT_SENTINEL)
    now[0] += 3.0
    limiter.check(CLIENT_SENTINEL)

    # 3rd call within window -> rejected without echoing key, exposing numeric retry_after.
    with pytest.raises(RateLimitError, match="retry after") as caught:
        limiter.check(CLIENT_SENTINEL)
    assert CLIENT_SENTINEL not in str(caught.value)
    assert caught.value.retry_after == pytest.approx(7.0)
    logs = buf.getvalue()
    assert "security.rate_limited" in logs
    assert CLIENT_SENTINEL not in logs

    # Independent key is unaffected.
    limiter.check("other-client")

    # After 7 more seconds (total 10s since first request), oldest expires -> allowed.
    now[0] += 7.0
    limiter.check(CLIENT_SENTINEL)


def test_rate_limiter_validates_arguments() -> None:
    with pytest.raises(ValueError, match="max_requests"):
        SlidingWindowRateLimiter(max_requests=0, window_seconds=10.0)
    with pytest.raises(ValueError, match="window_seconds"):
        SlidingWindowRateLimiter(max_requests=1, window_seconds=0.0)


def test_expired_entries_are_dropped() -> None:
    now = [0.0]
    limiter = SlidingWindowRateLimiter(max_requests=1, window_seconds=10.0, clock=lambda: now[0])
    limiter.check("a")
    now[0] = 5.0
    limiter.check("b")
    assert limiter.tracked_keys == 2

    now[0] = 10.0
    limiter.check("c")

    assert limiter.tracked_keys == 2


def test_a_new_key_replaces_the_one_with_the_oldest_last_request() -> None:
    now = [0.0]
    limiter = SlidingWindowRateLimiter(
        max_requests=2, window_seconds=100.0, max_keys=2, clock=lambda: now[0]
    )
    for key in ("a", "b", "a", "c"):
        now[0] += 1.0
        limiter.check(key)
    assert limiter.tracked_keys == 2

    # "a" was first, but its last request is newer than the one of "b", so it is still full.
    with pytest.raises(RateLimitError):
        limiter.check("a")
    limiter.check("c")
    with pytest.raises(RateLimitError):
        limiter.check("c")


def test_a_rejected_request_counts_as_the_last_one_but_does_not_extend_the_window() -> None:
    now = [0.0]
    limiter = SlidingWindowRateLimiter(
        max_requests=1, window_seconds=10.0, max_keys=2, clock=lambda: now[0]
    )
    limiter.check("a")
    limiter.check("b")
    now[0] = 9.0
    with pytest.raises(RateLimitError):
        limiter.check("a")
    limiter.check("c")  # Replaces "b".
    with pytest.raises(RateLimitError):
        limiter.check("a")

    now[0] = 10.0
    limiter.check("a")


def test_the_maximum_of_keys_must_be_positive() -> None:
    with pytest.raises(ValueError, match="max_keys"):
        SlidingWindowRateLimiter(max_keys=0)
