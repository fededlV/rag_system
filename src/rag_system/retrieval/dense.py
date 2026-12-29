"""Runs local ONNX embedding models on CPU, without network access.

Supports `e5-small` (384 dim, mean pooling, `passage: `/`query: ` prefixes) and
`bge-m3` (1024 dim, CLS pooling, no prefixes). Inputs over the model limit raise `ValueError`.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

# ONNX Runtime sends usage events to Microsoft by default. It reads this variable when it is
# imported, and its API to disable the events acts only after the first one.
os.environ["ORT_DISABLE_TELEMETRY"] = "1"

import numpy as np
import onnxruntime  # type: ignore[import-untyped]
import tokenizers

from rag_system.domain.ports import Embedder, Tokenizer, Vector
from rag_system.retrieval import model_files
from rag_system.retrieval.model_files import DEFAULT_MODEL_KEY, ModelFilesError

DIMENSION = 384
MAX_INPUT_TOKENS = 512
PASSAGE_PREFIX = "passage: "
QUERY_PREFIX = "query: "

_BATCH_SIZE = 16


@dataclass(frozen=True)
class EncoderConfig:
    """Architecture parameters for one local ONNX embedding model."""

    model_key: str
    dimension: int
    max_input_tokens: int
    collection_slug: str
    passage_prefix: str
    query_prefix: str
    pooling: Literal["mean", "cls"]
    pad_token_id: int = 1


ENCODER_CONFIGS: Mapping[str, EncoderConfig] = {
    "e5-small": EncoderConfig(
        model_key="e5-small",
        dimension=384,
        max_input_tokens=512,
        collection_slug="multilingual_e5_small_384",
        passage_prefix=PASSAGE_PREFIX,
        query_prefix=QUERY_PREFIX,
        pooling="mean",
        pad_token_id=1,
    ),
    "bge-m3": EncoderConfig(
        model_key="bge-m3",
        dimension=1024,
        max_input_tokens=8192,
        collection_slug="bge_m3_1024",
        passage_prefix="",
        query_prefix="",
        pooling="cls",
        pad_token_id=1,
    ),
}


def get_encoder_config(model_key: str = DEFAULT_MODEL_KEY) -> EncoderConfig:
    """Return the encoder config for `model_key`, or raise `ValueError`."""
    config = ENCODER_CONFIGS.get(model_key)
    if config is None:
        raise ValueError(f"unknown embedding model: {model_key}")
    return config


class Session(Protocol):
    """The part of an ONNX session that the encoder uses."""

    def run(self, names: Sequence[str], inputs: Mapping[str, Any]) -> list[Any]: ...


class OnnxTokenizer:
    """The tokenizer of a local ONNX embedding model. It does not load the model weights."""

    def __init__(self, cache_dir: Path, model_key: str = DEFAULT_MODEL_KEY) -> None:
        self._config = get_encoder_config(model_key)
        self.max_input_tokens = self._config.max_input_tokens
        path = _verified(cache_dir, "tokenizer.json", model_key)
        try:
            self._tokenizer = tokenizers.Tokenizer.from_file(path).compile()
        except Exception as error:
            raise _unusable(path.name, error, model_key) from None

    def count(self, text: str) -> int:
        return len(self._encode(text, add_special_tokens=False))

    def count_passage_input(self, text: str) -> int:
        return len(self.encode(self._config.passage_prefix + text))

    def count_query_input(self, text: str) -> int:
        return len(self.encode(self._config.query_prefix + text))

    def encode(self, text: str) -> list[int]:
        """Return the token IDs of a complete input, with the special tokens."""
        return self._encode(text, add_special_tokens=True)

    def _encode(self, text: str, *, add_special_tokens: bool) -> list[int]:
        return self._tokenizer.encode(
            text,
            add_special_tokens=add_special_tokens,
            # A document could contain the text of a special token, such as `</s>`.
            encode_special_tokens=True,
            padding=None,
            truncation=None,
        ).ids


class E5Tokenizer(OnnxTokenizer):
    """Backward-compatible tokenizer class for `e5-small`."""

    max_input_tokens = MAX_INPUT_TOKENS

    def __init__(self, cache_dir: Path) -> None:
        super().__init__(cache_dir, DEFAULT_MODEL_KEY)


class OnnxEmbedder:
    """Local ONNX adapter of the `Embedder` port for `e5-small` and `bge-m3`."""

    def __init__(
        self,
        cache_dir: Path,
        tokenizer: OnnxTokenizer,
        model_key: str = DEFAULT_MODEL_KEY,
    ) -> None:
        self._config = get_encoder_config(model_key)
        self._spec = model_files.get_spec(model_key)
        self.model = self._spec.model_id
        self.dimension = self._config.dimension
        self.collection_slug = self._config.collection_slug
        self._cache_dir = cache_dir
        self._tokenizer = tokenizer
        self._session: Session | None = None
        self._needs_token_type_ids: bool = model_key == DEFAULT_MODEL_KEY

    def load(self) -> None:
        self._loaded_session()

    def embed_passages(self, texts: Sequence[str]) -> list[Vector]:
        if not texts:
            return []
        prefix = self._config.passage_prefix
        return self._embed([prefix + text for text in texts])

    def embed_query(self, text: str) -> Vector:
        return self._embed([self._config.query_prefix + text])[0]

    def _loaded_session(self) -> Session:
        if self._session is None:
            path = _verified(self._cache_dir, "model.onnx", self._config.model_key)
            try:
                session = create_session(path)
            except Exception as error:
                raise _unusable(path.name, error, self._config.model_key) from None
            if hasattr(session, "get_inputs"):
                input_names = {inp.name for inp in session.get_inputs()}
                self._needs_token_type_ids = "token_type_ids" in input_names
            self._session = session
        return self._session

    def _embed(self, inputs: Sequence[str]) -> list[Vector]:
        limit = self._config.max_input_tokens
        encoded = [self._tokenizer.encode(text) for text in inputs]
        if any(len(ids) > limit for ids in encoded):
            raise ValueError(f"a text exceeds the limit of {limit} tokens")

        # Texts of a similar length share a batch, which avoids most of the padding.
        order = sorted(range(len(encoded)), key=lambda index: len(encoded[index]))
        vectors: dict[int, Vector] = {}
        for start in range(0, len(order), _BATCH_SIZE):
            indexes = order[start : start + _BATCH_SIZE]
            batch = self._run([encoded[index] for index in indexes])
            vectors.update(zip(indexes, batch, strict=True))
        return [vectors[index] for index in range(len(encoded))]

    def _run(self, batch: Sequence[Sequence[int]]) -> list[Vector]:
        shape = (len(batch), max(map(len, batch)))
        input_ids = np.full(shape, self._config.pad_token_id, dtype=np.int64)
        attention_mask = np.zeros(shape, dtype=np.int64)
        for row, ids in enumerate(batch):
            input_ids[row, : len(ids)] = ids
            attention_mask[row, : len(ids)] = 1

        session = self._loaded_session()
        feed: dict[str, Any] = {
            "input_ids": input_ids,
            "attention_mask": attention_mask,
        }
        if self._needs_token_type_ids:
            feed["token_type_ids"] = np.zeros(shape, dtype=np.int64)

        [hidden] = session.run(["last_hidden_state"], feed)
        if (
            not isinstance(hidden, np.ndarray)
            or hidden.ndim != 3
            or hidden.shape[0] != len(batch)
            or hidden.shape[2] != self.dimension
        ):
            hint = f"run `{model_files.download_command(self._config.model_key)}`"
            raise ModelFilesError(f"model.onnx: unexpected output shape; {hint}")

        if self._config.pooling == "cls":
            pooled = hidden[:, 0, :]
        else:
            # The sum is enough, because the normalization cancels the division of the mean.
            pooled = (hidden * attention_mask[..., np.newaxis]).sum(axis=1)
        normalized = pooled / np.linalg.norm(pooled, axis=1, keepdims=True)
        return [tuple(row) for row in normalized.tolist()]


class E5Embedder(OnnxEmbedder):
    """Backward-compatible embedder class for `e5-small`."""

    model: str = model_files.MODEL
    dimension: int = DIMENSION
    collection_slug: str = "multilingual_e5_small_384"

    def __init__(self, cache_dir: Path, tokenizer: E5Tokenizer) -> None:
        super().__init__(cache_dir, tokenizer, DEFAULT_MODEL_KEY)


def create_encoder(
    cache_dir: Path, model_key: str = DEFAULT_MODEL_KEY
) -> tuple[Tokenizer, Embedder]:
    """Build `(Tokenizer, Embedder)` for a supported local ONNX embedding model."""
    tokenizer = OnnxTokenizer(cache_dir, model_key)
    return tokenizer, OnnxEmbedder(cache_dir, tokenizer, model_key)


def create_session(path: Path) -> Session:
    session: Session = onnxruntime.InferenceSession(path, providers=["CPUExecutionProvider"])
    return session


def _verified(cache_dir: Path, name: str, model_key: str) -> Path:
    """Return the path of a file with the pinned hash. Other weights would give other vectors."""
    path = model_files.model_directory(cache_dir, model_key) / name
    expected = model_files.expected_files(model_key)[name]
    try:
        if model_files.has_hash(path, expected):
            return path
    except OSError as error:
        raise _unusable(name, error, model_key) from None
    hint = f"run `{model_files.download_command(model_key)}`"
    raise ModelFilesError(f"{name}: missing or damaged; {hint}")


def _unusable(name: str, error: Exception, model_key: str) -> ModelFilesError:
    hint = f"run `{model_files.download_command(model_key)}`"
    return ModelFilesError(f"{name}: cannot be loaded ({type(error).__name__}); {hint}")
