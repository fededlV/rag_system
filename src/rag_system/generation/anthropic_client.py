"""Direct `httpx` adapter for Anthropic Messages API with fail-safe cost recording (S5.1-S5.3)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import date
from typing import Any

import httpx

from rag_system.domain.errors import CostLedgerError, GenerationError
from rag_system.domain.models import Chunk, GenerationResponse, RawCitation, TokenUsage
from rag_system.generation.prompts import build_system_prompt, build_user_content
from rag_system.resilience.cost_guard import CostGuard

_INPUT_ESTIMATE_ALLOWANCE = 512
_PRE_SEND_ERRORS = (
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.LocalProtocolError,
    httpx.UnsupportedProtocol,
    httpx.ProxyError,
)


class AnthropicClient:
    """`LLMClient` implementation over `POST /v1/messages` using `httpx` (`ADR-0003`)."""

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
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._endpoint = f"{api_base_url.rstrip('/')}/v1/messages"
        self._api_version = api_version
        self._timeout_seconds = timeout_seconds
        self._max_output_tokens = max_output_tokens
        self._cost_guard = cost_guard
        self._transport = transport

    @property
    def model(self) -> str:
        return self._model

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
            "system": build_system_prompt(),
            "messages": [
                {
                    "role": "user",
                    "content": build_user_content(question, chunks, as_of_date=as_of_date),
                }
            ],
        }
        body_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8")
        estimated_input = len(body_bytes) + _INPUT_ESTIMATE_ALLOWANCE
        self._cost_guard.check_budget(self._model, estimated_input, self._max_output_tokens)

        headers = {
            "x-api-key": self._api_key,
            "anthropic-version": self._api_version,
            "content-type": "application/json",
        }
        try:
            with httpx.Client(
                timeout=self._timeout_seconds,
                trust_env=False,
                follow_redirects=False,
                transport=self._transport,
            ) as client:
                response = client.post(self._endpoint, content=body_bytes, headers=headers)
        except _PRE_SEND_ERRORS as error:
            raise GenerationError(f"Anthropic request failed ({type(error).__name__})") from None
        except KeyboardInterrupt:
            self._record_estimated(estimated_input)
            raise
        except BaseException as error:
            self._record_estimated(estimated_input)
            raise GenerationError(
                f"Anthropic request interrupted ({type(error).__name__})"
            ) from None

        if response.status_code != httpx.codes.OK:
            raise GenerationError(f"Anthropic API returned HTTP {response.status_code}")

        try:
            payload = response.json()
            usage = _parse_usage(payload)
        except KeyboardInterrupt:
            self._record_estimated(estimated_input)
            raise
        except BaseException:
            self._record_estimated(estimated_input)
            raise GenerationError("Anthropic API returned malformed usage payload") from None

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
