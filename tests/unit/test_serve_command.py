"""`rag serve`: exit codes, Uvicorn options, privacy of its output, and signals.

Covers S1.3, S6.3, and S8.4. The last two use a real process.
"""

import json
import logging
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import closing, suppress
from pathlib import Path
from queue import SimpleQueue
from typing import Any

import httpx
import pytest
import typer
import uvicorn
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from rag_system.api.app import SHUTDOWN_GRACE_SECONDS, create_app
from rag_system.cli import main as cli_main
from rag_system.cli import serve
from rag_system.config import load_settings
from rag_system.domain.errors import RerankerError, VectorStoreError
from rag_system.domain.models import Role
from rag_system.resilience.reservations import ReservationStore
from rag_system.retrieval.model_files import ModelFilesError
from rag_system.security.api_keys import ApiKeyStore
from tests.serve_launcher import BLOCKED_FILE, FAILURE
from tests.unit.test_query_pipeline import ROOT, System

MARKER = "sentinel3f9a1c"
LEDGER = Path(".rag/cost_ledger.jsonl")
STORE = Path(".rag/cost_ledger.jsonl.reservations.sqlite3")
KEYS = Path(".rag/api_keys.json")
LIMIT_SECONDS = 10.0


@pytest.fixture(autouse=True)
def project(workdir: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A valid project on a free port, whose process state is restored after each test."""
    shutil.copy(ROOT / "configs/pricing.yaml", workdir / "configs/pricing.yaml")
    with closing(socket.create_server(("127.0.0.1", 0))) as probe:
        monkeypatch.setenv("RAG_API__PORT", str(probe.getsockname()[1]))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-key")
    # Nothing can reach the real API, even by mistake.
    monkeypatch.setenv("RAG_GENERATION__API_BASE_URL", "http://127.0.0.1:1")
    LEDGER.parent.mkdir()
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    signals = {number: signal.getsignal(number) for number in (signal.SIGINT, signal.SIGTERM)}
    yield workdir
    for number, handler in signals.items():
        signal.signal(number, handler)
    root.handlers[:] = handlers
    root.setLevel(level)
    logging.captureWarnings(False)


class Exited(BaseException):
    """Replaces the end of the process, which no handler can catch."""


@pytest.fixture
def servers(monkeypatch: pytest.MonkeyPatch) -> list[uvicorn.Server]:
    """The servers that ran, which neither listen nor end the process."""
    found: list[uvicorn.Server] = []

    def run(server: uvicorn.Server, sockets: Any = None) -> None:
        server.started = True
        found.append(server)

    def leave() -> None:
        raise Exited

    monkeypatch.setattr(uvicorn.Server, "run", run)
    monkeypatch.setattr(serve, "_leave", leave)
    return found


def create_key(role: Role = Role.ADMIN) -> str:
    return ApiKeyStore(KEYS).create("web", role)


# Exit codes


def unknown_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RAG_GENERATION__MODEL", "unknown")


def invalid_port(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RAG_API__PORT", "0")


def damaged_pricing(_: pytest.MonkeyPatch) -> None:
    Path("configs/pricing.yaml").write_text("{")


def missing_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY")


def missing_model(_: pytest.MonkeyPatch) -> None: ...


def damaged_model(_: pytest.MonkeyPatch) -> None:
    Path(".models").write_text("x")


def damaged_ledger(_: pytest.MonkeyPatch) -> None:
    LEDGER.write_text("{")


def damaged_reservations(_: pytest.MonkeyPatch) -> None:
    STORE.write_bytes(b"garbage" * 1000)


def write_keys(change: Callable[[list[Any]], Any]) -> None:
    create_key()
    KEYS.write_text(json.dumps(change(json.loads(KEYS.read_text()))))


def malformed_keys(_: pytest.MonkeyPatch) -> None:
    write_keys(lambda keys: {})


def unknown_role(_: pytest.MonkeyPatch) -> None:
    write_keys(lambda keys: [{**keys[0], "role": "root"}])


def duplicate_ids(_: pytest.MonkeyPatch) -> None:
    write_keys(lambda keys: keys * 2)


def open_permissions(_: pytest.MonkeyPatch) -> None:
    create_key()
    KEYS.chmod(0o640)


def unreadable_keys(_: pytest.MonkeyPatch) -> None:
    KEYS.mkdir()


@pytest.mark.parametrize(
    ("setup", "code", "message"),
    [
        (invalid_port, 2, "FAIL Configuration"),
        (damaged_pricing, 2, "FAIL Pricing"),
        (unknown_model, 2, "FAIL Pricing"),
        (missing_key, 1, "FAIL ANTHROPIC_API_KEY"),
        (missing_model, 1, "rag download-models"),
        (damaged_model, 1, "FAIL"),
        (damaged_ledger, 1, "cost_ledger.jsonl"),
        (damaged_reservations, 1, "reservation store"),
        (malformed_keys, 1, "FAIL API keys"),
        (unknown_role, 1, "FAIL API keys"),
        (duplicate_ids, 1, "FAIL API keys"),
        (open_permissions, 1, "FAIL API keys"),
        (unreadable_keys, 1, "FAIL API keys"),
    ],
)
def test_an_unusable_part_prevents_the_start(
    servers: list[uvicorn.Server],
    monkeypatch: pytest.MonkeyPatch,
    setup: Callable[[pytest.MonkeyPatch], None],
    code: int,
    message: str,
) -> None:
    setup(monkeypatch)

    result = CliRunner().invoke(cli_main.app, ["serve"])

    assert (result.exit_code, result.stdout, servers) == (code, "", [])
    assert message in result.stderr
    assert "Traceback" not in result.stderr


def start(system: System) -> int:
    """Return the exit code of a start over fakes, or 0 if the server ran until its end."""
    try:
        cli_main.run_service(system.factories())
    except typer.Exit as error:
        return error.exit_code
    except Exited:
        return 0
    raise AssertionError("the service returned")


@pytest.mark.parametrize(
    ("error", "message"),
    [(ModelFilesError("static"), "FAIL static"), (RuntimeError(MARKER), "FAIL RuntimeError")],
)
def test_a_model_that_fails_to_load_prevents_the_start(
    servers: list[uvicorn.Server],
    capsys: pytest.CaptureFixture[str],
    error: Exception,
    message: str,
) -> None:
    system = System()
    system.encoder_error = error

    assert (start(system), servers) == (1, [])
    output = capsys.readouterr()
    assert output.out == ""
    assert message in output.err.splitlines()
    assert MARKER not in output.err


def test_a_used_port_has_a_static_message(capsys: pytest.CaptureFixture[str]) -> None:
    port = load_settings().api.port
    with closing(socket.create_server(("127.0.0.1", port))):
        assert start(System()) == 1

    output = capsys.readouterr()
    assert output.out == ""
    [message] = [line for line in output.err.splitlines() if line.startswith("FAIL")]
    assert "api.host" in message and "api.port" in message
    assert str(port) not in message


# Start


def test_the_server_has_safe_options_and_loaded_models(
    servers: list[uvicorn.Server], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RAG_RETRIEVAL__RERANKER__ENABLED", "true")
    monkeypatch.setenv("WEB_CONCURRENCY", "4")
    system = System()

    assert start(system) == 0

    [server] = servers
    config = server.config
    assert (config.host, config.port) == ("127.0.0.1", load_settings().api.port)
    assert (config.workers, config.should_reload, config.log_config) == (1, False, None)
    assert (config.proxy_headers, config.access_log, config.server_header) == (False,) * 3
    assert system.steps == ["encoder", "reranker"]
    assert (system.embedder.loaded, system.ranker.loaded) == (1, 1)


def test_the_service_starts_without_qdrant_and_without_the_reranker(
    servers: list[uvicorn.Server], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RAG_RETRIEVAL__RERANKER__ENABLED", "true")
    system = System()

    def fail(*_: object) -> None:
        raise VectorStoreError("down")

    def fail_load() -> None:
        raise RerankerError("x")

    monkeypatch.setattr(system.index, "point_ids", fail)
    monkeypatch.setattr(system.ranker, "load", fail_load)

    assert start(system) == 0
    assert len(servers) == 1


@pytest.mark.parametrize("state", ["none", "revoked", "active"])
def test_a_start_without_active_keys_logs_a_warning(
    servers: list[uvicorn.Server], capsys: pytest.CaptureFixture[str], state: str
) -> None:
    if state != "none":
        key_id = create_key().split("_")[1]
        if state == "revoked":
            ApiKeyStore(KEYS).revoke(key_id)

    assert start(System()) == 0

    events = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    warnings = [(item["event"], item["level"]) for item in events]
    no_build = ("api.web_missing", "WARNING")  # The directory of the test has none.
    no_keys = [] if state == "active" else [("api.no_active_keys", "WARNING")]
    assert warnings == [*no_keys, no_build]


def test_the_shutdown_fits_in_its_limit() -> None:
    assert SHUTDOWN_GRACE_SECONDS + serve.EXIT_MARGIN_SECONDS < LIMIT_SECONDS


def test_the_service_and_the_server_share_one_grace() -> None:
    system = System()
    app = create_app(load_settings(), system.pipeline(), shutdown_grace_seconds=5)
    with TestClient(app):
        for _ in range(load_settings().api.max_concurrent_queries):
            assert app.state.queries._slots.acquire(blocking=False)
        # The server already waited for its connections.
        app.state.shutdown_started = started = time.monotonic() - 5

    assert time.monotonic() - started < 5 + 3


# A real process


class Service:
    """A process of the launcher, which writes its output to files."""

    def __init__(self, workdir: Path, *options: str) -> None:
        self._files = [workdir / "stdout", workdir / "stderr"]
        with self._files[0].open("wb") as out, self._files[1].open("wb") as err:
            self.process = subprocess.Popen(  # noqa: S603
                [sys.executable, "-m", "tests.serve_launcher", *options],
                cwd=workdir,
                env={**os.environ, "PYTHONPATH": f"{ROOT}:{ROOT / 'src'}"},
                stdout=out,
                stderr=err,
            )
        self.port = load_settings().api.port
        self.client = httpx.Client(
            base_url=f"http://127.0.0.1:{self.port}",
            headers={"Authorization": f"Bearer {create_key()}"},
            timeout=30,
            trust_env=False,
        )
        self.wait_until(lambda: self.output()[0] != "")

    def output(self) -> tuple[str, str]:
        out, err = (path.read_text() for path in self._files)
        return out, err

    def wait_until(self, condition: Callable[[], bool]) -> None:
        deadline = time.monotonic() + 30
        while not condition():
            assert self.process.poll() is None, self.output()[1]
            assert time.monotonic() < deadline
            time.sleep(0.02)

    def post_in_background(self, path: str, **options: Any) -> SimpleQueue[httpx.Response]:
        """Return a queue that gets the answer, if there is one."""
        answers: SimpleQueue[httpx.Response] = SimpleQueue()

        def post() -> None:
            method = "POST" if "json" in options else "GET"
            with suppress(httpx.HTTPError, RuntimeError):  # The shutdown closes the connection.
                answers.put(self.client.request(method, path, **options))

        threading.Thread(target=post, daemon=True).start()
        return answers

    def stop(self, number: signal.Signals) -> tuple[int, float]:
        """Return the exit code, and the seconds since the signal."""
        started = time.monotonic()
        self.process.send_signal(number)
        code = self.process.wait(timeout=30)
        return code, time.monotonic() - started


@pytest.fixture
def run(workdir: Path) -> Iterator[Callable[..., Service]]:
    services: list[Service] = []

    def create(*options: str) -> Service:
        services.append(Service(workdir, *options))
        return services[-1]

    yield create
    for service in services:
        service.client.close()
        service.process.kill()
        service.process.wait()


def test_the_marker_is_in_no_output_trace_or_answer(
    run: Callable[..., Service], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RAG_LOG_LEVEL", "DEBUG")
    service = run("--fake", "encoder", "--fake", "store", "--fake", "llm")
    client = service.client
    query = "/v1/query"

    responses = [
        client.post(query, json={"question": f"What is {MARKER}?"}),
        client.post(query, json={"question": f"{FAILURE} {MARKER}"}),
        client.post(query, json={"question": [MARKER]}),
        client.post(query, json={"question": "a", MARKER: MARKER}),
        client.post(query, json={"question": "a"}, headers={"X-Role": MARKER, MARKER: MARKER}),
        client.post(query, json={"question": "a"}, headers={"Authorization": f"Bearer {MARKER}"}),
        client.get(f"/{MARKER}", params={MARKER: MARKER}),
        client.get("/v1/traces", params={"role": MARKER}),
        client.get("/v1/traces", params={MARKER: "a"}),
        client.get(f"/v1/evals/{MARKER}"),
        client.request(MARKER, query),
        client.request(MARKER, f"/{MARKER}"),
        client.get("/health", headers={"X-Request-ID": MARKER}),
    ]
    with socket.create_connection(("127.0.0.1", service.port), timeout=10) as raw:
        raw.sendall(f"{MARKER}\r\n\r\n".encode())
        malformed = raw.recv(65536).decode()
    traces = client.get("/v1/traces").json()["items"]
    code, elapsed = service.stop(signal.SIGTERM)

    statuses = [response.status_code for response in responses]
    assert statuses == [200, 500, 422, 422, 200, 401, 404, 422, 422, 404, 405, 404, 200]
    for response in responses:
        assert MARKER not in response.text + str(response.headers)
        assert "server" not in response.headers
    assert malformed.startswith("HTTP/1.1 400") and MARKER not in malformed
    assert [item["error_type"] for item in traces] == [None, "RuntimeError", None]
    assert code == 0
    assert elapsed < 5  # Nothing was running.
    out, err = service.output()
    assert out == f"Listening on http://127.0.0.1:{service.port}\n"
    assert MARKER not in err
    # On some machines, the native code of ONNX Runtime warns about the hardware by itself.
    own = [line for line in err.splitlines() if "[W:onnxruntime:" not in line]
    lines = [json.loads(line) for line in own]
    assert "uvicorn.error" in {line["logger"] for line in lines}
    requests = [line["fields"] for line in lines if line["event"] == "api.request"]
    # The last one reads the traces.
    assert len(requests) == len(responses) + 1
    for path in Path(".rag").iterdir():
        assert MARKER.encode() not in path.read_bytes()


@pytest.mark.parametrize("number", [signal.SIGINT, signal.SIGTERM])
def test_a_signal_ends_the_process_while_its_work_is_blocked(
    run: Callable[..., Service],
    workdir: Path,
    monkeypatch: pytest.MonkeyPatch,
    number: signal.Signals,
) -> None:
    document = workdir / "knowledge-base/products/Carllm.md"
    document.parent.mkdir(parents=True)
    document.write_text("# Carllm\nBasic Tier: $2,000/month\n", encoding="utf-8")
    # An API that accepts the paid call and never answers it.
    with closing(socket.create_server(("127.0.0.1", 0))) as api:
        api.settimeout(20)
        address = f"http://127.0.0.1:{api.getsockname()[1]}"
        monkeypatch.setenv("RAG_GENERATION__API_BASE_URL", address)
        options = ("--fake", "encoder", "--fake", "store", "--block", "ingestion", "--grace", "1")
        service = run(*options)
        answers = service.post_in_background("/v1/query", json={"question": "What is Carllm?"})
        connection, _ = api.accept()
        assert service.client.post("/v1/ingest").status_code == 202
        service.wait_until(BLOCKED_FILE.exists)

        with connection:
            code, elapsed = service.stop(number)

    answer = answers.get(timeout=5)
    assert (answer.status_code, answer.json()["code"]) == (500, "internal_error")
    assert answer.headers["X-Request-ID"] == answer.json()["request_id"]
    assert code == 0
    assert 1 <= elapsed < 1 + serve.EXIT_MARGIN_SECONDS + 1
    with pytest.raises(httpx.ConnectError):
        service.client.get("/health")
    assert not LEDGER.exists()
    with ReservationStore(LEDGER).exclusive(create=False) as section:
        assert section is not None
        assert section.reserved_call_count == 1
        assert section.reserved_usd > 0


def test_a_blocked_thread_of_the_framework_does_not_delay_the_exit(
    run: Callable[..., Service],
) -> None:
    """The event loop waits for these threads without a limit when it closes."""
    service = run("--fake", "encoder", "--fake", "store", "--block", "index", "--grace", "1")
    service.post_in_background("/ready")
    service.wait_until(BLOCKED_FILE.exists)

    code, elapsed = service.stop(signal.SIGTERM)

    assert code == 0
    assert elapsed < 1 + serve.EXIT_MARGIN_SECONDS + 1
