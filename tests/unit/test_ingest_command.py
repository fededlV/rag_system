"""The command `rag ingest`: report, exit codes, and what reaches the output (S4.4, S8)."""

import hashlib
import json
import logging
import re
import warnings
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner, Result

from rag_system.cli import main
from rag_system.cli.main import app
from rag_system.retrieval import model_files, qdrant_store
from tests.fakes import FakeEmbedder, FakeTokenizer

SENTINEL = "sentinel3f9a1c"
SALARY = f"# HR Record\n\n# Ana Diaz\n\n## Summary\n- **Current Salary:** {SENTINEL}\n"
CONTRACT = "# Contract with Acme for Carllm\n**Contract Date:** May 2, 2025\n"


@pytest.fixture(autouse=True)
def restore_logging() -> Iterator[None]:
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    yield
    logging.captureWarnings(False)
    root.handlers[:] = handlers
    root.setLevel(level)


@pytest.fixture
def corpus(workdir: Path) -> Path:
    folder = workdir / "knowledge-base"
    for name, text in (("employees/ana.md", SALARY), ("contracts/acme.md", CONTRACT)):
        (folder / name).parent.mkdir(parents=True)
        (folder / name).write_text(text, encoding="utf-8")
    return folder


class Server:
    """A minimal Qdrant that keeps the points, or fails as a test decides."""

    def __init__(self) -> None:
        self.points: dict[str, Any] = {}
        self.is_created = False
        self.failure: httpx.Response | Exception | None = None
        self.fails_on = ""

    def handle(self, request: httpx.Request) -> httpx.Response:
        operation = f"{request.method} {request.url.path}"
        if self.failure is not None and operation.endswith(self.fails_on):
            if isinstance(self.failure, Exception):
                raise self.failure
            return self.failure
        return httpx.Response(200, json={"result": self._result(request), "status": "ok"})

    def _result(self, request: httpx.Request) -> Any:
        action = request.url.path.split("/", 3)[3:]
        match request.method, action:
            case "GET", ["exists"]:
                return {"exists": self.is_created}
            case "GET", []:
                keyword = {"data_type": "keyword", "points": 0}
                return {
                    "status": "green",
                    "optimizer_status": "ok",
                    "segments_count": 1,
                    "config": {
                        "params": {
                            "vectors": {"dense": {"size": 384, "distance": "Cosine"}},
                            "sparse_vectors": {"sparse": {"modifier": "idf"}},
                        },
                        "hnsw_config": {"m": 16, "ef_construct": 100, "full_scan_threshold": 1},
                        "optimizer_config": {
                            "deleted_threshold": 0.2,
                            "vacuum_min_vector_number": 1000,
                            "default_segment_number": 0,
                            "flush_interval_sec": 5,
                        },
                    },
                    "payload_schema": {"access_level": keyword, "doc_id": keyword},
                }
            case "PUT", []:
                self.is_created = True
                return True
            case "PUT", ["points"]:
                points = json.loads(request.content)["points"]
                self.points |= {point["id"]: point for point in points}
            case "POST", ["points/scroll"]:
                found = [
                    {"id": key, "payload": {"doc_id": point["payload"]["doc_id"]}}
                    for key, point in self.points.items()
                ]
                return {"points": found, "next_page_offset": None}
        return {"operation_id": 1, "status": "completed"}


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Server:
    server = Server()
    create = qdrant_store.create_client
    monkeypatch.setattr(
        qdrant_store,
        "create_client",
        lambda settings: create(settings, transport=httpx.MockTransport(server.handle)),
    )
    return server


@pytest.fixture
def embedder(monkeypatch: pytest.MonkeyPatch) -> FakeEmbedder:
    embedder = FakeEmbedder()
    monkeypatch.setattr(
        main, "_create_encoder", lambda cache_dir, model_key="e5-small": (FakeTokenizer(), embedder)
    )
    return embedder


def ingest() -> Result:
    result = CliRunner().invoke(app, ["ingest"])
    assert SENTINEL not in result.output
    assert "Traceback" not in result.output
    return result


def failure() -> str:
    result = ingest()
    assert result.exit_code == 1
    assert result.stdout == ""
    return result.stderr


@pytest.mark.usefixtures("corpus", "server", "embedder")
def test_report_goes_to_stdout_and_nothing_to_stderr() -> None:
    first, second = ingest(), ingest()

    assert (first.exit_code, first.stderr) == (second.exit_code, second.stderr) == (0, "")
    expected = (
        r"added={} updated=0 removed=0 unchanged={} chunks=2 embedded={}\n"
        r"contracts entity=1/1 product=1/1 contract_date=1/1\n"
        r"collection=insurellm_multilingual_e5_small_384\n"
        r"index_version=([0-9a-f]{{64}})\n"
    )
    created = re.fullmatch(expected.format(2, 0, 2), first.stdout)
    repeated = re.fullmatch(expected.format(0, 2, 0), second.stdout)
    assert created is not None
    assert repeated is not None
    assert created[1] == repeated[1]


@pytest.mark.parametrize(
    ("name", "value", "key"),
    [
        ("RAG_CORPUS_DIR", " ", "corpus_dir"),
        ("RAG_CHUNKING__MAX_TOKENS", "0", "chunking.max_tokens"),
        ("RAG_CHUNKING__MAX_TOKENS", SENTINEL, "chunking.max_tokens"),
        ("RAG_QDRANT__URL", SENTINEL, "qdrant.url"),
        ("RAG_CHUNKING__OVERLAP_TOKENS", "400", "chunking.overlap_tokens"),
        ("RAG_EMBEDDING__CACHE_DIR", "", "embedding.cache_dir"),
        ("RAG_QDRANT__COLLECTION_PREFIX", "A", "qdrant.collection_prefix"),
    ],
)
def test_invalid_configuration_exits_with_2(
    corpus: Path,
    server: Server,
    embedder: FakeEmbedder,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    value: str,
    key: str,
) -> None:
    monkeypatch.setenv("RAG_LOG_LEVEL", "DEBUG")
    monkeypatch.setenv(name, value)

    result = ingest()

    assert result.exit_code == 2
    assert key in result.stderr
    assert not server.is_created


@pytest.mark.parametrize("level", ["INFO", "DEBUG"])
@pytest.mark.parametrize(
    ("name", "text", "cause"),
    [
        ("employees/bad.md", SENTINEL, "employees/bad.md: the document does not start"),
        ("other/bad.md", f"# Title\n{SENTINEL}\n", "other/bad.md: no access level"),
        ("employees/bad.md", f"# T\n{'-'.join([SENTINEL] * 300)}\n", "employees/bad.md: a word"),
    ],
)
def test_corpus_error_writes_nothing(
    corpus: Path,
    server: Server,
    embedder: FakeEmbedder,
    monkeypatch: pytest.MonkeyPatch,
    level: str,
    name: str,
    text: str,
    cause: str,
) -> None:
    monkeypatch.setenv("RAG_LOG_LEVEL", level)
    (corpus / name).parent.mkdir(exist_ok=True)
    (corpus / name).write_text(text, encoding="utf-8")

    message = failure()

    assert cause in message
    assert "rag ingest" in message
    assert (server.is_created, server.points, embedder.texts) == (False, {}, [])


@pytest.mark.parametrize("level", ["INFO", "DEBUG"])
@pytest.mark.parametrize(
    ("answer", "fails_on", "cause"),
    [
        (httpx.ConnectError(SENTINEL), "", "cannot connect to yaml.test:6333; run `docker"),
        (httpx.ReadTimeout(SENTINEL), "", "no answer in 5 s; run `docker"),
        (httpx.Response(500, text=SENTINEL), "", "HTTP 500; run `docker"),
        (httpx.Response(400, json={"status": {"error": SENTINEL}}), "/points", "HTTP 400"),
    ],
)
def test_qdrant_failure_does_not_repeat_the_content(
    corpus: Path,
    server: Server,
    embedder: FakeEmbedder,
    monkeypatch: pytest.MonkeyPatch,
    level: str,
    answer: httpx.Response | Exception,
    fails_on: str,
    cause: str,
) -> None:
    monkeypatch.setenv("RAG_LOG_LEVEL", level)
    server.failure, server.fails_on = answer, fails_on

    assert cause in failure()


@pytest.mark.parametrize("is_present", [False, True])
def test_missing_or_damaged_model_names_the_command(
    corpus: Path, server: Server, monkeypatch: pytest.MonkeyPatch, is_present: bool
) -> None:
    if is_present:
        folder = Path(".models") / model_files.REVISION
        folder.mkdir(parents=True)
        # The hashes match, so the files reach the real libraries, which must reject them.
        content = SENTINEL.encode("utf-8")
        digest = f"sha256:{hashlib.sha256(content).hexdigest()}"
        monkeypatch.setattr(model_files, "FILES", dict.fromkeys(model_files.FILES, digest))
        for name in model_files.FILES:
            (folder / name).write_bytes(content)

    assert "`rag download-models --model e5-small`" in failure()
    assert not server.is_created


@pytest.mark.parametrize(
    ("error", "cause"),
    [(KeyboardInterrupt(), "interrupted"), (RuntimeError(SENTINEL), "RuntimeError")],
)
def test_other_failures_are_reported_without_their_message(
    corpus: Path,
    server: Server,
    embedder: FakeEmbedder,
    monkeypatch: pytest.MonkeyPatch,
    error: BaseException,
    cause: str,
) -> None:
    def fail(texts: object) -> None:
        raise error

    monkeypatch.setattr(embedder, "embed_passages", fail)

    message = failure()

    assert cause in message
    assert "`rag ingest`" in message


def test_library_warning_is_redacted(
    corpus: Path, server: Server, embedder: FakeEmbedder, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        embedder, "load", lambda: warnings.warn(SENTINEL, UserWarning, stacklevel=1)
    )

    # pytest replaces the function that shows warnings, which would hide them from the command.
    with warnings.catch_warnings():
        warnings.simplefilter("always")
        result = ingest()

    assert result.exit_code == 0
    [line] = result.stderr.splitlines()
    assert json.loads(line)["logger"] == "py.warnings"
