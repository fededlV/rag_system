"""Shared Messages API transport (S2.1 of 06-evaluation-suite)."""

import json
import math
from pathlib import Path
from typing import Any

import httpx
import pytest

from rag_system.domain.errors import BudgetExceededError, CircuitOpenError, GenerationError
from rag_system.generation.anthropic_transport import AnthropicTransport
from rag_system.resilience.cost_guard import CostGuard
from rag_system.resilience.policies import CircuitBreaker, RetryPolicy
from rag_system.resilience.pricing import load_pricing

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


def make_guard(tmp_path: Path) -> CostGuard:
    return CostGuard(
        pricing=load_pricing(ROOT / "configs/pricing.yaml"),
        ledger_path=tmp_path / "ledger.jsonl",
        max_budget_usd=5.0,
        max_cost_per_query_usd=0.05,
    )


def make_transport(tmp_path: Path, handler: Any, **options: Any) -> AnthropicTransport:
    return AnthropicTransport(
        api_key="key",
        api_base_url="https://api.test/",
        api_version="2023-06-01",
        timeout_seconds=5,
        cost_guard=make_guard(tmp_path),
        transport=httpx.MockTransport(handler),
        **options,
    )


def ledger(tmp_path: Path) -> list[dict[str, Any]]:
    path = tmp_path / "ledger.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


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
