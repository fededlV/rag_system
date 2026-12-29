"""The command `rag download-models` and the model files (S4.2, S4.3, stderr rule of S8.2)."""

import hashlib
import logging
import re
import warnings
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner, Result

from rag_system.cli.main import app
from rag_system.retrieval import model_files

SENTINEL = "sentinel-3f9a1c"
CONTENT = {"model.onnx": b"model" * 1000, "tokenizer.json": b"{}"}

pytestmark = pytest.mark.usefixtures("workdir")

type Handler = Callable[[httpx.Request], httpx.Response]


@pytest.fixture(autouse=True)
def restore_logging() -> Iterator[None]:
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    yield
    logging.captureWarnings(False)
    root.handlers[:] = handlers
    root.setLevel(level)


@pytest.fixture
def requests(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Serve small files, and return the paths that were requested."""
    hashes = {
        name: f"sha256:{hashlib.sha256(content).hexdigest()}" for name, content in CONTENT.items()
    }
    monkeypatch.setattr(model_files, "FILES", hashes)
    paths: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        return httpx.Response(200, content=CONTENT[request.url.path.rpartition("/")[2]])

    serve(monkeypatch, handle)
    return paths


def serve(monkeypatch: pytest.MonkeyPatch, handler: Handler) -> None:
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(model_files, "create_client", lambda: httpx.Client(transport=transport))


def run() -> Result:
    result = CliRunner().invoke(app, ["download-models"])
    assert SENTINEL not in result.output
    assert "Traceback" not in result.output
    return result


def installed(workdir: Path) -> dict[str, bytes]:
    folder = workdir / ".models" / model_files.REVISION
    return {path.name: path.read_bytes() for path in folder.iterdir()}


def test_pinned_files_match_the_spec() -> None:
    assert model_files.REVISION == "614241f622f53c4eeff9890bdc4f31cfecc418b3"
    assert model_files.MODEL == f"intfloat/multilingual-e5-small@{model_files.REVISION}"
    assert model_files.FILES == {
        "model.onnx": "sha256:ca456c06b3a9505ddfd9131408916dd79290368331e7d76bb621f1cba6bc8665",
        "tokenizer.json": "sha256:0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39",
    }


def test_files_are_downloaded_once(workdir: Path, requests: list[str]) -> None:
    first = run()

    assert (first.exit_code, first.stderr) == (0, "")
    assert installed(workdir) == CONTENT
    base = f"/intfloat/multilingual-e5-small/resolve/{model_files.REVISION}/onnx"
    assert requests == [f"{base}/model.onnx", f"{base}/tokenizer.json"]

    second = run()

    assert (second.exit_code, second.stderr) == (0, "")
    assert len(requests) == 2
    assert [path.name for path in (workdir / ".models").iterdir()] == [model_files.REVISION]


@pytest.mark.parametrize("damage", ["missing", "changed", "extra file with a missing one"])
def test_damaged_installation_is_replaced(workdir: Path, requests: list[str], damage: str) -> None:
    run()
    folder = workdir / ".models" / model_files.REVISION
    if damage == "changed":
        (folder / "model.onnx").write_bytes(b"other")
    else:
        (folder / "tokenizer.json").unlink()
    if damage.startswith("extra"):
        (folder / "extra").write_bytes(b"")

    assert run().exit_code == 0

    assert installed(workdir) == CONTENT
    assert len(requests) == 4


def fail_with_status(request: httpx.Request) -> httpx.Response:
    return httpx.Response(503, text=SENTINEL)


def fail_to_connect(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError(SENTINEL)


def send_other_content(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, text=SENTINEL)


def interrupted_content() -> Iterator[bytes]:
    yield b"model"
    raise KeyboardInterrupt


def interrupt(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, content=interrupted_content())


def lose_the_connection(request: httpx.Request) -> httpx.Response:
    def content() -> Iterator[bytes]:
        yield b"model"
        raise httpx.ReadError(SENTINEL)

    return httpx.Response(200, content=content())


@pytest.mark.parametrize(
    ("handler", "cause"),
    [
        (fail_with_status, "HTTP 503"),
        (fail_to_connect, "ConnectError"),
        (send_other_content, "model.onnx: the SHA-256 differs"),
        (interrupt, "interrupted"),
        (lose_the_connection, "ReadError"),
    ],
)
@pytest.mark.parametrize("was_damaged", [False, True])
def test_failed_download_leaves_nothing_usable(
    workdir: Path,
    monkeypatch: pytest.MonkeyPatch,
    requests: list[str],
    handler: Handler,
    cause: str,
    was_damaged: bool,
) -> None:
    folder = workdir / ".models" / model_files.REVISION
    if was_damaged:
        folder.mkdir(parents=True)
        (folder / "model.onnx").write_bytes(b"damaged")
    serve(monkeypatch, handler)

    result = run()

    assert result.exit_code == 1
    assert cause in result.stderr
    assert not model_files.are_installed(Path(".models"))
    leftovers = [path.name for path in (workdir / ".models").iterdir()]
    assert leftovers == ([model_files.REVISION] if was_damaged else [])


def test_disk_error_exits_with_1(workdir: Path, requests: list[str]) -> None:
    (workdir / ".models").write_text("not a directory", encoding="utf-8")

    result = run()

    assert result.exit_code == 1
    assert re.search(r"\.models: \w+Error", result.stderr)
    assert requests == []


def test_invalid_configuration_exits_with_2_before_any_request(
    monkeypatch: pytest.MonkeyPatch, requests: list[str]
) -> None:
    monkeypatch.setenv("RAG_EMBEDDING__CACHE_DIR", "")

    result = run()

    assert result.exit_code == 2
    assert "embedding.cache_dir" in result.stderr
    assert requests == []


def test_library_output_is_redacted_or_dropped(
    monkeypatch: pytest.MonkeyPatch, requests: list[str]
) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        warnings.warn(SENTINEL, UserWarning, stacklevel=1)
        logging.getLogger("library").debug(SENTINEL)
        return httpx.Response(200, content=CONTENT[request.url.path.rpartition("/")[2]])

    serve(monkeypatch, handle)

    # pytest replaces the function that shows warnings, which would hide them from the command.
    with warnings.catch_warnings():
        warnings.simplefilter("always")
        result = run()
        monkeypatch.setenv("RAG_LOG_LEVEL", "DEBUG")
        (Path(".models") / model_files.REVISION / "model.onnx").unlink()
        debug = run()

    assert result.exit_code == debug.exit_code == 0
    assert '"logger": "py.warnings"' in result.stderr
    assert "httpx" not in result.stderr
    assert "library" not in result.stderr
    assert '"logger": "httpx"' in debug.stderr
    assert '"logger": "library"' in debug.stderr


def test_registry_pins_bge_m3_and_mmarco_minilm_and_rejects_unknown() -> None:
    bge = model_files.get_spec("bge-m3")
    assert bge.repo == "Xenova/bge-m3"
    assert bge.revision == "4de13258303883538bd53b696b452bf8099f0858"
    assert bge.remote_paths["model.onnx"] == "onnx/model_int8.onnx"
    assert bge.remote_paths["tokenizer.json"] == "tokenizer.json"
    assert (
        bge.files["model.onnx"]
        == "sha256:a206e10e995aa2a833924bcd725ba5dd6c3425cd34bac3cf2b5677cd2a1c51d6"
    )
    assert (
        bge.files["tokenizer.json"]
        == "sha256:6710678b12670bc442b99edc952c4d996ae309a7020c1fa0096dd245c2faf790"
    )

    reranker = model_files.get_spec("mmarco-minilm")
    assert reranker.repo == "cross-encoder/mmarco-mMiniLMv2-L12-H384-v1"
    assert reranker.revision == "1427fd652930e4ba29e8149678df786c240d8825"
    assert reranker.remote_paths["model.onnx"] == "onnx/model_quint8_avx2.onnx"
    assert (
        reranker.files["model.onnx"]
        == "sha256:6c2513767fb63d008a4377bef7a7a3555433d9436342bb53e35a3a72ffc52d4b"
    )

    with pytest.raises(ValueError, match="unknown"):
        model_files.get_spec("unknown-model")


def test_download_models_supports_bge_m3_and_includes_model_flag_in_errors(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bge_hashes = {
        name: f"sha256:{hashlib.sha256(content).hexdigest()}" for name, content in CONTENT.items()
    }
    bge = model_files.get_spec("bge-m3")
    patched = model_files.ModelSpec(
        key=bge.key,
        repo=bge.repo,
        revision=bge.revision,
        files=bge_hashes,
        remote_paths=bge.remote_paths,
    )
    monkeypatch.setitem(model_files._MUTABLE_SPECS, "bge-m3", patched)
    seen_paths: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen_paths.append(request.url.path)
        local = "model.onnx" if request.url.path.endswith(".onnx") else "tokenizer.json"
        return httpx.Response(200, content=CONTENT[local])

    serve(monkeypatch, handle)
    cache_dir = workdir / ".models"
    assert model_files.download_models(cache_dir, "bge-m3") is True
    assert model_files.are_installed(cache_dir, "bge-m3") is True
    assert model_files.download_models(cache_dir, "bge-m3") is False
    assert seen_paths == [
        f"/Xenova/bge-m3/resolve/{bge.revision}/onnx/model_int8.onnx",
        f"/Xenova/bge-m3/resolve/{bge.revision}/tokenizer.json",
    ]

    serve(monkeypatch, fail_with_status)
    (cache_dir / bge.revision / "model.onnx").unlink()
    with pytest.raises(
        model_files.ModelFilesError, match=r"HTTP 503.*`rag download-models --model bge-m3`"
    ):
        model_files.download_models(cache_dir, "bge-m3")
