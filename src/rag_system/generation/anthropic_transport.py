"""Shared `httpx` transport of `POST /v1/messages` with retries and cost recording (`ADR-0006`)."""

from __future__ import annotations

import json
import random
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal, Protocol

import httpx

from rag_system.domain.errors import GenerationError
from rag_system.domain.models import TokenUsage
from rag_system.observability.telemetry import get_logger
from rag_system.resilience.cost_guard import CostGuard, Reservation
from rag_system.resilience.policies import CircuitBreaker, RetryPolicy, parse_retry_after

_LOGGER = get_logger("rag_system.generation.anthropic_transport")
_INPUT_ESTIMATE_ALLOWANCE = 512
_COUNTED_FIELDS = ("model", "system", "messages")
_RETRYABLE_STATUS_CODES = frozenset({429, 500, 503, 529})
_RETRY_AFTER_STATUS_CODES = frozenset({429, 503})
_RETRYABLE_PRE_SEND_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout)
_NEUTRAL_PRE_SEND_ERRORS = (
    httpx.LocalProtocolError,
    httpx.UnsupportedProtocol,
    httpx.ProxyError,
)


@dataclass(frozen=True)
class MessagesResponse:
    """A billed HTTP 200 answer whose cost is already in the ledger."""

    payload: dict[str, Any]
    usage: TokenUsage
    cost_usd: float
    budget_spent_usd: float


class CallReservations(Protocol):
    """Reserves the cost of a call before it is sent, for a budget narrower than the project."""

    def reserve(self, *, model: str, estimated_cost_usd: float) -> int:
        """Return the ID of the reservation, or raise `BudgetExceededError`."""
        ...

    def settle(
        self, reservation_id: int, *, usage: TokenUsage, cost_usd: float, estimated: bool
    ) -> None: ...


class _Billing:
    """Reserves and records the cost of one `send`, whatever its number of attempts.

    Each attempt has its own project reservation. It is removed only by `record`, or by
    `release` when nothing was billed. Any other exit keeps it, so the cost still counts.
    """

    def __init__(self, guard: CostGuard, reservations: CallReservations | None, model: str) -> None:
        self._guard = guard
        self._reservations = reservations
        self._model = model
        self._project_reservation: Reservation | None = None
        self._reservation_id: int | None = None
        self._usage = TokenUsage(input_tokens=0, output_tokens=0)
        self._cost_usd = 0.0
        self._estimated = False
        self._unrecorded = False

    def reserve(self, estimate: TokenUsage, *, max_cost_per_call_usd: float | None) -> None:
        """Reserve the next attempt in the project budget, and the call in the narrower one."""
        self._project_reservation = self._guard.reserve(
            self._model,
            estimate.input_tokens,
            estimate.output_tokens,
            estimated_cache_write_tokens=estimate.cache_creation_input_tokens,
            max_cost_per_call_usd=max_cost_per_call_usd,
        )
        if self._reservations is not None and self._reservation_id is None:
            try:
                self._reservation_id = self._reservations.reserve(
                    model=self._model,
                    estimated_cost_usd=self._project_reservation.estimated_cost_usd,
                )
            except BaseException:
                # Nothing was sent yet.
                self.release()
                raise

    def release(self) -> None:
        """Remove the project reservation of an attempt that was certainly not billed."""
        if self._project_reservation is not None:
            self._guard.release(self._project_reservation.reservation_id)
            self._project_reservation = None

    def record(self, usage: TokenUsage, *, estimated: bool) -> tuple[float, float]:
        # An error or an interruption here leaves a paid call without its cost.
        self._unrecorded = True
        reservation = self._project_reservation
        cost_usd, spent_usd = self._guard.record_usage(
            self._model,
            usage,
            estimated=estimated,
            reservation_id=reservation.reservation_id if reservation is not None else None,
        )
        self._unrecorded = False
        self._project_reservation = None
        self._usage, self._cost_usd, self._estimated = usage, cost_usd, estimated
        return cost_usd, spent_usd

    def close(self) -> None:
        # A cost that the ledger could not record stays reserved, so it still counts.
        if self._reservations is None or self._reservation_id is None or self._unrecorded:
            return
        self._reservations.settle(
            self._reservation_id,
            usage=self._usage,
            cost_usd=self._cost_usd,
            estimated=self._estimated,
        )


class AnthropicTransport:
    """The only sender of Messages API requests, so that every paid call has the same controls."""

    def __init__(
        self,
        *,
        api_key: str,
        api_base_url: str,
        api_version: str,
        timeout_seconds: float,
        cost_guard: CostGuard,
        reservations: CallReservations | None = None,
        retry_policy: RetryPolicy | None = None,
        circuit_breaker: CircuitBreaker | None = None,
        sleep: Callable[[float], None] = time.sleep,
        rng: Callable[[], float] = random.random,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._api_key = api_key
        self._endpoint = f"{api_base_url.rstrip('/')}/v1/messages"
        self._api_version = api_version
        self._timeout_seconds = timeout_seconds
        self._cost_guard = cost_guard
        self._reservations = reservations
        self._retry_policy = retry_policy
        self._circuit_breaker = circuit_breaker
        self._sleep = sleep
        self._rng = rng
        self._transport = transport

    def send(
        self,
        body: Mapping[str, Any],
        *,
        estimated_input_tokens: int | None = None,
        estimated_cache_write_tokens: int = 0,
        max_cost_per_call_usd: float | None = None,
    ) -> MessagesResponse:
        """Send `body`, which must hold `model` and `max_tokens`, and record its cost.

        `estimated_input_tokens` excludes the cache writes. Without it, the estimate is one
        token for each byte of the request.
        """
        model: str = body["model"]
        max_output_tokens: int = body["max_tokens"]
        body_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8")
        estimate = TokenUsage(
            input_tokens=(
                len(body_bytes) + _INPUT_ESTIMATE_ALLOWANCE
                if estimated_input_tokens is None
                else estimated_input_tokens
            ),
            output_tokens=max_output_tokens,
            cache_creation_input_tokens=estimated_cache_write_tokens,
        )
        billing = _Billing(self._cost_guard, self._reservations, model)
        try:
            return self._send_with_retries(
                body_bytes,
                estimate,
                billing,
                max_cost_per_call_usd=max_cost_per_call_usd,
            )
        finally:
            billing.close()

    def _send_with_retries(
        self,
        body_bytes: bytes,
        estimate: TokenUsage,
        billing: _Billing,
        *,
        max_cost_per_call_usd: float | None,
    ) -> MessagesResponse:
        headers = self._headers()
        max_attempts = self._retry_policy.max_attempts if self._retry_policy is not None else 1

        for attempt in range(1, max_attempts + 1):
            retry_delay: float | None = None
            generation_token = (
                self._circuit_breaker.allow_request() if self._circuit_breaker is not None else None
            )
            outcome: Literal["success", "failure", "release"] = "release"
            try:
                billing.reserve(estimate, max_cost_per_call_usd=max_cost_per_call_usd)
                try:
                    with httpx.Client(
                        timeout=self._timeout_seconds,
                        trust_env=False,
                        follow_redirects=False,
                        transport=self._transport,
                    ) as client:
                        response = client.post(self._endpoint, content=body_bytes, headers=headers)
                except _RETRYABLE_PRE_SEND_ERRORS as error:
                    outcome = "failure"
                    billing.release()
                    if attempt < max_attempts and self._retry_policy is not None:
                        retry_delay = self._retry_policy.delay_seconds(attempt, rng=self._rng)
                        _LOGGER.warning(
                            "resilience.retry",
                            component="anthropic",
                            attempt=attempt,
                            error_type=type(error).__name__,
                            duration_ms=retry_delay * 1000.0,
                        )
                    else:
                        raise GenerationError(
                            f"Anthropic request failed ({type(error).__name__})"
                        ) from None
                except _NEUTRAL_PRE_SEND_ERRORS as error:
                    outcome = "release"
                    billing.release()
                    raise GenerationError(
                        f"Anthropic request failed ({type(error).__name__})"
                    ) from None
                except KeyboardInterrupt:
                    outcome = "release"
                    billing.record(estimate, estimated=True)
                    raise
                except BaseException as error:
                    outcome = "failure"
                    billing.record(estimate, estimated=True)
                    raise GenerationError(
                        f"Anthropic request interrupted ({type(error).__name__})"
                    ) from None
                else:
                    status = response.status_code
                    if status in _RETRYABLE_STATUS_CODES:
                        outcome = "failure"
                        billing.release()
                        if attempt < max_attempts and self._retry_policy is not None:
                            retry_after = (
                                parse_retry_after(response.headers.get("retry-after"))
                                if status in _RETRY_AFTER_STATUS_CODES
                                else None
                            )
                            retry_delay = self._retry_policy.delay_seconds(
                                attempt, retry_after=retry_after, rng=self._rng
                            )
                            _LOGGER.warning(
                                "resilience.retry",
                                component="anthropic",
                                attempt=attempt,
                                status_code=status,
                                duration_ms=retry_delay * 1000.0,
                            )
                        else:
                            raise GenerationError(
                                f"Anthropic API returned HTTP {status}", status_code=status
                            )
                    elif 500 <= status <= 599:
                        outcome = "failure"
                        billing.record(estimate, estimated=True)
                        raise GenerationError(
                            f"Anthropic API returned HTTP {status}", status_code=status
                        )
                    elif status != httpx.codes.OK:
                        outcome = "release"
                        billing.release()
                        raise GenerationError(
                            f"Anthropic API returned HTTP {status}", status_code=status
                        )
                    else:
                        try:
                            payload = response.json()
                            usage = _parse_usage(payload)
                        except KeyboardInterrupt:
                            outcome = "release"
                            billing.record(estimate, estimated=True)
                            raise
                        except BaseException:
                            outcome = "failure"
                            billing.record(estimate, estimated=True)
                            raise GenerationError(
                                "Anthropic API returned malformed usage payload"
                            ) from None

                        outcome = "success"
                        cost_usd, budget_spent_usd = billing.record(usage, estimated=False)
                        return MessagesResponse(
                            payload=payload,
                            usage=usage,
                            cost_usd=cost_usd,
                            budget_spent_usd=budget_spent_usd,
                        )
            finally:
                if self._circuit_breaker is not None:
                    if outcome == "success":
                        self._circuit_breaker.record_success(generation_token)
                    elif outcome == "failure":
                        self._circuit_breaker.record_failure(generation_token)
                    else:
                        self._circuit_breaker.release(generation_token)

            if retry_delay is not None:
                self._sleep(retry_delay)

        raise GenerationError("Anthropic request exhausted retry attempts")

    def count_tokens(self, body: Mapping[str, Any]) -> int:
        """Return the input tokens of `body` from the free counting endpoint, or fail."""
        prompt = {key: body[key] for key in _COUNTED_FIELDS if key in body}
        try:
            with httpx.Client(
                timeout=self._timeout_seconds,
                trust_env=False,
                follow_redirects=False,
                transport=self._transport,
            ) as client:
                response = client.post(
                    f"{self._endpoint}/count_tokens",
                    content=json.dumps(prompt, ensure_ascii=False).encode("utf-8"),
                    headers=self._headers(),
                )
        except httpx.HTTPError as error:
            raise GenerationError(f"token count failed ({type(error).__name__})") from None
        if response.status_code != httpx.codes.OK:
            raise GenerationError(
                f"token count failed (HTTP {response.status_code})",
                status_code=response.status_code,
            )
        try:
            payload = response.json()
        except ValueError:
            payload = None
        tokens = payload.get("input_tokens") if isinstance(payload, dict) else None
        if isinstance(tokens, bool) or not isinstance(tokens, int) or tokens < 0:
            raise GenerationError("token count failed (malformed answer)")
        return tokens

    def _headers(self) -> dict[str, str]:
        return {
            "x-api-key": self._api_key,
            "anthropic-version": self._api_version,
            "content-type": "application/json",
        }


def _parse_non_negative_int(value: object, *, allow_none: bool = False) -> int:
    if value is None and allow_none:
        return 0
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise GenerationError("invalid integer in usage")
    return value


def _parse_usage(payload: Any) -> TokenUsage:
    if not isinstance(payload, dict):
        raise GenerationError("response payload is not a JSON object")
    raw_usage = payload.get("usage")
    if not isinstance(raw_usage, dict):
        raise GenerationError("missing usage object")
    return TokenUsage(
        input_tokens=_parse_non_negative_int(raw_usage.get("input_tokens")),
        output_tokens=_parse_non_negative_int(raw_usage.get("output_tokens")),
        cache_creation_input_tokens=_parse_non_negative_int(
            raw_usage.get("cache_creation_input_tokens"), allow_none=True
        ),
        cache_read_input_tokens=_parse_non_negative_int(
            raw_usage.get("cache_read_input_tokens"), allow_none=True
        ),
    )
