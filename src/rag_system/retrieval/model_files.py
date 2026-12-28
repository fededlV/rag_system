"""Downloads and verifies the files of the embedding model.

The files are pinned by revision and by hash. Only `rag download-models` uses the network.
"""

import hashlib
import shutil
import tempfile
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType

import httpx

_NAME = "intfloat/multilingual-e5-small"
REVISION = "614241f622f53c4eeff9890bdc4f31cfecc418b3"
MODEL = f"{_NAME}@{REVISION}"
FILES: Mapping[str, str] = MappingProxyType(
    {
        "model.onnx": "sha256:ca456c06b3a9505ddfd9131408916dd79290368331e7d76bb621f1cba6bc8665",
        "tokenizer.json": "sha256:0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39",
    }
)
_BASE_URL = f"https://huggingface.co/{_NAME}/resolve/{REVISION}/onnx"
_TIMEOUT_SECONDS = 30


class ModelFilesError(Exception):
    """The model files are missing, damaged, or cannot be downloaded. Safe to print."""


def model_directory(cache_dir: Path) -> Path:
    return cache_dir / REVISION


def are_installed(cache_dir: Path) -> bool:
    """Tell whether every file is present with its pinned hash."""
    directory = model_directory(cache_dir)
    return all(has_hash(directory / name, expected) for name, expected in FILES.items())


def create_client() -> httpx.Client:
    return httpx.Client(follow_redirects=True, timeout=_TIMEOUT_SECONDS)


def download_models(cache_dir: Path) -> bool:
    """Install the files, and return `False` if they were already there.

    They are verified in a temporary directory and installed with one rename, so an
    interrupted download is never used.
    """
    try:
        if are_installed(cache_dir):
            return False
        cache_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".download-", dir=cache_dir) as temporary:
            complete = Path(temporary, "files")
            complete.mkdir()
            with create_client() as client:
                for name, expected in FILES.items():
                    _download(client, name, complete / name)
                    if not has_hash(complete / name, expected):
                        raise ModelFilesError(f"{name}: the SHA-256 differs from the pinned one")
            directory = model_directory(cache_dir)
            if directory.exists():
                shutil.rmtree(directory)
            complete.rename(directory)
    except OSError as error:
        raise ModelFilesError(f"{cache_dir}: {type(error).__name__}") from None
    return True


def has_hash(path: Path, expected: str) -> bool:
    """Tell whether the file exists with this digest, written as `sha256:<hexadecimal>`."""
    try:
        with path.open("rb") as file:
            return f"sha256:{hashlib.file_digest(file, 'sha256').hexdigest()}" == expected
    except FileNotFoundError:
        return False


def _download(client: httpx.Client, name: str, path: Path) -> None:
    try:
        with client.stream("GET", f"{_BASE_URL}/{name}") as response, path.open("wb") as file:
            if response.status_code != httpx.codes.OK:
                raise ModelFilesError(f"{name}: the server answered HTTP {response.status_code}")
            for part in response.iter_bytes():
                file.write(part)
    except httpx.HTTPError as error:
        raise ModelFilesError(f"{name}: download failed ({type(error).__name__})") from None
