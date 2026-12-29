"""CLI command `rag ask` happy path, abstention, and output formats (S8.1)."""

import json
import shutil
from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

from rag_system.cli import main as cli_main
from rag_system.domain.models import Role
from rag_system.retrieval import qdrant_store
from tests.fakes import FakeEmbedder, FakeLLMClient, FakeTokenizer, MemoryStore, make_chunk

ROOT = Path(__file__).resolve().parents[2]
RUNNER = CliRunner()
pytestmark = pytest.mark.usefixtures("workdir")


class _DummyClient:
    def close(self) -> None:
        return


def _setup_ask(
    workdir: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    score: float = 0.91,
    access_level: str = "public",
    doc_id: str = "products/Carllm.md",
    text: str = "Basic Tier: $1,000/month",
) -> tuple[MemoryStore, FakeLLMClient]:
    shutil.copy(ROOT / "configs/pricing.yaml", workdir / "configs/pricing.yaml")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-key")
    store = MemoryStore()
    store.prepare()
    emb = FakeEmbedder()
    tok = FakeTokenizer()
    chunk = make_chunk(doc_id, text=text, access_level=access_level)
    store.add([chunk], emb.embed_passages([chunk.indexed_text]))
    store.scores[chunk.chunk_id] = score
    llm = FakeLLMClient()
    monkeypatch.setattr(
        cli_main, "_create_encoder", lambda _cache_dir, _model_key="e5-small": (tok, emb)
    )
    monkeypatch.setattr(qdrant_store, "create_client", lambda _cfg: _DummyClient())
    monkeypatch.setattr(cli_main, "QdrantStore", lambda _client, _cfg, **_kw: store)
    monkeypatch.setattr(cli_main, "_create_llm_client", lambda **_kw: llm)
    return store, llm


def test_ask_defaults_to_viewer_role_and_prints_citations_and_summary(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, llm = _setup_ask(workdir, monkeypatch)

    res = RUNNER.invoke(cli_main.app, ["ask", "What is the Carllm Basic price?"])

    assert res.exit_code == 0, res.output
    assert store.search_roles == [Role.VIEWER]
    assert len(llm.calls) == 1
    assert "Grounded answer." in res.stdout
    assert "[1] products/Carllm.md (Terms > Duration):" in res.stdout
    assert "role=viewer" in res.stdout
    assert "model=claude-haiku-5-5" in res.stdout
    assert "abstained=false" in res.stdout
    assert "cost=$" in res.stdout
    assert "budget=$" in res.stdout


def test_ask_passes_role_and_as_of_date_and_outputs_json(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, llm = _setup_ask(
        workdir, monkeypatch, doc_id="contracts/a.md", access_level="sales", text="Active term"
    )

    res = RUNNER.invoke(
        cli_main.app,
        ["ask", "Is it active?", "--role", "sales", "--as-of", "2026-06-01", "--json"],
    )

    assert res.exit_code == 0, res.output
    assert store.search_roles == [Role.SALES]
    assert llm.calls[0][2] == date(2026, 6, 1)
    data = json.loads(res.stdout)
    assert data["abstained"] is False
    assert data["role"] == "sales"
    assert data["model"] == "claude-haiku-5-5"
    assert data["input_tokens"] == 100
    assert data["output_tokens"] == 20
    assert data["generation_ms"] is not None
    assert len(data["citations"]) == 1
    assert set(data["citations"][0]) == {"chunk_id", "doc_id", "section", "cited_text"}
    assert isinstance(data["citations"][0]["chunk_id"], str)


def test_ask_pre_llm_abstention_exits_0_with_null_llm_fields_and_real_spent_budget(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _store, llm = _setup_ask(workdir, monkeypatch, score=0.50)
    ledger = workdir / ".rag/cost_ledger.jsonl"
    ledger.parent.mkdir(parents=True)
    ledger.write_text('{"cost_usd": 0.42}\n', encoding="utf-8")

    res = RUNNER.invoke(cli_main.app, ["ask", "Off-topic question?", "--json"])

    assert res.exit_code == 0, res.output
    assert llm.calls == []
    data = json.loads(res.stdout)
    assert data["abstained"] is True
    assert data["citations"] == []
    assert data["input_tokens"] is None
    assert data["output_tokens"] is None
    assert data["generation_ms"] is None
    assert data["cost_usd"] == 0.0
    assert data["budget_spent_usd"] == pytest.approx(0.42)
    assert data["budget_limit_usd"] == 5.0
    assert data["degraded"] is False


def test_ask_degrades_gracefully_when_eager_reranker_load_fails(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rag_system.retrieval.model_files import ModelFilesError
    from tests.fakes import FakeReranker

    _setup_ask(workdir, monkeypatch, score=0.90)
    monkeypatch.setenv("RAG_RETRIEVAL__RERANKER__ENABLED", "true")
    monkeypatch.setattr(
        cli_main,
        "_create_reranker",
        lambda _c, _m: FakeReranker(load_error=ModelFilesError("missing reranker")),
    )

    res = RUNNER.invoke(cli_main.app, ["ask", "What is Carllm?", "--json"])
    assert res.exit_code == 0, res.stderr
    data = json.loads(res.stdout)
    assert data["abstained"] is False
    assert data["degraded"] is True
    assert '"event": "retrieval.reranker_degraded"' in res.stderr
    assert '"level": "WARNING"' in res.stderr
    assert "What is Carllm?" not in res.stderr

    text_res = RUNNER.invoke(cli_main.app, ["ask", "What is Carllm?"])
    assert text_res.exit_code == 0, text_res.stderr
    assert "degraded=true" in text_res.stdout


def test_ask_uses_bge_m3_dense_threshold_when_configured(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RAG_EMBEDDING__MODEL", "bge-m3")

    _store, llm_pass = _setup_ask(workdir, monkeypatch, score=0.70)
    res_pass = RUNNER.invoke(cli_main.app, ["ask", "What is Carllm?", "--json"])
    assert res_pass.exit_code == 0, res_pass.stderr
    assert json.loads(res_pass.stdout)["abstained"] is False
    assert len(llm_pass.calls) == 1

    _store2, llm_abstain = _setup_ask(workdir, monkeypatch, score=0.45)
    res_abstain = RUNNER.invoke(cli_main.app, ["ask", "What is Carllm?", "--json"])
    assert res_abstain.exit_code == 0, res_abstain.stderr
    assert json.loads(res_abstain.stdout)["abstained"] is True
    assert llm_abstain.calls == []
