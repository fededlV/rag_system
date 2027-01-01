"""`LLMClient` adapter that builds cited RAG requests and parses their answers (S5.1-S5.3)."""

from __future__ import annotations

import random
import time
from collections.abc import Callable, Sequence
from datetime import date
from typing import Any

import httpx

from rag_system.domain.errors import GenerationError
from rag_system.domain.models import Chunk, GenerationResponse, RawCitation
from rag_system.generation.anthropic_transport import (
    AnthropicTransport,
    CallReservations,
    MessagesResponse,
)
from rag_system.generation.prompts import (
    DEFAULT_PROMPT_VERSION,
    build_system_prompt,
    build_user_content,
    get_prompt,
)
from rag_system.resilience.cost_guard import CostGuard
from rag_system.resilience.policies import CircuitBreaker, RetryPolicy


class AnthropicClient:
    """`LLMClient` over the shared Messages API transport (`ADR-0003`, `ADR-0006`)."""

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
        reservations: CallReservations | None = None,
    ) -> None:
        get_prompt(prompt_version)
        self._model = model
        self._prompt_version = prompt_version
        self._max_output_tokens = max_output_tokens
        self._messages = AnthropicTransport(
            api_key=api_key,
            api_base_url=api_base_url,
            api_version=api_version,
            timeout_seconds=timeout_seconds,
            cost_guard=cost_guard,
            retry_policy=retry_policy,
            circuit_breaker=circuit_breaker,
            sleep=sleep,
            rng=rng,
            transport=transport,
            reservations=reservations,
        )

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
        response = self._messages.send(body)
        return parse_generation(response, self._model)


def parse_generation(response: MessagesResponse, model: str) -> GenerationResponse:
    """Return the text and the citations of a Messages API answer."""
    stop_reason, text, raw_citations = _parse_response_body(response.payload)
    return GenerationResponse(
        text=text,
        raw_citations=raw_citations,
        usage=response.usage,
        stop_reason=stop_reason,
        model=model,
        cost_usd=response.cost_usd,
        budget_spent_usd=response.budget_spent_usd,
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
