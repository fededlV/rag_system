"""Retry backoff policy and thread-safe circuit breaker (S4.1, S4.2)."""

from __future__ import annotations

import math
import random
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from rag_system.domain.errors import CircuitOpenError
from rag_system.observability.telemetry import get_logger

_LOGGER = get_logger("rag_system.resilience.policies")

type CircuitState = Literal["closed", "open", "half_open"]


def parse_retry_after(header_value: str | None) -> float | None:
    """Parse a non-negative numeric `Retry-After` seconds header, or return `None`."""
    if header_value is None:
        return None
    stripped = header_value.strip()
    if not stripped:
        return None
    try:
        seconds = float(stripped)
    except ValueError:
        return None
    if not math.isfinite(seconds) or seconds < 0.0:
        return None
    return seconds


@dataclass(frozen=True)
class RetryPolicy:
    """Exponential backoff with bounded jitter and optional `Retry-After` clamping."""

    max_attempts: int = 3
    base_delay_seconds: float = 0.5
    max_delay_seconds: float = 8.0
    jitter_ratio: float = 0.25

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        if not math.isfinite(self.base_delay_seconds) or self.base_delay_seconds <= 0.0:
            raise ValueError("base_delay_seconds must be > 0")
        if (
            not math.isfinite(self.max_delay_seconds)
            or self.max_delay_seconds < self.base_delay_seconds
        ):
            raise ValueError("max_delay_seconds must be >= base_delay_seconds")
        if not math.isfinite(self.jitter_ratio) or not (0.0 <= self.jitter_ratio <= 1.0):
            raise ValueError("jitter_ratio must be in [0.0, 1.0]")

    def delay_seconds(
        self,
        retry_attempt: int,
        *,
        retry_after: float | None = None,
        rng: Callable[[], float] = random.random,
    ) -> float:
        """Compute sleep duration before retry `retry_attempt` (1-indexed)."""
        if retry_after is not None and math.isfinite(retry_after) and retry_after >= 0.0:
            return min(self.max_delay_seconds, retry_after)
        exponent = max(0, retry_attempt - 1)
        raw = min(self.max_delay_seconds, self.base_delay_seconds * (2.0**exponent))
        factor = 1.0 + (2.0 * rng() - 1.0) * self.jitter_ratio
        return max(0.0, min(self.max_delay_seconds, raw * factor))


class CircuitBreaker:
    """Thread-safe `closed -> open -> half_open` circuit breaker with neutral `release()`."""

    def __init__(
        self,
        *,
        component: str,
        failure_threshold: int = 3,
        recovery_timeout_seconds: float = 30.0,
        half_open_max_calls: int = 1,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if failure_threshold < 1:
            raise ValueError("failure_threshold must be >= 1")
        if not math.isfinite(recovery_timeout_seconds) or recovery_timeout_seconds <= 0.0:
            raise ValueError("recovery_timeout_seconds must be > 0")
        if half_open_max_calls < 1:
            raise ValueError("half_open_max_calls must be >= 1")

        self._component = component
        self._failure_threshold = failure_threshold
        self._recovery_timeout_seconds = recovery_timeout_seconds
        self._half_open_max_calls = half_open_max_calls
        self._clock = clock
        self._lock = threading.Lock()
        self._state: CircuitState = "closed"
        self._generation = 0
        self._failure_count = 0
        self._opened_at: float | None = None
        self._half_open_in_flight = 0

    @property
    def state(self) -> CircuitState:
        with self._lock:
            return self._state

    def allow_request(self) -> int:
        """Acquire a call slot and return its state generation, or raise `CircuitOpenError`."""
        with self._lock:
            if self._state == "closed":
                return self._generation
            if self._state == "open":
                now = self._clock()
                assert self._opened_at is not None
                elapsed = now - self._opened_at
                if elapsed < self._recovery_timeout_seconds:
                    _LOGGER.warning(
                        "resilience.circuit_rejected",
                        component=self._component,
                        circuit_state="open",
                    )
                    raise CircuitOpenError(
                        f"{self._component} circuit breaker is open; try again later",
                        retry_after=self._recovery_timeout_seconds - elapsed,
                    )
                self._state = "half_open"
                self._generation += 1
                self._half_open_in_flight = 1
                return self._generation

            # half_open
            if self._half_open_in_flight >= self._half_open_max_calls:
                _LOGGER.warning(
                    "resilience.circuit_rejected",
                    component=self._component,
                    circuit_state="half_open",
                )
                raise CircuitOpenError(
                    f"{self._component} circuit breaker is half-open and probe is in flight",
                    retry_after=0.0,
                )
            self._half_open_in_flight += 1
            return self._generation

    def record_success(self, generation: int | None = None) -> None:
        """Record a provider success for `generation`."""
        with self._lock:
            if generation is not None and generation != self._generation:
                return
            if self._state == "half_open":
                self._state = "closed"
                self._generation += 1
                self._failure_count = 0
                self._opened_at = None
                self._half_open_in_flight = 0
                _LOGGER.info(
                    "resilience.circuit_closed",
                    component=self._component,
                    circuit_state="closed",
                )
                return
            if self._state == "closed":
                self._failure_count = 0

    def record_failure(self, generation: int | None = None) -> None:
        """Record an upstream provider failure for `generation`."""
        with self._lock:
            if generation is not None and generation != self._generation:
                return
            if self._state == "half_open":
                self._state = "open"
                self._generation += 1
                self._failure_count = self._failure_threshold
                self._opened_at = self._clock()
                self._half_open_in_flight = 0
                _LOGGER.warning(
                    "resilience.circuit_opened",
                    component=self._component,
                    circuit_state="open",
                )
                return
            if self._state == "closed":
                self._failure_count += 1
                if self._failure_count >= self._failure_threshold:
                    self._state = "open"
                    self._generation += 1
                    self._opened_at = self._clock()
                    _LOGGER.warning(
                        "resilience.circuit_opened",
                        component=self._component,
                        circuit_state="open",
                    )

    def release(self, generation: int | None = None) -> None:
        """Release a slot on a neutral/local outcome without changing state or failure count."""
        with self._lock:
            if generation is not None and generation != self._generation:
                return
            if self._state == "half_open":
                self._half_open_in_flight = max(0, self._half_open_in_flight - 1)
