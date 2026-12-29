"""Direct `httpx` adapter for Anthropic Messages API with fail-safe cost recording (S5.1-S5.3)."""

from __future__ import annotations

import json
import random
import time
from collections.abc import Callable, Sequence
from datetime import date
from typing import Any, Literal

import httpx

from rag_system.domain.errors import CostLedgerError, GenerationError
from rag_system.domain.models import Chunk, GenerationResponse, RawCitation, TokenUsage
from rag_system.generation.prompts import (
    DEFAULT_PROMPT_VERSION,
    build_system_prompt,
    build_user_content,
    get_prompt,
)
from rag_system.observability.telemetry import get_logger
from rag_system.resilience.cost_guard import CostGuard
from rag_system.resilience.policies import CircuitBreaker, RetryPolicy, parse_retry_after

_LOGGER = get_logger("rag_system.generation.anthropic_client")
_INPUT_ESTIMATE_ALLOWANCE = 512
_RETRYABLE_STATUS_CODES = frozenset({429, 500, 503, 529})
_RETRY_AFTER_STATUS_CODES = frozenset({429, 503})
_RETRYABLE_PRE_SEND_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout)
_NEUTRAL_PRE_SEND_ERRORS = (
    httpx.LocalProtocolError,
    httpx.UnsupportedProtocol,
    httpx.ProxyError,
)


class AnthropicClient:
    """`LLMClient` over `POST /v1/messages` using `httpx` (`ADR-0003`, `ADR-0005`)."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        api_base_url: str,
        api_version: str,
        timeout_seconds: float,
        max_output_tokens: int,
        cost_guard: CostGuard,
        prompt_version: str = DEFAULT_PROMPT_VERSION,
        retry_policy: RetryPolicy | None = None,
        circuit_breaker: CircuitBreaker | None = None,
        sleep: Callable[[float], None] = time.sleep,
        rng: Callable[[], float] = random.random,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        get_prompt(prompt_version)
        self._api_key = api_key
        self._model = model
        self._prompt_version = prompt_version
        self._endpoint = f"{api_base_url.rstrip('/')}/v1/messages"
        self._api_version = api_version
        self._timeout_seconds = timeout_seconds
        self._max_output_tokens = max_output_tokens
        self._cost_guard = cost_guard
        self._retry_policy = retry_policy
        self._circuit_breaker = circuit_breaker
        self._sleep = sleep
        self._rng = rng
        self._transport = transport

    @property
    def model(self) -> str:
        return self._model

    @property
    def prompt_version(self) -> str:
        return self._prompt_version

    def generate(
        self,
        question: str,
        chunks: Sequence[Chunk],
        *,
        as_of_date: date | None = None,
    ) -> GenerationResponse:
        body = {
            "model": self._model,
            "max_tokens": self._max_output_tokens,
            "system": build_system_prompt(self._prompt_version),
            "messages": [
                {
                    "role": "user",
                    "content": build_user_content(question, chunks, as_of_date=as_of_date),
                }
            ],
        }
        body_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8")
        estimated_input = len(body_bytes) + _INPUT_ESTIMATE_ALLOWANCE
        headers = {
            "x-api-key": self._api_key,
            "anthropic-version": self._api_version,
            "content-type": "application/json",
        }
        max_attempts = self._retry_policy.max_attempts if self._retry_policy is not None else 1

        for attempt in range(1, max_attempts + 1):
            retry_delay: float | None = None
            generation_token = (
                self._circuit_breaker.allow_request() if self._circuit_breaker is not None else None
            )
            outcome: Literal["success", "failure", "release"] = "release"
            try:
                self._cost_guard.check_budget(self._model, estimated_input, self._max_output_tokens)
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
                    raise GenerationError(
                        f"Anthropic request failed ({type(error).__name__})"
                    ) from None
                except KeyboardInterrupt:
                    outcome = "release"
                    self._record_estimated(estimated_input)
                    raise
                except BaseException as error:
                    outcome = "failure"
                    self._record_estimated(estimated_input)
                    raise GenerationError(
                        f"Anthropic request interrupted ({type(error).__name__})"
                    ) from None
                else:
                    status = response.status_code
                    if status in _RETRYABLE_STATUS_CODES:
                        outcome = "failure"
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
                            raise GenerationError(f"Anthropic API returned HTTP {status}")
                    elif 500 <= status <= 599:
                        outcome = "failure"
                        self._record_estimated(estimated_input)
                        raise GenerationError(f"Anthropic API returned HTTP {status}")
                    elif status != httpx.codes.OK:
                        outcome = "release"
                        raise GenerationError(f"Anthropic API returned HTTP {status}")
                    else:
                        try:
                            payload = response.json()
                            usage = _parse_usage(payload)
                        except KeyboardInterrupt:
                            outcome = "release"
                            self._record_estimated(estimated_input)
                            raise
                        except BaseException:
                            outcome = "failure"
                            self._record_estimated(estimated_input)
                            raise GenerationError(
                                "Anthropic API returned malformed usage payload"
                            ) from None

                        outcome = "success"
                        cost_usd, budget_spent_usd = self._cost_guard.record_usage(
                            self._model, usage, estimated=False
                        )
                        stop_reason, text, raw_citations = _parse_response_body(payload)
                        return GenerationResponse(
                            text=text,
                            raw_citations=raw_citations,
                            usage=usage,
                            stop_reason=stop_reason,
                            model=self._model,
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

    def _record_estimated(self, estimated_input: int) -> None:
        estimated_usage = TokenUsage(
            input_tokens=estimated_input, output_tokens=self._max_output_tokens
        )
        try:
            self._cost_guard.record_usage(self._model, estimated_usage, estimated=True)
        except CostLedgerError:
            raise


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


def _parse_response_body(payload: dict[str, Any]) -> tuple[str, str, tuple[RawCitation, ...]]:
    stop_reason = payload.get("stop_reason")
    if not isinstance(stop_reason, str) or not stop_reason.strip():
        raise GenerationError("missing stop_reason in Anthropic response")
    content = payload.get("content")
    if not isinstance(content, list):
        raise GenerationError("missing content list in Anthropic response")

    text_parts: list[str] = []
    citations: list[RawCitation] = []
    for block in content:
        if not isinstance(block, dict):
            raise GenerationError("malformed content block in Anthropic response")
        if block.get("type") != "text":
            continue
        block_text = block.get("text")
        if not isinstance(block_text, str):
            raise GenerationError("malformed text block in Anthropic response")
        text_parts.append(block_text)
        raw_list = block.get("citations") or []
        if not isinstance(raw_list, list):
            raise GenerationError("malformed citations list in Anthropic response")
        for item in raw_list:
            if not isinstance(item, dict) or item.get("type") != "search_result_location":
                continue
            citations.append(_parse_raw_citation(item))
    return stop_reason, "".join(text_parts), tuple(citations)


def _parse_raw_citation(item: dict[str, Any]) -> RawCitation:
    sr_index = item.get("search_result_index")
    start = item.get("start_block_index")
    end = item.get("end_block_index")
    source = item.get("source")
    title = item.get("title")
    cited_text = item.get("cited_text")
    if (
        isinstance(sr_index, bool)
        or not isinstance(sr_index, int)
        or isinstance(start, bool)
        or not isinstance(start, int)
        or isinstance(end, bool)
        or not isinstance(end, int)
        or not isinstance(source, str)
        or not isinstance(title, str)
        or not isinstance(cited_text, str)
    ):
        raise GenerationError("malformed search_result_location citation")
    return RawCitation(
        search_result_index=sr_index,
        source=source,
        title=title,
        cited_text=cited_text,
        start_block_index=start,
        end_block_index=end,
    )
