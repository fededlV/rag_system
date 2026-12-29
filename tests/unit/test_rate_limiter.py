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
