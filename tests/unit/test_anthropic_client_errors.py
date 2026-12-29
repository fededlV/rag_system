"""AnthropicClient failure classes, ledger safety, and proxy bypass (S5.2, S5.3)."""

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import httpx
import pytest

from rag_system.domain.errors import (
    BudgetExceededError,
    CircuitOpenError,
    CostLedgerError,
    GenerationError,
)
from rag_system.generation.anthropic_client import AnthropicClient
from rag_system.resilience.cost_guard import CostGuard
from rag_system.resilience.policies import CircuitBreaker, RetryPolicy
from rag_system.resilience.pricing import load_pricing
from tests.fakes import make_chunk

ROOT = Path(__file__).resolve().parents[2]
TEST_CREDENTIAL = "sentinel-key-999"
BODY_SENTINEL = "sentinel-body-secret-777"


def _make_guard(tmp_path: Path) -> CostGuard:
    return CostGuard(
        pricing=load_pricing(ROOT / "configs/pricing.yaml"),
        ledger_path=tmp_path / ".rag/cost_ledger.jsonl",
        max_budget_usd=5.0,
        max_cost_per_query_usd=0.05,
    )


def _make_client(
    tmp_path: Path,
    handler: object,
    *,
    guard: CostGuard | None = None,
) -> tuple[AnthropicClient, CostGuard]:
    active_guard = guard or _make_guard(tmp_path)
    client = AnthropicClient(
        api_key=TEST_CREDENTIAL,
        model="claude-haiku-5-5",
        api_base_url="https://api.anthropic.com",
        api_version="2023-06-01",
        timeout_seconds=30.0,
        max_output_tokens=1024,
        cost_guard=active_guard,
        transport=httpx.MockTransport(handler),  # type: ignore[arg-type]
    )
    return client, active_guard


@pytest.mark.parametrize("status_code", [302, 400, 401, 403, 404, 413, 429, 500, 529])
def test_non_200_statuses_write_nothing_and_sanitize_errors(
    tmp_path: Path, status_code: int
) -> None:
    calls = 0

    def handler(_req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status_code, text=f"{BODY_SENTINEL} {TEST_CREDENTIAL}")

    client, guard = _make_client(tmp_path, handler)
    with pytest.raises(GenerationError) as caught:
        client.generate("Price?", [make_chunk("products/Carllm.md", text="Basic")])

    assert calls == 1
    assert str(status_code) in str(caught.value)
    assert TEST_CREDENTIAL not in str(caught.value)
    assert BODY_SENTINEL not in str(caught.value)
    assert not guard.ledger_path.exists()


@pytest.mark.parametrize(
    "exc_cls",
    [
        httpx.ConnectError,
        httpx.ConnectTimeout,
        httpx.LocalProtocolError,
        httpx.UnsupportedProtocol,
        httpx.ProxyError,
    ],
)
def test_pre_send_errors_write_nothing_to_ledger(
    tmp_path: Path, exc_cls: type[httpx.HTTPError]
) -> None:
    def handler(_req: httpx.Request) -> httpx.Response:
        raise exc_cls(f"{BODY_SENTINEL} {TEST_CREDENTIAL}")

    client, guard = _make_client(tmp_path, handler)
    with pytest.raises(GenerationError) as caught:
        client.generate("Price?", [make_chunk("products/Carllm.md", text="Basic")])

    assert exc_cls.__name__ in str(caught.value)
    assert TEST_CREDENTIAL not in str(caught.value)
    assert BODY_SENTINEL not in str(caught.value)
    assert not guard.ledger_path.exists()


@pytest.mark.parametrize(
    "failure",
    [
        httpx.ReadTimeout(BODY_SENTINEL),
        httpx.WriteTimeout(BODY_SENTINEL),
        httpx.PoolTimeout(BODY_SENTINEL),
        httpx.RemoteProtocolError(BODY_SENTINEL),
        httpx.ReadError(BODY_SENTINEL),
        httpx.WriteError(BODY_SENTINEL),
        httpx.DecodingError(BODY_SENTINEL),
        httpx.CloseError(BODY_SENTINEL),
        "malformed_json",
        "missing_usage",
        "negative_usage",
    ],
)
def test_ambiguous_failures_record_estimated_cost(tmp_path: Path, failure: Exception | str) -> None:
    sent_len = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal sent_len
        sent_len = len(req.content)
        if isinstance(failure, Exception):
            raise failure
        if failure == "malformed_json":
            return httpx.Response(200, text=f"not-json {BODY_SENTINEL}")
        if failure == "negative_usage":
            return httpx.Response(200, json={"usage": {"input_tokens": -1, "output_tokens": 5}})
        return httpx.Response(200, json={"stop_reason": "end_turn", "content": []})

    client, guard = _make_client(tmp_path, handler)
    with pytest.raises(GenerationError) as caught:
        client.generate("Price?", [make_chunk("products/Carllm.md", text="Basic")])

    assert BODY_SENTINEL not in str(caught.value)
    entries = [json.loads(line) for line in guard.ledger_path.read_text().splitlines()]
    assert len(entries) == 1
    assert entries[0]["estimated"] is True
    assert entries[0]["input_tokens"] == sent_len + 512
    assert entries[0]["output_tokens"] == 1024
    assert entries[0]["cost_usd"] > 0


@pytest.mark.parametrize("exc", [KeyboardInterrupt(), RecursionError("deep")])
def test_exception_during_response_json_parsing_records_estimated_cost(
    tmp_path: Path, exc: BaseException
) -> None:
    class _BadJsonResponse(httpx.Response):
        def json(self, **_kw: object) -> object:
            raise exc

    client, guard = _make_client(tmp_path, lambda _req: _BadJsonResponse(200, content=b"{}"))
    expected = KeyboardInterrupt if isinstance(exc, KeyboardInterrupt) else GenerationError
    with pytest.raises(expected):
        client.generate("Price?", [make_chunk("products/Carllm.md", text="Basic")])

    entries = [json.loads(line) for line in guard.ledger_path.read_text().splitlines()]
    assert len(entries) == 1
    assert entries[0]["estimated"] is True


def test_keyboard_interrupt_during_send_records_estimated_cost_and_propagates(
    tmp_path: Path,
) -> None:
    def handler(_req: httpx.Request) -> httpx.Response:
        raise KeyboardInterrupt()

    client, guard = _make_client(tmp_path, handler)
    with pytest.raises(KeyboardInterrupt):
        client.generate("Price?", [make_chunk("products/Carllm.md", text="Basic")])

    entries = [json.loads(line) for line in guard.ledger_path.read_text().splitlines()]
    assert len(entries) == 1
    assert entries[0]["estimated"] is True


@pytest.mark.parametrize(
    "payload",
    [
        {
            "stop_reason": "end_turn",
            "content": "not-a-list",
            "usage": {"input_tokens": 500, "output_tokens": 50},
        },
        {
            "content": [{"type": "text", "text": "ok"}],
            "usage": {"input_tokens": 500, "output_tokens": 50},
        },
    ],
)
def test_billed_200_with_bad_content_records_exact_usage_first(
    tmp_path: Path, payload: dict[str, object]
) -> None:
    client, guard = _make_client(tmp_path, lambda _req: httpx.Response(200, json=payload))
    with pytest.raises(GenerationError):
        client.generate("Price?", [make_chunk("products/Carllm.md", text="Basic")])

    entries = [json.loads(line) for line in guard.ledger_path.read_text().splitlines()]
    assert len(entries) == 1
    assert entries[0]["estimated"] is False
    assert entries[0]["input_tokens"] == 500


def test_ledger_write_failure_after_200_raises_cost_ledger_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = {
        "stop_reason": "end_turn",
        "content": [{"type": "text", "text": "ok"}],
        "usage": {"input_tokens": 100, "output_tokens": 10},
    }
    guard = _make_guard(tmp_path)

    def fail_record(*_a: object, **_kw: object) -> tuple[float, float]:
        raise CostLedgerError("disk full")

    monkeypatch.setattr(guard, "record_usage", fail_record)
    client, _ = _make_client(tmp_path, lambda _req: httpx.Response(200, json=payload), guard=guard)
    with pytest.raises(CostLedgerError, match="disk full"):
        client.generate("Price?", [make_chunk("products/Carllm.md", text="Basic")])


def test_proxy_environment_variables_are_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proxy_sock = socket.socket()
    proxy_sock.bind(("127.0.0.1", 0))
    proxy_sock.listen(1)
    proxy_port = proxy_sock.getsockname()[1]
    proxy_hits: list[bool] = []

    def accept_proxy() -> None:
        proxy_sock.settimeout(2.0)
        try:
            conn, _ = proxy_sock.accept()
            proxy_hits.append(True)
            conn.close()
        except OSError:
            pass

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            self.rfile.read(length)
            body = json.dumps(
                {
                    "stop_reason": "end_turn",
                    "content": [{"type": "text", "text": "ok"}],
                    "usage": {"input_tokens": 10, "output_tokens": 5},
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: object) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), _Handler)
    target_port = server.server_address[1]
    threading.Thread(target=accept_proxy, daemon=True).start()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        proxy_url = f"http://127.0.0.1:{proxy_port}"
        for var in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            monkeypatch.setenv(var, proxy_url)
        client = AnthropicClient(
            api_key=TEST_CREDENTIAL,
            model="claude-haiku-5-5",
            api_base_url=f"http://127.0.0.1:{target_port}",
            api_version="2023-06-01",
            timeout_seconds=5.0,
            max_output_tokens=1024,
            cost_guard=_make_guard(tmp_path),
        )
        resp = client.generate("Hi?", [make_chunk("products/Carllm.md", text="Basic")])
        assert resp.text == "ok"
        assert proxy_hits == []
    finally:
        server.shutdown()
        server.server_close()
        proxy_sock.close()


def _ok_response() -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "stop_reason": "end_turn",
            "content": [{"type": "text", "text": "ok", "citations": []}],
            "usage": {"input_tokens": 50, "output_tokens": 10},
        },
    )


def test_retries_transient_unbilled_errors_with_retry_after_and_zero_estimated_ledger(
    tmp_path: Path,
) -> None:
    attempts = 0
    sleeps: list[float] = []

    def handler(_req: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(429, headers={"Retry-After": "1.25"})
        if attempts == 2:
            raise httpx.ConnectTimeout("timed out")
        return _ok_response()

    guard = _make_guard(tmp_path)
    policy = RetryPolicy(max_attempts=3, base_delay_seconds=0.5, max_delay_seconds=5.0)
    client = AnthropicClient(
        api_key=TEST_CREDENTIAL,
        model="claude-haiku-5-5",
        api_base_url="https://api.anthropic.com",
        api_version="2023-06-01",
        timeout_seconds=5.0,
        max_output_tokens=1024,
        cost_guard=guard,
        retry_policy=policy,
        sleep=sleeps.append,
        rng=lambda: 0.5,
        transport=httpx.MockTransport(handler),
    )
    resp = client.generate("Hi?", [make_chunk("products/Carllm.md", text="Basic")])

    assert resp.text == "ok"
    assert attempts == 3
    assert sleeps == [pytest.approx(1.25), pytest.approx(1.0)]
    lines = guard.ledger_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["estimated"] is False


@pytest.mark.parametrize("status_code", [502, 504, 522])
def test_ambiguous_gateway_5xx_never_retries_and_records_estimated_even_without_policy(
    tmp_path: Path, status_code: int
) -> None:
    calls = 0

    def handler(_req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status_code, text=BODY_SENTINEL)

    guard = _make_guard(tmp_path)
    # Default constructor (retry_policy=None, circuit_breaker=None) still records estimated=True.
    client_default = AnthropicClient(
        api_key=TEST_CREDENTIAL,
        model="claude-haiku-5-5",
        api_base_url="https://api.anthropic.com",
        api_version="2023-06-01",
        timeout_seconds=5.0,
        max_output_tokens=1024,
        cost_guard=guard,
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(GenerationError, match=str(status_code)):
        client_default.generate("Hi?", [make_chunk("products/Carllm.md", text="Basic")])
    assert calls == 1
    entries = [json.loads(line) for line in guard.ledger_path.read_text("utf-8").splitlines()]
    assert len(entries) == 1
    assert entries[0]["estimated"] is True


def test_read_timeout_never_retries_even_with_retry_policy(tmp_path: Path) -> None:
    calls = 0

    def handler(_req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("slow")

    guard = _make_guard(tmp_path)
    client = AnthropicClient(
        api_key=TEST_CREDENTIAL,
        model="claude-haiku-5-5",
        api_base_url="https://api.anthropic.com",
        api_version="2023-06-01",
        timeout_seconds=5.0,
        max_output_tokens=1024,
        cost_guard=guard,
        retry_policy=RetryPolicy(max_attempts=3),
        sleep=lambda _s: None,
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(GenerationError, match="ReadTimeout"):
        client.generate("Hi?", [make_chunk("products/Carllm.md", text="Basic")])
    assert calls == 1
    entries = [json.loads(line) for line in guard.ledger_path.read_text("utf-8").splitlines()]
    assert len(entries) == 1 and entries[0]["estimated"] is True


def test_circuit_breaker_opens_fails_fast_and_releases_half_open_on_neutral_outcomes(
    tmp_path: Path,
) -> None:
    now = [0.0]
    mode: list[object] = ["503"]
    http_calls = 0

    def handler(_req: httpx.Request) -> httpx.Response:
        nonlocal http_calls
        http_calls += 1
        action = mode[0]
        if action == "503":
            return httpx.Response(503)
        if action == "400":
            return httpx.Response(400)
        if action == "401":
            return httpx.Response(401)
        if action == "kb":
            raise KeyboardInterrupt
        return _ok_response()

    cb = CircuitBreaker(
        component="anthropic",
        failure_threshold=2,
        recovery_timeout_seconds=10.0,
        half_open_max_calls=1,
        clock=lambda: now[0],
    )
    guard = _make_guard(tmp_path)
    client = AnthropicClient(
        api_key=TEST_CREDENTIAL,
        model="claude-haiku-5-5",
        api_base_url="https://api.anthropic.com",
        api_version="2023-06-01",
        timeout_seconds=5.0,
        max_output_tokens=1024,
        cost_guard=guard,
        circuit_breaker=cb,
        transport=httpx.MockTransport(handler),
    )
    chunk = make_chunk("products/Carllm.md", text="Basic")

    # 2 failures open the breaker.
    for _ in range(2):
        with pytest.raises(GenerationError):
            client.generate("Hi?", [chunk])
    assert cb.state == "open"
    before = http_calls
    with pytest.raises(CircuitOpenError):
        client.generate("Hi?", [chunk])
    assert http_calls == before

    # Advance past recovery timeout -> half_open. Neutral outcomes must release the slot!
    now[0] += 10.0

    # 1. BudgetExceededError in half_open releases slot.
    tight_guard = CostGuard(
        pricing=load_pricing(ROOT / "configs/pricing.yaml"),
        ledger_path=tmp_path / "tight.jsonl",
        max_budget_usd=0.00001,
        max_cost_per_query_usd=0.00001,
    )
    tight_client = AnthropicClient(
        api_key=TEST_CREDENTIAL,
        model="claude-haiku-5-5",
        api_base_url="https://api.anthropic.com",
        api_version="2023-06-01",
        timeout_seconds=5.0,
        max_output_tokens=1024,
        cost_guard=tight_guard,
        circuit_breaker=cb,
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(BudgetExceededError):
        tight_client.generate("Hi?", [chunk])

    # 2. HTTP 400 in half_open releases slot.
    mode[0] = "400"
    with pytest.raises(GenerationError, match="400"):
        client.generate("Hi?", [chunk])

    # 3. HTTP 401 in half_open releases slot.
    mode[0] = "401"
    with pytest.raises(GenerationError, match="401"):
        client.generate("Hi?", [chunk])

    # 4. KeyboardInterrupt in half_open releases slot (and records estimated).
    mode[0] = "kb"
    with pytest.raises(KeyboardInterrupt):
        client.generate("Hi?", [chunk])

    # 5. Next probe is still admitted and succeeds -> breaker closes!
    mode[0] = "ok"
    resp = client.generate("Hi?", [chunk])
    assert resp.text == "ok"
    final_state: str = cb.state
    assert final_state == "closed"


@pytest.mark.parametrize("fault", [500, 529, "connect_error"])
def test_retries_500_529_and_connect_error_and_logs_retry_event(
    tmp_path: Path, fault: int | str, caplog: pytest.LogCaptureFixture
) -> None:
    import logging

    attempts = 0

    def handler(_req: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            if fault == "connect_error":
                raise httpx.ConnectError("refused")
            assert isinstance(fault, int)
            return httpx.Response(fault)
        return _ok_response()

    guard = _make_guard(tmp_path)
    client = AnthropicClient(
        api_key=TEST_CREDENTIAL,
        model="claude-haiku-5-5",
        api_base_url="https://api.anthropic.com",
        api_version="2023-06-01",
        timeout_seconds=5.0,
        max_output_tokens=1024,
        cost_guard=guard,
        retry_policy=RetryPolicy(max_attempts=2, base_delay_seconds=0.1, max_delay_seconds=1.0),
        sleep=lambda _s: None,
        transport=httpx.MockTransport(handler),
    )
    with caplog.at_level(logging.WARNING):
        resp = client.generate("Hi?", [make_chunk("products/Carllm.md", text="Basic")])
    assert resp.text == "ok"
    assert attempts == 2
    assert any(rec.msg == "resilience.retry" for rec in caplog.records)


def test_budget_recheck_stops_retry_when_budget_exhausted_between_attempts(tmp_path: Path) -> None:
    guard = _make_guard(tmp_path)
    calls = 0

    def handler(_req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        # Simulate external spend exhausting budget before attempt 2.
        guard.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        guard.ledger_path.write_text('{"cost_usd": 5.0}\n', encoding="utf-8")
        return httpx.Response(503)

    client = AnthropicClient(
        api_key=TEST_CREDENTIAL,
        model="claude-haiku-5-5",
        api_base_url="https://api.anthropic.com",
        api_version="2023-06-01",
        timeout_seconds=5.0,
        max_output_tokens=1024,
        cost_guard=guard,
        retry_policy=RetryPolicy(max_attempts=3, base_delay_seconds=0.1, max_delay_seconds=1.0),
        sleep=lambda _s: None,
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(BudgetExceededError):
        client.generate("Hi?", [make_chunk("products/Carllm.md", text="Basic")])
    assert calls == 1


@pytest.mark.parametrize(
    ("case", "expected_terminal", "expected_exc"),
    [
        ("502", "failure", GenerationError),
        ("read_timeout", "failure", GenerationError),
        ("malformed_200", "failure", GenerationError),
        ("local_protocol", "release", GenerationError),
        ("proxy_error", "release", GenerationError),
        ("pre_ledger_err", "release", CostLedgerError),
        ("post_ledger_err", "success", CostLedgerError),
    ],
)
def test_spy_breaker_exact_terminal_action_across_outcome_table(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    expected_terminal: str,
    expected_exc: type[Exception],
) -> None:
    events: list[str] = []

    class _SpyBreaker(CircuitBreaker):
        def allow_request(self) -> int:
            events.append("allow")
            return super().allow_request()

        def record_success(self, generation: int | None = None) -> None:
            events.append("success")
            super().record_success(generation)

        def record_failure(self, generation: int | None = None) -> None:
            events.append("failure")
            super().record_failure(generation)

        def release(self, generation: int | None = None) -> None:
            events.append("release")
            super().release(generation)

    def handler(_req: httpx.Request) -> httpx.Response:
        if case == "502":
            return httpx.Response(502)
        if case == "read_timeout":
            raise httpx.ReadTimeout("slow")
        if case == "malformed_200":
            return httpx.Response(200, text="{bad")
        if case == "local_protocol":
            raise httpx.LocalProtocolError("bad")
        if case == "proxy_error":
            raise httpx.ProxyError("proxy")
        return _ok_response()

    guard = _make_guard(tmp_path)
    if case == "pre_ledger_err":
        monkeypatch.setattr(
            guard, "check_budget", lambda *_a, **_kw: (_ for _ in ()).throw(CostLedgerError("ro"))
        )
    elif case == "post_ledger_err":
        monkeypatch.setattr(
            guard, "record_usage", lambda *_a, **_kw: (_ for _ in ()).throw(CostLedgerError("disk"))
        )

    client = AnthropicClient(
        api_key=TEST_CREDENTIAL,
        model="claude-haiku-5-5",
        api_base_url="https://api.anthropic.com",
        api_version="2023-06-01",
        timeout_seconds=5.0,
        max_output_tokens=1024,
        cost_guard=guard,
        circuit_breaker=_SpyBreaker(component="anthropic"),
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(expected_exc):
        client.generate("Hi?", [make_chunk("products/Carllm.md", text="Basic")])
    assert events == ["allow", expected_terminal]
