"""Anthropic Messages API HTTP adapter happy path and contract tests (S5.1)."""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from rag_system.domain.errors import BudgetExceededError
from rag_system.generation.anthropic_client import AnthropicClient
from rag_system.resilience.cost_guard import CostGuard
from rag_system.resilience.pricing import load_pricing
from tests.fakes import make_chunk

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests/fixtures/anthropic_search_result_response.json"
TEST_CREDENTIAL = "sentinel-key-999"


def _make_guard(tmp_path: Path, *, max_budget_usd: float = 5.0) -> CostGuard:
    return CostGuard(
        pricing=load_pricing(ROOT / "configs/pricing.yaml"),
        ledger_path=tmp_path / ".rag/cost_ledger.jsonl",
        max_budget_usd=max_budget_usd,
        max_cost_per_query_usd=min(0.05, max_budget_usd),
    )


def test_generate_sends_exact_request_and_parses_real_wire_fixture(tmp_path: Path) -> None:
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["path"] = request.url.path
        captured["headers"] = dict(request.headers)
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(200, json=fixture["response"])

    guard = _make_guard(tmp_path)
    client = AnthropicClient(
        api_key=TEST_CREDENTIAL,
        model="claude-haiku-5-5",
        api_base_url="https://api.anthropic.com/",
        api_version="2023-06-01",
        timeout_seconds=30.0,
        max_output_tokens=1024,
        cost_guard=guard,
        transport=httpx.MockTransport(handler),
    )
    chunk = make_chunk(fixture["chunk"]["doc_id"], text=fixture["chunk"]["text"])
    resp = client.generate("What is Carllm Basic price?", [chunk])

    assert captured["path"] == "/v1/messages"
    assert captured["headers"]["x-api-key"] == TEST_CREDENTIAL
    assert captured["headers"]["anthropic-version"] == "2023-06-01"
    assert set(captured["body"]) == {"model", "max_tokens", "system", "messages"}
    assert captured["body"]["model"] == "claude-haiku-5-5"
    assert captured["body"]["max_tokens"] == 1024
    assert "search_result" in captured["body"]["system"]
    assert captured["body"]["messages"][0]["role"] == "user"
    assert captured["body"]["messages"][0]["content"][0]["type"] == "search_result"
    assert resp.model == "claude-haiku-5-5"
    assert resp.stop_reason == "end_turn"
    assert len(resp.raw_citations) == 2
    assert resp.raw_citations[0].source == "products/Carllm.md"
    assert resp.usage.input_tokens == 1419
    assert resp.usage.output_tokens == 415
    assert resp.cost_usd > 0
    assert guard.total_spent() == pytest.approx(resp.cost_usd)


def test_null_cache_tokens_default_to_zero_and_unknown_blocks_are_ignored(tmp_path: Path) -> None:
    payload = {
        "stop_reason": "end_turn",
        "content": [
            {"type": "thinking", "thinking": "hidden"},
            {"type": "text", "text": "Hello", "citations": []},
        ],
        "usage": {
            "input_tokens": 100,
            "output_tokens": 20,
            "cache_creation_input_tokens": None,
            "cache_read_input_tokens": None,
        },
    }
    guard = _make_guard(tmp_path)
    client = AnthropicClient(
        api_key=TEST_CREDENTIAL,
        model="claude-haiku-5-5",
        api_base_url="https://api.anthropic.com",
        api_version="2023-06-01",
        timeout_seconds=30.0,
        max_output_tokens=1024,
        cost_guard=guard,
        transport=httpx.MockTransport(lambda _req: httpx.Response(200, json=payload)),
    )
    resp = client.generate("Hi?", [make_chunk("company/overview.md", text="Overview")])

    assert resp.text == "Hello"
    assert resp.usage.cache_creation_input_tokens == 0
    assert resp.usage.cache_read_input_tokens == 0


def test_budget_exceeded_blocks_before_any_http_request(tmp_path: Path) -> None:
    called = False

    def handler(_req: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json={})

    guard = _make_guard(tmp_path, max_budget_usd=0.0001)
    client = AnthropicClient(
        api_key=TEST_CREDENTIAL,
        model="claude-haiku-5-5",
        api_base_url="https://api.anthropic.com",
        api_version="2023-06-01",
        timeout_seconds=30.0,
        max_output_tokens=1024,
        cost_guard=guard,
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(BudgetExceededError):
        client.generate("Price?", [make_chunk("products/Carllm.md", text="Basic")])

    assert not called
    assert not guard.ledger_path.exists()


def test_prompt_version_property_and_validation(tmp_path: Path) -> None:
    guard = _make_guard(tmp_path)
    client = AnthropicClient(
        api_key=TEST_CREDENTIAL,
        model="claude-haiku-5-5",
        api_base_url="https://api.anthropic.com",
        api_version="2023-06-01",
        timeout_seconds=30.0,
        max_output_tokens=1024,
        cost_guard=guard,
        prompt_version="v1",
        transport=httpx.MockTransport(lambda _req: httpx.Response(200, json={})),
    )
    assert client.prompt_version == "v1"

    with pytest.raises(ValueError, match="unknown prompt version"):
        AnthropicClient(
            api_key=TEST_CREDENTIAL,
            model="claude-haiku-5-5",
            api_base_url="https://api.anthropic.com",
            api_version="2023-06-01",
            timeout_seconds=30.0,
            max_output_tokens=1024,
            cost_guard=guard,
            prompt_version="v99",
        )
