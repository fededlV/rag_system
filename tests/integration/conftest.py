"""Shared fixtures. Every test works on its own collection, never on the development one."""

import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest
from qdrant_client import QdrantClient
from typer.testing import CliRunner

from rag_system.cli import main as cli_main
from rag_system.config import QdrantSettings, load_settings
from rag_system.domain.models import Role
from rag_system.retrieval.qdrant_store import QdrantStore, create_client
from tests.fake_anthropic import FakeAnthropic

ROOT = Path(__file__).resolve().parents[2]
START_SECONDS = 60


@pytest.fixture(autouse=True)
def hide_the_model_files(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Make a test that forgets its fake encoder fail here too, and not only in CI (S9.1)."""
    if request.node.get_closest_marker("model") is None:
        monkeypatch.setenv("RAG_EMBEDDING__CACHE_DIR", str(tmp_path / "no-model-files"))


@pytest.fixture(autouse=True)
def isolate_anthropic_and_ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Block accidental live Anthropic calls and isolate the ledger in all integration tests."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-integration-dummy")
    monkeypatch.setenv("RAG_GENERATION__API_BASE_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("RAG_BUDGET__LEDGER_PATH", str(tmp_path / "cost_ledger.jsonl"))
    monkeypatch.setenv("RAG_RESILIENCE__CACHE__PATH", str(tmp_path / "response_cache.sqlite3"))
    monkeypatch.setenv("RAG_EVALUATION__STORE_PATH", str(tmp_path / "eval.sqlite3"))
    monkeypatch.setenv("RAG_API__KEYS_PATH", str(tmp_path / "api_keys.json"))


@pytest.fixture
def qdrant_settings() -> QdrantSettings:
    """The local Qdrant with a unique prefix for the name of the collection."""
    settings = load_settings().qdrant
    return settings.model_copy(update={"collection_prefix": f"test_{uuid.uuid4().hex}"})


@pytest.fixture
def client(qdrant_settings: QdrantSettings) -> Iterator[QdrantClient]:
    """A direct client, which deletes only the collections of this test at the end."""
    client = create_client(qdrant_settings)
    yield client
    for collection in client.get_collections().collections:
        if collection.name.startswith(qdrant_settings.collection_prefix):
            client.delete_collection(collection.name)
    client.close()


@pytest.fixture
def store(client: QdrantClient, qdrant_settings: QdrantSettings) -> QdrantStore:
    return QdrantStore(client, qdrant_settings)


HOSTILE_ANSWER = """first line
second line

# A heading

<script>window.hostile = true</script>

<img src="x" onerror="window.hostile = true">

![a picture](https://evil.test/a.png) [a link](javascript:window.hostile=true)

> <https://evil.test>"""
MARKED_ANSWERS = {"hostile-marker": HOSTILE_ANSWER, "long-marker": "x" * 200}


class NumberedAnthropic(FakeAnthropic):
    """Gives each answer the number of its request, and can leave out the citations.

    A question with a key of `MARKED_ANSWERS` gets that text, and one with `uncited-marker` gets
    no citations.
    """

    cites = True

    def respond(self, path: str, content: bytes) -> tuple[int, dict[str, Any]]:
        status, body = super().respond(path, content)
        question = str(json.loads(content)["messages"][0]["content"][-1])
        text = next((text for marker, text in MARKED_ANSWERS.items() if marker in question), None)
        for block in body.get("content", ()):
            block["text"] = text or f"Answer {len(self.generations)}."
            if not self.cites or "uncited-marker" in question:
                block["citations"] = []
        return status, body


class ApiService:
    """A real process of `rag serve`, whose only fake resource is the encoder."""

    def __init__(
        self, workdir: Path, anthropic: NumberedAnthropic, set_variable: Callable[[str, str], None]
    ) -> None:
        self.anthropic = anthropic
        self._workdir = workdir
        self._set_variable = set_variable
        self._clients: list[httpx.Client] = []
        self._start()

    @property
    def trace_store(self) -> Path:
        return load_settings().evaluation.store_path

    def create_key(self, role: Role) -> str:
        """Create a key with the command, as an operator does."""
        result = CliRunner().invoke(
            cli_main.app, ["api-key", "create", "--client", "e2e", "--role", role.value]
        )
        assert result.exit_code == 0, result.stderr
        return result.stdout.strip()

    def client(self, key: str | None = None) -> httpx.Client:
        client = httpx.Client(
            base_url=f"http://127.0.0.1:{load_settings().api.port}",
            headers={} if key is None else {"Authorization": f"Bearer {key}"},
            timeout=30,
            trust_env=False,
        )
        self._clients.append(client)
        return client

    def ingest(self) -> None:
        """Index the corpus with the service."""
        admin = self.client(self.create_key(Role.ADMIN))
        assert admin.post("/v1/ingest").status_code == 202
        # Slower than the rate limit of the key.
        self._wait_until(
            lambda: admin.get("/v1/ingest").json().get("state") != "running", interval_seconds=2.5
        )
        status = admin.get("/v1/ingest").json()
        assert status["state"] == "succeeded", status

    def restart(self, **variables: str) -> None:
        """Start a new process with these variables. The index and the files stay."""
        self._stop()
        for name, value in variables.items():
            self._set_variable(name, value)
        self._start()

    def close(self) -> None:
        for client in self._clients:
            client.close()
        self._stop()

    def _start(self) -> None:
        output = self._workdir / "stdout"
        with output.open("wb") as out, (self._workdir / "stderr").open("wb") as err:
            self._process = subprocess.Popen(
                [sys.executable, "-m", "tests.serve_launcher", "--fake", "encoder"],
                cwd=self._workdir,
                env={**os.environ, "PYTHONPATH": f"{ROOT}:{ROOT / 'src'}"},
                stdout=out,
                stderr=err,
            )
        try:
            self._wait_until(lambda: output.stat().st_size > 0)
        except BaseException:
            self._stop()
            raise

    def _stop(self) -> None:
        self._process.kill()
        self._process.wait()

    def _wait_until(self, condition: Callable[[], bool], *, interval_seconds: float = 0.05) -> None:
        deadline = time.monotonic() + START_SECONDS
        while not condition():
            assert self._process.poll() is None, (self._workdir / "stderr").read_text()
            assert time.monotonic() < deadline
            time.sleep(interval_seconds)


@pytest.fixture
def anthropic_server() -> Iterator[tuple[NumberedAnthropic, str]]:
    """A local Messages API and its address."""
    fake = NumberedAnthropic()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            content = self.rfile.read(int(self.headers["Content-Length"]))
            status, body = fake.respond(self.path, content)
            raw = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *_args: object) -> None: ...

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield fake, f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


@pytest.fixture
def service(
    anthropic_server: tuple[NumberedAnthropic, str],
    client: QdrantClient,
    qdrant_settings: QdrantSettings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[ApiService]:
    """The API on a free port, with the real corpus in a collection of this test."""
    _ = client  # Its teardown deletes the collection.
    fake, url = anthropic_server
    # Without the `.env` file of the developer.
    monkeypatch.chdir(tmp_path)
    shutil.copytree(ROOT / "configs", "configs")
    with closing(socket.create_server(("127.0.0.1", 0))) as probe:
        port = probe.getsockname()[1]
    for name, value in {
        "RAG_API__PORT": str(port),
        "RAG_CORPUS_DIR": str(ROOT / "knowledge-base"),
        "RAG_QDRANT__COLLECTION_PREFIX": qdrant_settings.collection_prefix,
        "RAG_EMBEDDING__MODEL": "e5-small",
        # The scores of the fake encoder have no meaning.
        "RAG_RETRIEVAL__MIN_SCORE": "0.0",
        "RAG_GENERATION__API_BASE_URL": url,
    }.items():
        monkeypatch.setenv(name, value)
    service = ApiService(tmp_path, fake, monkeypatch.setenv)
    try:
        service.ingest()
        yield service
    finally:
        service.close()
