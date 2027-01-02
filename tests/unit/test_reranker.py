"""Decoupled ONNX cross-encoder reranker tests (S6.1)."""

from __future__ import annotations

import hashlib
import subprocess
import sys
import threading
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from rag_system.domain.errors import RerankerError
from rag_system.domain.models import Chunk
from rag_system.retrieval import dense, model_files
from rag_system.retrieval.reranker import OnnxCrossEncoderReranker
from tests.fakes import make_chunk
from tests.unit.test_dense import write_tokenizer

SENTINEL = "sentinel-3f9a1c"


def _digest(content: bytes) -> str:
    return f"sha256:{hashlib.sha256(content).hexdigest()}"


@pytest.fixture
def reranker_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    spec = model_files.get_spec("mmarco-minilm")
    folder = tmp_path / spec.revision
    folder.mkdir()
    write_tokenizer(folder / "tokenizer.json")
    (folder / "model.onnx").write_bytes(b"reranker-model")
    hashes = {path.name: _digest(path.read_bytes()) for path in folder.iterdir()}
    patched = model_files.ModelSpec(
        key=spec.key,
        repo=spec.repo,
        revision=spec.revision,
        files=hashes,
        remote_paths=spec.remote_paths,
    )
    monkeypatch.setitem(model_files._MUTABLE_SPECS, "mmarco-minilm", patched)
    return tmp_path


def test_rerank_scores_sigmoid_sorts_stably_and_handles_special_tokens(
    reranker_cache: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen_inputs: list[Mapping[str, Any]] = []

    class FakeCrossEncoder:
        def run(self, names: Sequence[str], inputs: Mapping[str, Any]) -> list[Any]:
            assert list(names) == ["logits"]
            seen_inputs.append(inputs)
            # Scores: chunk0 -> 0.0 (0.5), chunk1 -> 2.0 (~0.88), chunk2 -> 2.0 (~0.88)
            return [np.array([[0.0], [2.0], [2.0]], dtype=np.float32)]

    monkeypatch.setattr(dense, "create_session", lambda path: FakeCrossEncoder())
    reranker = OnnxCrossEncoderReranker(reranker_cache)
    reranker.load()

    c0 = make_chunk("a.md", 0, "one")
    c1 = make_chunk("b.md", 0, "two </s> three")
    c2 = make_chunk("c.md", 0, "three")

    ranked = reranker.rerank("one", [c0, c1, c2], top_k=2, timeout_seconds=2.0)

    assert [item.chunk for item in ranked] == [c1, c2]
    assert 0.85 < ranked[0].score < 0.90
    assert ranked[0].score == ranked[1].score
    assert set(seen_inputs[0]) == {"input_ids", "attention_mask"}
    # `</s>` inside c1 is encoded as plain text (the fake pair template adds no EOS token ID 2).
    c1_ids = seen_inputs[0]["input_ids"][1].tolist()
    assert 2 not in c1_ids


def test_rerank_truncates_passage_to_512_preserving_query_and_handles_back_to_back_calls(
    reranker_cache: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen_shapes: list[tuple[int, ...]] = []
    seen_first_row: list[list[int]] = []

    class RecordingSession:
        def run(self, names: Sequence[str], inputs: Mapping[str, Any]) -> list[Any]:
            ids = inputs["input_ids"]
            seen_shapes.append(tuple(ids.shape))
            seen_first_row.append(ids[0].tolist())
            return [np.zeros((ids.shape[0], 1), dtype=np.float32)]

    monkeypatch.setattr(dense, "create_session", lambda path: RecordingSession())
    reranker = OnnxCrossEncoderReranker(reranker_cache)
    reranker.load()

    long_passage = make_chunk("a.md", 0, " ".join(["three"] * 600))
    ranked = reranker.rerank("one two", [long_passage], top_k=1, timeout_seconds=1.0)
    assert len(ranked) == 1
    assert seen_shapes[0] == (1, 512)
    # Query tokens ("one"=7, "two"=8) are intact at the start; passage was truncated to fit 512.
    assert seen_first_row[0][:2] == [7, 8]

    # Back-to-back calls never falsely trigger "reranker worker busy".
    short = make_chunk("b.md", 0, "one")
    for _ in range(25):
        out = reranker.rerank("one", [short], top_k=1, timeout_seconds=1.0)
        assert len(out) == 1


def test_rerank_empty_chunks_and_invalid_arguments(reranker_cache: Path) -> None:
    reranker = OnnxCrossEncoderReranker(reranker_cache)
    assert reranker.rerank("one", [], top_k=5, timeout_seconds=1.0) == []
    with pytest.raises(ValueError, match="top_k"):
        reranker.rerank("one", [make_chunk("a.md")], top_k=0, timeout_seconds=1.0)
    with pytest.raises(ValueError, match="timeout"):
        reranker.rerank("one", [make_chunk("a.md")], top_k=1, timeout_seconds=0.0)


def test_rerank_overlong_query_raises_reranker_error(
    reranker_cache: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class NeverCalled:
        def run(self, names: Sequence[str], inputs: Mapping[str, Any]) -> list[Any]:
            raise AssertionError("should not run")

    monkeypatch.setattr(dense, "create_session", lambda path: NeverCalled())
    reranker = OnnxCrossEncoderReranker(reranker_cache)
    reranker.load()

    long_query = " ".join(["one"] * 510)
    with pytest.raises(RerankerError, match="token budget") as caught:
        reranker.rerank(
            long_query, [make_chunk("a.md", text=SENTINEL)], top_k=1, timeout_seconds=1.0
        )
    assert SENTINEL not in str(caught.value)


def test_concurrent_calls_wait_for_their_turn_and_never_overlap(
    reranker_cache: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    active = 0
    highest = 0

    class CountingSession:
        def run(self, names: Sequence[str], inputs: Mapping[str, Any]) -> list[Any]:
            nonlocal active, highest
            active += 1
            highest = max(highest, active)
            time.sleep(0.02)
            active -= 1
            return [np.array([[1.0]], dtype=np.float32)]

    monkeypatch.setattr(dense, "create_session", lambda path: CountingSession())
    reranker = OnnxCrossEncoderReranker(reranker_cache)
    reranker.load()
    barrier = threading.Barrier(4)

    def rerank(number: int) -> Chunk:
        chunk = make_chunk(f"{number}.md")
        barrier.wait(timeout=10)
        [ranked] = reranker.rerank("one", [chunk], top_k=1, timeout_seconds=5.0)
        assert ranked.chunk == chunk
        return chunk

    with ThreadPoolExecutor(4) as pool:
        assert len(set(pool.map(rerank, range(4)))) == 4
    assert highest == 1


def test_rerank_timeout_busy_rejection_and_sanitized_errors(
    reranker_cache: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()

    class SlowSession:
        def run(self, names: Sequence[str], inputs: Mapping[str, Any]) -> list[Any]:
            release.wait(timeout=2.0)
            return [np.array([[1.0]], dtype=np.float32)]

    monkeypatch.setattr(dense, "create_session", lambda path: SlowSession())
    reranker = OnnxCrossEncoderReranker(reranker_cache)
    reranker.load()
    chunk = make_chunk("a.md", text=SENTINEL)

    t0 = time.perf_counter()
    with pytest.raises(RerankerError, match="timed out") as caught:
        reranker.rerank(f"one {SENTINEL}", [chunk], top_k=1, timeout_seconds=0.05)
    assert time.perf_counter() - t0 < 0.5
    assert SENTINEL not in str(caught.value)

    # An overlapping call waits for its turn at most its timeout.
    t0 = time.perf_counter()
    with pytest.raises(RerankerError, match="busy"):
        reranker.rerank("one", [chunk], top_k=1, timeout_seconds=0.1)
    assert 0.1 <= time.perf_counter() - t0 < 0.5

    # The end of the late call gives the turn back.
    release.set()
    assert len(reranker.rerank("one", [chunk], top_k=1, timeout_seconds=2.0)) == 1


def test_rerank_wraps_runtime_and_shape_errors_without_leaking_text(
    reranker_cache: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class BadLogits:
        def run(self, names: Sequence[str], inputs: Mapping[str, Any]) -> list[Any]:
            return [np.array([1.0, 2.0], dtype=np.float32)]

    monkeypatch.setattr(dense, "create_session", lambda path: BadLogits())
    reranker = OnnxCrossEncoderReranker(reranker_cache)
    reranker.load()
    with pytest.raises(RerankerError, match="invalid logits") as caught:
        reranker.rerank(SENTINEL, [make_chunk("a.md", text=SENTINEL)], top_k=1, timeout_seconds=1.0)
    assert SENTINEL not in str(caught.value)


def test_timed_out_daemon_worker_does_not_block_process_exit() -> None:
    code = (
        "import threading\n"
        "from rag_system.retrieval.reranker import _SingleWorker\n"
        "w = _SingleWorker()\n"
        "ev = threading.Event()\n"
        "try:\n"
        "  w.run(lambda: ev.wait(30.0), timeout_seconds=0.05)\n"
        "except Exception:\n"
        "  pass\n"
    )
    t0 = time.perf_counter()
    subprocess.run([sys.executable, "-B", "-c", code], check=True, timeout=5.0)  # noqa: S603
    assert time.perf_counter() - t0 < 2.0
