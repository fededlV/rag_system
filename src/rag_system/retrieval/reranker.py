"""Decoupled local ONNX cross-encoder reranker with bounded daemon worker timeout (S6.1)."""

from __future__ import annotations

import math
import os
import queue
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

# Ensure ONNX Runtime telemetry is disabled even if this module is imported before `dense.py`.
os.environ["ORT_DISABLE_TELEMETRY"] = "1"

import numpy as np
import tokenizers

from rag_system.domain.errors import RerankerError
from rag_system.domain.models import Chunk, ScoredChunk
from rag_system.retrieval import dense, model_files
from rag_system.retrieval.model_files import ModelFilesError

DEFAULT_RERANKER_KEY = "mmarco-minilm"
_MAX_INPUT_TOKENS = 512
_PAIR_SPECIAL_TOKENS = 4  # XLM-RoBERTa: <s> query </s> </s> passage </s>
_PAD_TOKEN_ID = 1


def _sigmoid(value: float) -> float:
    if value >= 0.0:
        return 1.0 / (1.0 + math.exp(-value))
    exp_val = math.exp(value)
    return exp_val / (1.0 + exp_val)


class _SingleWorker:
    """Persistent single daemon thread. Concurrent calls wait for their turn."""

    def __init__(self) -> None:
        # Held until a call ends, also if its caller stopped waiting for the result.
        self._turn = threading.Semaphore(1)
        self._tasks: queue.SimpleQueue[
            tuple[Callable[[], Any], queue.SimpleQueue[tuple[bool, Any]]]
        ] = queue.SimpleQueue()
        self._thread: threading.Thread | None = None

    def _ensure_thread(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(
                target=self._loop, name="rag-reranker-worker", daemon=True
            )
            self._thread.start()

    def _loop(self) -> None:
        while True:
            fn, reply = self._tasks.get()
            try:
                result = fn()
            except Exception as error:  # noqa: BLE001
                self._turn.release()
                reply.put((False, error))
            else:
                self._turn.release()
                reply.put((True, result))

    def run(self, fn: Callable[[], Any], *, timeout_seconds: float) -> Any:
        """Run `fn`, after waiting for the turn at most `timeout_seconds`."""
        if not self._turn.acquire(timeout=timeout_seconds):
            raise RerankerError("reranker worker busy")
        self._ensure_thread()

        reply: queue.SimpleQueue[tuple[bool, Any]] = queue.SimpleQueue()
        self._tasks.put((fn, reply))
        try:
            ok, payload = reply.get(timeout=timeout_seconds)
        except queue.Empty:
            raise RerankerError("reranker timed out") from None
        if not ok:
            if isinstance(payload, RerankerError):
                raise payload
            raise RerankerError(f"reranker failed ({type(payload).__name__})") from None
        return payload


class OnnxCrossEncoderReranker:
    """Local ONNX cross-encoder adapter of the `Reranker` port."""

    def __init__(self, cache_dir: Path, model_key: str = DEFAULT_RERANKER_KEY) -> None:
        self._model_key = model_key
        self._spec = model_files.get_spec(model_key)
        self.model = self._spec.model_id
        self._cache_dir = cache_dir
        self._tokenizer: Any | None = None
        self._session: dense.Session | None = None
        self._worker = _SingleWorker()
        self._truncation = tokenizers.Truncation(
            max_length=_MAX_INPUT_TOKENS, strategy="only_second"
        )

    def load(self) -> None:
        """Verify hashes and load tokenizer and ONNX session eagerly before timed queries."""
        if self._tokenizer is None:
            tok_path = self._verified("tokenizer.json")
            try:
                self._tokenizer = tokenizers.Tokenizer.from_file(tok_path).compile()
            except Exception as error:
                raise self._unusable("tokenizer.json", error) from None
        if self._session is None:
            model_path = self._verified("model.onnx")
            try:
                self._session = dense.create_session(model_path)
            except Exception as error:
                raise self._unusable("model.onnx", error) from None

    def rerank(
        self,
        query: str,
        chunks: Sequence[Chunk],
        *,
        top_k: int,
        timeout_seconds: float,
    ) -> list[ScoredChunk]:
        if top_k < 1:
            raise ValueError("top_k must be at least 1")
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0.0:
            raise ValueError("timeout_seconds must be positive and finite")
        if not chunks:
            return []

        self.load()
        scored: list[ScoredChunk] = self._worker.run(
            lambda: self._score_pairs(query, chunks, top_k),
            timeout_seconds=timeout_seconds,
        )
        return scored

    def _score_pairs(self, query: str, chunks: Sequence[Chunk], top_k: int) -> list[ScoredChunk]:
        assert self._tokenizer is not None
        assert self._session is not None
        try:
            query_ids = self._tokenizer.encode(
                query,
                add_special_tokens=False,
                encode_special_tokens=True,
                padding=None,
                truncation=None,
            ).ids
        except Exception as error:
            raise RerankerError(f"reranker tokenizer failed ({type(error).__name__})") from None

        if len(query_ids) + _PAIR_SPECIAL_TOKENS >= _MAX_INPUT_TOKENS:
            raise RerankerError("query exceeds reranker token budget")

        try:
            encoded = [
                self._tokenizer.encode(
                    (query, chunk.indexed_text),
                    add_special_tokens=True,
                    encode_special_tokens=True,
                    padding=None,
                    truncation=self._truncation,
                ).ids
                for chunk in chunks
            ]
        except Exception as error:
            raise RerankerError(f"reranker tokenizer failed ({type(error).__name__})") from None

        max_len = max(map(len, encoded))
        shape = (len(encoded), max_len)
        input_ids = np.full(shape, _PAD_TOKEN_ID, dtype=np.int64)
        attention_mask = np.zeros(shape, dtype=np.int64)
        for row, ids in enumerate(encoded):
            input_ids[row, : len(ids)] = ids
            attention_mask[row, : len(ids)] = 1

        try:
            [logits] = self._session.run(
                ["logits"], {"input_ids": input_ids, "attention_mask": attention_mask}
            )
        except Exception as error:
            raise RerankerError(f"reranker inference failed ({type(error).__name__})") from None

        if (
            not isinstance(logits, np.ndarray)
            or logits.ndim != 2
            or logits.shape != (len(chunks), 1)
            or not bool(np.all(np.isfinite(logits)))
        ):
            raise RerankerError("reranker returned invalid logits")

        scored = [
            ScoredChunk(chunk=chunk, score=_sigmoid(float(logits[idx, 0])))
            for idx, chunk in enumerate(chunks)
        ]
        # Python's Timsort is stable: equal scores keep their original RRF order.
        scored.sort(key=lambda item: -item.score)
        return scored[:top_k]

    def _verified(self, name: str) -> Path:
        path = model_files.model_directory(self._cache_dir, self._model_key) / name
        expected = model_files.expected_files(self._model_key)[name]
        try:
            if model_files.has_hash(path, expected):
                return path
        except OSError as error:
            raise self._unusable(name, error) from None
        hint = f"run `{model_files.download_command(self._model_key)}`"
        raise ModelFilesError(f"{name}: missing or damaged; {hint}")

    def _unusable(self, name: str, error: Exception) -> ModelFilesError:
        hint = f"run `{model_files.download_command(self._model_key)}`"
        return ModelFilesError(f"{name}: cannot be loaded ({type(error).__name__}); {hint}")
