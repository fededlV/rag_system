"""CLI command `rag eval-retrieval` unit tests (S8.3)."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from rag_system.cli import main as cli_main
from rag_system.domain.models import Chunk, Role, ScoredChunk
from rag_system.domain.ports import Vector
from rag_system.retrieval import qdrant_store
from rag_system.retrieval.model_files import ModelFilesError
from tests.fakes import FakeEmbedder, FakeTokenizer, MemoryStore, make_chunk

RUNNER = CliRunner()
pytestmark = pytest.mark.usefixtures("workdir")


def _write_dataset(path: Path, cases: list[dict[str, object]]) -> Path:
    path.write_text("\n".join(json.dumps(c) for c in cases) + "\n", encoding="utf-8")
    return path


def _sample_cases() -> list[dict[str, object]]:
    return [
        {
            "id": "cal-1-en",
            "pair_id": "cal-1",
            "language": "en",
            "question": "What is Carllm pricing?",
            "role": "viewer",
            "category": "single_doc",
            "split": "calibration",
            "expected_behavior": "answer",
            "expected_answer": "$1,000/month",
            "evidence": [{"doc_id": "products/Carllm.md", "quote": "Basic"}],
            "as_of_date": None,
            "note": None,
        },
        {
            "id": "cal-1-es",
            "pair_id": "cal-1",
            "language": "es",
            "question": "¿Cuál es el precio de Carllm?",
            "role": "viewer",
            "category": "single_doc",
            "split": "calibration",
            "expected_behavior": "answer",
            "expected_answer": "$1,000/mes",
            "evidence": [{"doc_id": "products/Carllm.md", "quote": "Basic"}],
            "as_of_date": None,
            "note": None,
        },
        {
            "id": "cal-rbac-en",
            "pair_id": "cal-rbac",
            "language": "en",
            "question": "What is Alex salary?",
            "role": "viewer",
            "category": "rbac_denied",
            "split": "calibration",
            "expected_behavior": "abstain",
            "expected_answer": None,
            "evidence": [{"doc_id": "employees/alex.md", "quote": "Salary"}],
            "as_of_date": None,
            "note": None,
        },
        {
            "id": "rep-1-en",
            "pair_id": "rep-1",
            "language": "en",
            "question": "Tell me about Carllm.",
            "role": "viewer",
            "category": "single_doc",
            "split": "report",
            "expected_behavior": "answer",
            "expected_answer": "Car insurance.",
            "evidence": [{"doc_id": "products/Carllm.md", "quote": "Basic"}],
            "as_of_date": None,
            "note": None,
        },
    ]


def _patch_runtime(monkeypatch: pytest.MonkeyPatch, store: MemoryStore) -> None:
    emb = FakeEmbedder()
    tok = FakeTokenizer()
    monkeypatch.setattr(
        cli_main, "_create_encoder", lambda _cache_dir, _model_key="e5-small": (tok, emb)
    )
    monkeypatch.setattr(qdrant_store, "create_client", lambda _cfg: _DummyClient())
    monkeypatch.setattr(cli_main, "QdrantStore", lambda _client, _cfg, **_kw: store)


class _DummyClient:
    def close(self) -> None:
        return


def test_eval_retrieval_succeeds_without_api_key_in_human_and_json_modes(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dataset = _write_dataset(workdir / "ds.jsonl", _sample_cases())
    store = MemoryStore()
    store.prepare()
    emb = FakeEmbedder()
    pub = make_chunk("products/Carllm.md", text="Basic", access_level="public")
    store.add([pub], emb.embed_passages([pub.indexed_text]))
    _patch_runtime(monkeypatch, store)

    res = RUNNER.invoke(cli_main.app, ["eval-retrieval", "--dataset", str(dataset), "--k", "5"])
    assert res.exit_code == 0, res.output
    assert "calibration" in res.stdout
    assert "report" in res.stdout
    assert "rbac_leaks=0" in res.stdout
    assert "chunks_checked=" in res.stdout

    res_json = RUNNER.invoke(
        cli_main.app, ["eval-retrieval", "--dataset", str(dataset), "--split", "all", "--json"]
    )
    assert res_json.exit_code == 0, res_json.output
    data = json.loads(res_json.stdout)
    assert set(data["splits"]) == {"calibration", "report"}
    assert data["splits"]["calibration"]["rbac_leaks"] == 0
    assert data["splits"]["calibration"]["chunks_checked"] > 0


def test_eval_retrieval_exits_1_on_rbac_leak_or_empty_index(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dataset = _write_dataset(workdir / "ds.jsonl", _sample_cases())

    # Empty index -> exit 1 with rag ingest hint.
    empty_store = MemoryStore()
    empty_store.prepare()
    _patch_runtime(monkeypatch, empty_store)
    res_empty = RUNNER.invoke(
        cli_main.app, ["eval-retrieval", "--dataset", str(dataset), "--split", "calibration"]
    )
    assert res_empty.exit_code == 1
    assert "rag ingest" in res_empty.stderr

    # Leaky store -> exit 1.
    class _LeakyStore(MemoryStore):
        def __init__(self, chunk: Chunk) -> None:
            super().__init__()
            self._chunk = chunk

        def search(self, query: Vector | str, role: Role, limit: int) -> list[ScoredChunk]:
            return [ScoredChunk(chunk=self._chunk, score=0.95)]

        def search_hybrid(
            self,
            dense_query: Vector,
            sparse_query: str,
            role: Role,
            limit: int,
            *,
            rrf_k: int,
            prefetch_limit: int,
        ) -> list[ScoredChunk]:
            return [ScoredChunk(chunk=self._chunk, score=0.03, dense_score=0.95)]

    hr = make_chunk("employees/alex.md", text="Salary", access_level="hr_confidential")
    _patch_runtime(monkeypatch, _LeakyStore(hr))
    res_leak = RUNNER.invoke(
        cli_main.app, ["eval-retrieval", "--dataset", str(dataset), "--split", "calibration"]
    )
    assert res_leak.exit_code == 1
    assert "rbac_leaks=" in res_leak.stdout


def test_eval_retrieval_exits_2_on_invalid_args_or_empty_answer_split(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dataset = _write_dataset(
        workdir / "no_answers.jsonl",
        [c for c in _sample_cases() if c["category"] == "rbac_denied"],
    )
    store = MemoryStore()
    store.prepare()
    _patch_runtime(monkeypatch, store)

    assert RUNNER.invoke(cli_main.app, ["eval-retrieval", "--k", "0"]).exit_code == 2
    assert RUNNER.invoke(cli_main.app, ["eval-retrieval", "--k", "51"]).exit_code == 2
    assert RUNNER.invoke(cli_main.app, ["eval-retrieval", "--split", "other"]).exit_code == 2

    res = RUNNER.invoke(
        cli_main.app, ["eval-retrieval", "--dataset", str(dataset), "--split", "calibration"]
    )
    assert res.exit_code == 2
    assert "calibration" in res.stderr


def test_eval_retrieval_exits_1_on_missing_model_files(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dataset = _write_dataset(workdir / "ds.jsonl", _sample_cases())

    def fail_encoder(
        _cache_dir: Path, _model_key: str = "e5-small"
    ) -> tuple[FakeTokenizer, FakeEmbedder]:
        raise ModelFilesError("model.onnx: missing; run `rag download-models --model e5-small`")

    monkeypatch.setattr(cli_main, "_create_encoder", fail_encoder)
    res = RUNNER.invoke(cli_main.app, ["eval-retrieval", "--dataset", str(dataset)])
    assert res.exit_code == 1
    assert "rag download-models" in res.stderr


def test_eval_retrieval_handles_invalid_dataset_interrupt_and_unexpected_error(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad_ds = workdir / "bad.jsonl"
    bad_ds.write_text("{malformed\n", encoding="utf-8")
    res_bad = RUNNER.invoke(cli_main.app, ["eval-retrieval", "--dataset", str(bad_ds)])
    assert res_bad.exit_code == 2
    assert "Dataset:" in res_bad.stderr

    dataset = _write_dataset(workdir / "ds.jsonl", _sample_cases())
    store = MemoryStore()
    store.prepare()
    _patch_runtime(monkeypatch, store)

    for exc, expected in [
        (KeyboardInterrupt(), "interrupted"),
        (RuntimeError("boom"), "RuntimeError"),
    ]:

        def fail_eval(*_a: object, _e: BaseException = exc, **_kw: object) -> object:
            raise _e

        monkeypatch.setattr(cli_main, "evaluate_retrieval_pipeline", fail_eval)
        res = RUNNER.invoke(cli_main.app, ["eval-retrieval", "--dataset", str(dataset)])
        assert res.exit_code == 1
        assert expected in res.stderr


def test_eval_retrieval_supports_high_k_rejects_dense_rerank_and_exits_1_on_reranker_load_error(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.fakes import FakeReranker

    dataset = _write_dataset(workdir / "ds.jsonl", _sample_cases())
    store = MemoryStore()
    store.prepare()
    emb = FakeEmbedder()
    pub = make_chunk("products/Carllm.md", text="Basic", access_level="public")
    store.add([pub], emb.embed_passages([pub.indexed_text]))
    _patch_runtime(monkeypatch, store)

    # --k 21 and --k 50 work in hybrid mode despite prefetch_limit=20.
    for k_val in ("21", "50"):
        res = RUNNER.invoke(
            cli_main.app,
            [
                "eval-retrieval",
                "--dataset",
                str(dataset),
                "--split",
                "calibration",
                "--k",
                k_val,
                "--json",
            ],
        )
        assert res.exit_code == 0, res.stderr
        data = json.loads(res.stdout)
        assert data["mode"] == "hybrid"
        assert data["splits"]["calibration"]["p50_ms"] >= 0.0

    # --mode dense --rerank -> exit 2.
    bad = RUNNER.invoke(
        cli_main.app,
        ["eval-retrieval", "--dataset", str(dataset), "--mode", "dense", "--rerank"],
    )
    assert bad.exit_code == 2

    # Reranker eager load failure -> exit 1 (never silently reports RRF).
    monkeypatch.setattr(
        cli_main,
        "_create_reranker",
        lambda _c, _m: FakeReranker(load_error=ModelFilesError("missing reranker")),
    )
    failed = RUNNER.invoke(
        cli_main.app,
        ["eval-retrieval", "--dataset", str(dataset), "--split", "calibration", "--rerank"],
    )
    assert failed.exit_code == 1
    assert "missing reranker" in failed.stderr

    # Verify --embedder routing, header, WARNING degraded_count, and successful --rerank --json.
    from rag_system.domain.errors import RerankerError

    seen_models: list[str] = []

    def tracking_encoder(
        _c: Path, model_key: str = "e5-small"
    ) -> tuple[FakeTokenizer, FakeEmbedder]:
        seen_models.append(model_key)
        return FakeTokenizer(), FakeEmbedder()

    monkeypatch.setattr(cli_main, "_create_encoder", tracking_encoder)
    monkeypatch.setattr(
        cli_main,
        "_create_reranker",
        lambda _c, _m: FakeReranker(rerank_error=RerankerError("reranker timed out")),
    )
    degraded = RUNNER.invoke(
        cli_main.app,
        [
            "eval-retrieval",
            "--dataset",
            str(dataset),
            "--split",
            "calibration",
            "--embedder",
            "bge-m3",
            "--rerank",
        ],
    )
    assert degraded.exit_code == 0, degraded.stderr
    assert seen_models == ["bge-m3"]
    assert "mode=hybrid embedder=bge-m3 rerank=true" in degraded.stdout
    assert "WARNING degraded_count=3" in degraded.stdout

    monkeypatch.setattr(cli_main, "_create_reranker", lambda _c, _m: FakeReranker())
    ok_rerank = RUNNER.invoke(
        cli_main.app,
        [
            "eval-retrieval",
            "--dataset",
            str(dataset),
            "--split",
            "calibration",
            "--embedder",
            "bge-m3",
            "--rerank",
            "--json",
        ],
    )
    assert ok_rerank.exit_code == 0, ok_rerank.stderr
    payload = json.loads(ok_rerank.stdout)
    assert payload["embedder"] == "bge-m3"
    assert payload["rerank"] is True
    assert payload["splits"]["calibration"]["degraded_count"] == 0
