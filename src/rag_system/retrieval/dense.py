"""Runs the multilingual E5 model on the CPU, without network access.

The adapter adds the prefix that the model expects for passages and for queries, and never
truncates a text: one over the limit is an error.
"""

import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol

# ONNX Runtime sends usage events to Microsoft by default. It reads this variable when it is
# imported, and its API to disable the events acts only after the first one.
os.environ["ORT_DISABLE_TELEMETRY"] = "1"

import numpy as np
import onnxruntime  # type: ignore[import-untyped]
import tokenizers

from rag_system.domain.ports import Vector
from rag_system.retrieval import model_files
from rag_system.retrieval.model_files import ModelFilesError

DIMENSION = 384
MAX_INPUT_TOKENS = 512
PASSAGE_PREFIX = "passage: "
QUERY_PREFIX = "query: "

_BATCH_SIZE = 16
_PADDING_ID = 1


class Session(Protocol):
    """The part of an ONNX session that the encoder uses."""

    def run(self, names: Sequence[str], inputs: Mapping[str, Any]) -> list[Any]: ...


class E5Tokenizer:
    """The tokenizer of the model. It does not load the model itself."""

    max_input_tokens = MAX_INPUT_TOKENS

    def __init__(self, cache_dir: Path) -> None:
        path = _verified(cache_dir, "tokenizer.json")
        try:
            self._tokenizer = tokenizers.Tokenizer.from_file(path).compile()
        except Exception as error:
            raise _unusable(path.name, error) from None

    def count(self, text: str) -> int:
        return len(self._encode(text, add_special_tokens=False))

    def count_passage_input(self, text: str) -> int:
        return len(self.encode(PASSAGE_PREFIX + text))

    def count_query_input(self, text: str) -> int:
        return len(self.encode(QUERY_PREFIX + text))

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


class E5Embedder:
    """The local adapter of the `Embedder` port."""

    model = model_files.MODEL

    def __init__(self, cache_dir: Path, tokenizer: E5Tokenizer) -> None:
        self._cache_dir = cache_dir
        self._tokenizer = tokenizer
        self._session: Session | None = None

    def load(self) -> None:
        self._loaded_session()

    def embed_passages(self, texts: Sequence[str]) -> list[Vector]:
        return self._embed([PASSAGE_PREFIX + text for text in texts])

    def embed_query(self, text: str) -> Vector:
        return self._embed([QUERY_PREFIX + text])[0]

    def _loaded_session(self) -> Session:
        if self._session is None:
            path = _verified(self._cache_dir, "model.onnx")
            try:
                self._session = create_session(path)
            except Exception as error:
                raise _unusable(path.name, error) from None
        return self._session

    def _embed(self, inputs: Sequence[str]) -> list[Vector]:
        encoded = [self._tokenizer.encode(text) for text in inputs]
        if any(len(ids) > MAX_INPUT_TOKENS for ids in encoded):
            raise ValueError(f"a text exceeds the limit of {MAX_INPUT_TOKENS} tokens")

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
        input_ids = np.full(shape, _PADDING_ID, dtype=np.int64)
        attention_mask = np.zeros(shape, dtype=np.int64)
        for row, ids in enumerate(batch):
            input_ids[row, : len(ids)] = ids
            attention_mask[row, : len(ids)] = 1

        [hidden] = self._loaded_session().run(
            ["last_hidden_state"],
            {
                "input_ids": input_ids,
                "attention_mask": attention_mask,
                "token_type_ids": np.zeros(shape, dtype=np.int64),
            },
        )
        # The sum is enough, because the normalization cancels the division of the mean.
        pooled = (hidden * attention_mask[..., np.newaxis]).sum(axis=1)
        normalized = pooled / np.linalg.norm(pooled, axis=1, keepdims=True)
        return [tuple(row) for row in normalized.tolist()]


def create_session(path: Path) -> Session:
    session: Session = onnxruntime.InferenceSession(path, providers=["CPUExecutionProvider"])
    return session


def _verified(cache_dir: Path, name: str) -> Path:
    """Return the path of a file with the pinned hash. Other weights would give other vectors."""
    path = model_files.model_directory(cache_dir) / name
    try:
        if model_files.has_hash(path, model_files.FILES[name]):
            return path
    except OSError as error:
        raise _unusable(name, error) from None
    raise ModelFilesError(f"{name}: missing or damaged; run `rag download-models`")


def _unusable(name: str, error: Exception) -> ModelFilesError:
    return ModelFilesError(
        f"{name}: cannot be loaded ({type(error).__name__}); run `rag download-models`"
    )
