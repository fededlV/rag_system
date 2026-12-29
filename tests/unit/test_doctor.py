"""`rag doctor` against local fake servers (S2.2, S2.3, S5.2, S5.3)."""

import json
import platform
import socket
import threading
import time
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from rag_system.cli.main import app
from tests.unit.conftest import YAML, write_yaml

SENTINEL = "sentinel-3f9a1c"
TIMEOUT = 0.3

pytestmark = pytest.mark.usefixtures("workdir")


class FakeQdrant(ThreadingHTTPServer):
    """Answers like a healthy Qdrant until a test changes its attributes."""

    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.paths: list[str] = []
        self.ready_status = 200
        self.body = json.dumps({"title": "qdrant", "version": "1.20.4"}).encode()
        self.before_answer: Callable[[Handler], None] = lambda handler: None
        self.stopping = threading.Event()

    def handle_error(self, request: object, client_address: object) -> None:
        """Ignore clients that disconnect, instead of printing a traceback."""


class Handler(BaseHTTPRequestHandler):
    server: FakeQdrant

    def do_GET(self) -> None:
        self.server.paths.append(self.path)
        self.server.before_answer(self)
        self.send_response(self.server.ready_status if self.path == "/readyz" else 200)
        self.end_headers()
        self.wfile.write(b"" if self.path == "/readyz" else self.server.body)

    def log_message(self, format: str, *args: object) -> None:
        """Keep the test output clean."""


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeQdrant]:
    with FakeQdrant() as server:
        # The default interval would add up to half a second to the end of each test.
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        monkeypatch.setenv("RAG_QDRANT__URL", f"http://127.0.0.1:{server.server_port}")
        yield server
        server.stopping.set()
        server.shutdown()
        # The probe can outlive the command, and its logs would reach the test that runs next.
        for thread in threading.enumerate():
            if thread.name.endswith("(run)"):
                thread.join(timeout=10)
                assert not thread.is_alive()


def doctor() -> Result:
    result = CliRunner().invoke(app, ["doctor"])
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert "Traceback" not in result.output
    assert SENTINEL not in result.output
    return result


def failure(result: Result) -> str:
    [line] = [line for line in result.stdout.splitlines() if line.startswith("FAIL")]
    return line


def test_healthy_environment_is_ok(server: FakeQdrant, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", SENTINEL)

    result = doctor()

    assert result.exit_code == 0
    lines = result.stdout.splitlines()
    assert [line.split()[:2] for line in lines] == [
        ["OK", "Python"],
        ["OK", "Configuration"],
        ["OK", "Qdrant"],
    ]
    assert "1.20.4" in lines[2]


def test_proxy_variables_do_not_divert_the_check(
    server: FakeQdrant, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("NO_PROXY", "")

    assert doctor().exit_code == 0


def test_stopped_server_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        port = unused.getsockname()[1]
    monkeypatch.setenv("RAG_QDRANT__URL", f"http://127.0.0.1:{port}")

    result = doctor()

    assert result.exit_code == 1
    assert "Qdrant" in failure(result)
    assert "cannot connect" in failure(result)
    assert "docker compose up" in failure(result)


def test_server_that_is_not_ready_fails(server: FakeQdrant) -> None:
    server.ready_status = 503

    result = doctor()

    assert result.exit_code == 1
    assert "not ready" in failure(result)
    assert "503" in failure(result)
    assert "`docker compose" in failure(result)


def hang(handler: Handler) -> None:
    time.sleep(TIMEOUT + 3)


def drip(handler: Handler) -> None:
    """Send a byte often enough to never reach a timeout that is counted per read."""
    handler.wfile.write(b"HTTP/1.0 200 OK\r\nX-Slow: ")
    for _ in range(40):
        handler.wfile.write(b"a")
        if handler.server.stopping.wait(TIMEOUT / 3):
            break


@pytest.mark.parametrize("behavior", [hang, drip])
def test_unresponsive_server_fails_before_the_deadline(
    server: FakeQdrant, monkeypatch: pytest.MonkeyPatch, behavior: Callable[[Handler], None]
) -> None:
    # Only here: a short timeout would make the other tests fail on a busy machine.
    monkeypatch.setenv("RAG_QDRANT__TIMEOUT_SECONDS", str(TIMEOUT))
    server.before_answer = behavior
    started = time.monotonic()

    result = doctor()

    assert time.monotonic() - started < TIMEOUT + 2
    assert result.exit_code == 1
    assert "no answer" in failure(result)
    assert "`docker compose" in failure(result)


@pytest.mark.parametrize(
    ("version", "code"),
    [("1.15.2", 1), ("1.15.3", 1), ("1.9.0", 1), ("0.99.99", 1), ("1.16.0", 0), ("2.0.0", 0)],
)
def test_minimum_version(server: FakeQdrant, version: str, code: int) -> None:
    server.body = json.dumps({"version": version}).encode()

    result = doctor()

    assert result.exit_code == code
    if code:
        assert version in failure(result)
        assert "1.16.0" in failure(result)
        assert "`docker compose" in failure(result)


@pytest.mark.parametrize(
    "body",
    [
        SENTINEL.encode(),
        json.dumps([SENTINEL]).encode(),
        json.dumps({"version": SENTINEL}).encode(),
        json.dumps({"version": 1}).encode(),
        b"{}",
        b"\xff",
    ],
)
def test_answer_that_is_not_from_qdrant_fails(server: FakeQdrant, body: bytes) -> None:
    server.body = body

    result = doctor()

    assert result.exit_code == 1
    assert "not a Qdrant answer" in failure(result)


def test_wrong_python_version_fails(server: FakeQdrant, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platform, "python_version", lambda: "3.13.1")

    result = doctor()

    assert result.exit_code == 1
    assert "Python" in failure(result)
    assert "3.13.1" in failure(result)
    assert "3.12" in failure(result)
    assert "OK Qdrant" in result.stdout

    monkeypatch.setenv("RAG_LOG_LEVEL", SENTINEL)
    assert doctor().exit_code == 2


@pytest.mark.parametrize(
    ("text", "variables", "dotenv", "named"),
    [
        (YAML + f"unknown: {SENTINEL}\n", {}, "", "unknown"),
        (YAML, {"RAG_UNKNOWN": SENTINEL}, "", "RAG_UNKNOWN"),
        (YAML, {}, f"RAG_UNKNOWN={SENTINEL}\n", "RAG_UNKNOWN"),
        (YAML, {}, "RAG_LOG_LEVEL=INFO\nRAG_LOG_LEVEL__EXTRA=1\n", "RAG_LOG_LEVEL__EXTRA"),
        (YAML, {"RAG_QDRANT__URL": f"ftp://{SENTINEL}"}, "", "qdrant.url"),
        (YAML, {"RAG_QDRANT__TIMEOUT_SECONDS": "0"}, "", "qdrant.timeout_seconds"),
        (YAML, {"RAG_LOG_LEVEL": SENTINEL}, "", "log_level"),
        (YAML, {"RAG_CONFIG_FILE": "missing.yaml"}, "", "missing.yaml"),
        (f"key: [{SENTINEL}\n", {}, "", "configs/settings.yaml"),
    ],
)
def test_invalid_configuration_exits_2_without_network(
    server: FakeQdrant,
    workdir: Path,
    monkeypatch: pytest.MonkeyPatch,
    text: str,
    variables: dict[str, str],
    dotenv: str,
    named: str,
) -> None:
    write_yaml(workdir, text)
    (workdir / ".env").write_text(dotenv, encoding="utf-8")
    for name, value in variables.items():
        monkeypatch.setenv(name, value)

    result = doctor()

    assert result.exit_code == 2
    assert named in result.stderr
    assert server.paths == []
