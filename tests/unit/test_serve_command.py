"""`rag serve`: exit codes, Uvicorn options, privacy of its output, and signals.

Covers S1.3, S6.3, and S8.4. The last two use a real process.
"""

import json
import logging
import shutil
import signal
import socket
import time
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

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
from rag_system.retrieval.model_files import ModelFilesError
from rag_system.security.api_keys import ApiKeyStore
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
    assert warnings == ([] if state == "active" else [("api.no_active_keys", "WARNING")])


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
