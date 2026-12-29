"""Downloads and verifies pinned ONNX files for embedding and reranker models.

Every file is pinned by Hugging Face commit revision and SHA-256 digest.
Only `rag download-models` uses the network.
"""

from __future__ import annotations

import hashlib
import shutil
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

import httpx

DEFAULT_MODEL_KEY = "e5-small"
ALL_MODEL_KEYS: tuple[str, ...] = ("e5-small", "bge-m3", "mmarco-minilm")
_TIMEOUT_SECONDS = 30


@dataclass(frozen=True)
class ModelSpec:
    """Pinned Hugging Face ONNX files for one local model."""

    key: str
    repo: str
    revision: str
    files: Mapping[str, str]
    remote_paths: Mapping[str, str]

    @property
    def model_id(self) -> str:
        """Stable identifier written to chunk metadata and reports."""
        return f"{self.repo}@{self.revision}"


_MUTABLE_SPECS: dict[str, ModelSpec] = {
    "e5-small": ModelSpec(
        key="e5-small",
        repo="intfloat/multilingual-e5-small",
        revision="614241f622f53c4eeff9890bdc4f31cfecc418b3",
        files=MappingProxyType(
            {
                "model.onnx": (
                    "sha256:ca456c06b3a9505ddfd9131408916dd79290368331e7d76bb621f1cba6bc8665"
                ),
                "tokenizer.json": (
                    "sha256:0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39"
                ),
            }
        ),
        remote_paths=MappingProxyType(
            {
                "model.onnx": "onnx/model.onnx",
                "tokenizer.json": "onnx/tokenizer.json",
            }
        ),
    ),
    "bge-m3": ModelSpec(
        key="bge-m3",
        repo="Xenova/bge-m3",
        revision="4de13258303883538bd53b696b452bf8099f0858",
        files=MappingProxyType(
            {
                "model.onnx": (
                    "sha256:a206e10e995aa2a833924bcd725ba5dd6c3425cd34bac3cf2b5677cd2a1c51d6"
                ),
                "tokenizer.json": (
                    "sha256:6710678b12670bc442b99edc952c4d996ae309a7020c1fa0096dd245c2faf790"
                ),
            }
        ),
        remote_paths=MappingProxyType(
            {
                "model.onnx": "onnx/model_int8.onnx",
                "tokenizer.json": "tokenizer.json",
            }
        ),
    ),
    "mmarco-minilm": ModelSpec(
        key="mmarco-minilm",
        repo="cross-encoder/mmarco-mMiniLMv2-L12-H384-v1",
        revision="1427fd652930e4ba29e8149678df786c240d8825",
        files=MappingProxyType(
            {
                "model.onnx": (
                    "sha256:6c2513767fb63d008a4377bef7a7a3555433d9436342bb53e35a3a72ffc52d4b"
                ),
                "tokenizer.json": (
                    "sha256:62c24cdc13d4c9952d63718d6c9fa4c287974249e16b7ade6d5a85e7bbb75626"
                ),
            }
        ),
        remote_paths=MappingProxyType(
            {
                "model.onnx": "onnx/model_quint8_avx2.onnx",
                "tokenizer.json": "tokenizer.json",
            }
        ),
    ),
}

MODELS: Mapping[str, ModelSpec] = MappingProxyType(_MUTABLE_SPECS)

# Backward-compatible aliases for `e5-small`.
REVISION = MODELS[DEFAULT_MODEL_KEY].revision
MODEL = MODELS[DEFAULT_MODEL_KEY].model_id
FILES: Mapping[str, str] = MODELS[DEFAULT_MODEL_KEY].files


class ModelFilesError(Exception):
    """The model files are missing, damaged, or cannot be downloaded. Safe to print."""


def get_spec(model_key: str = DEFAULT_MODEL_KEY) -> ModelSpec:
    """Return the pinned specification for `model_key`, or raise `ValueError`."""
    spec = _MUTABLE_SPECS.get(model_key)
    if spec is None:
        raise ValueError(f"unknown model key: {model_key}")
    return spec


def expected_files(model_key: str = DEFAULT_MODEL_KEY) -> Mapping[str, str]:
    """Return expected filename -> SHA-256 mapping, honoring `FILES` patches for `e5-small`."""
    if model_key == DEFAULT_MODEL_KEY:
        return FILES
    return get_spec(model_key).files


def download_command(model_key: str = DEFAULT_MODEL_KEY) -> str:
    """Return the exact CLI command that installs `model_key`."""
    return f"rag download-models --model {model_key}"


def model_directory(cache_dir: Path, model_key: str = DEFAULT_MODEL_KEY) -> Path:
    return cache_dir / get_spec(model_key).revision


def are_installed(cache_dir: Path, model_key: str = DEFAULT_MODEL_KEY) -> bool:
    """Tell whether every file for `model_key` is present with its pinned hash."""
    directory = model_directory(cache_dir, model_key)
    return all(
        has_hash(directory / name, expected) for name, expected in expected_files(model_key).items()
    )


def create_client() -> httpx.Client:
    return httpx.Client(follow_redirects=True, timeout=_TIMEOUT_SECONDS)


def download_models(cache_dir: Path, model_key: str = DEFAULT_MODEL_KEY) -> bool:
    """Install the files for `model_key`, returning `False` if already installed.

    Files are verified in a temporary directory and installed with one rename, so an
    interrupted download is never used.
    """
    spec = get_spec(model_key)
    files = expected_files(model_key)
    hint = f"run `{download_command(model_key)}`"
    try:
        if are_installed(cache_dir, model_key):
            return False
        cache_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".download-", dir=cache_dir) as temporary:
            complete = Path(temporary, "files")
            complete.mkdir()
            with create_client() as client:
                for name, expected in files.items():
                    remote_path = spec.remote_paths.get(name, name)
                    url = (
                        f"https://huggingface.co/{spec.repo}/resolve/{spec.revision}/{remote_path}"
                    )
                    _download(client, url, name, complete / name, hint)
                    if not has_hash(complete / name, expected):
                        raise ModelFilesError(
                            f"{name}: the SHA-256 differs from the pinned one; {hint}"
                        )
            directory = model_directory(cache_dir, model_key)
            if directory.exists():
                shutil.rmtree(directory)
            complete.rename(directory)
    except OSError as error:
        raise ModelFilesError(f"{cache_dir}: {type(error).__name__}; {hint}") from None
    return True


def has_hash(path: Path, expected: str) -> bool:
    """Tell whether the file exists with this digest, written as `sha256:<hexadecimal>`."""
    try:
        with path.open("rb") as file:
            return f"sha256:{hashlib.file_digest(file, 'sha256').hexdigest()}" == expected
    except FileNotFoundError:
        return False


def _download(client: httpx.Client, url: str, name: str, path: Path, hint: str) -> None:
    try:
        with client.stream("GET", url) as response, path.open("wb") as file:
            if response.status_code != httpx.codes.OK:
                raise ModelFilesError(
                    f"{name}: the server answered HTTP {response.status_code}; {hint}"
                )
            for part in response.iter_bytes():
                file.write(part)
    except httpx.HTTPError as error:
        raise ModelFilesError(f"{name}: download failed ({type(error).__name__}); {hint}") from None
