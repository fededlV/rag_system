"""Unit tests for `rag eval-abstention` CLI command (S7.2)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from rag_system.cli import main as cli_main
from rag_system.retrieval import qdrant_store
from tests.fakes import FakeEmbedder, FakeTokenizer, MemoryStore, make_chunk

ROOT = Path(__file__).resolve().parents[2]
RUNNER = CliRunner()


def _setup(workdir: Path, monkeypatch: pytest.MonkeyPatch) -> MemoryStore:
    shutil.copytree(ROOT / "evals", workdir / "evals")
    store = MemoryStore()
    emb = FakeEmbedder()
    tok = FakeTokenizer()
    chunk = make_chunk("products/Markellm.md", text="Markellm pricing", access_level="public")
    store.add([chunk], emb.embed_passages([chunk.indexed_text]))

    class _DummyClient:
        def close(self) -> None:
            return

    monkeypatch.setattr(qdrant_store, "create_client", lambda _s: _DummyClient())
    monkeypatch.setattr(cli_main, "QdrantStore", lambda *_a, **_kw: store)
    monkeypatch.setattr(cli_main, "_create_encoder", lambda _c, _m="e5-small": (tok, emb))
    return store


def test_eval_abstention_text_json_and_threshold_override(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup(workdir, monkeypatch)

    res = RUNNER.invoke(
        cli_main.app,
        ["eval-abstention", "--split", "calibration", "--threshold", "0.50"],
    )
    assert res.exit_code == 0, res.output
    assert "abstention_accuracy=" in res.stdout
    assert "false_abstentions=" in res.stdout
    assert "rbac_leaks=0" in res.stdout

    res_json = RUNNER.invoke(
        cli_main.app,
        ["eval-abstention", "--split", "calibration", "--threshold", "0.50", "--json"],
    )
    assert res_json.exit_code == 0, res_json.output
    payload = json.loads(res_json.stdout)
    assert payload["threshold"] == 0.50
    cal = payload["splits"]["calibration"]
    assert cal["case_count"] == 16
    assert cal["rbac_leaks"] == 0
    assert "false_abstentions" in cal
    assert "false_abstention_rate" in cal


def test_eval_abstention_rejects_invalid_args_and_empty_index(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _setup(workdir, monkeypatch)

    assert RUNNER.invoke(cli_main.app, ["eval-abstention", "--split", "bad"]).exit_code == 2
    assert RUNNER.invoke(cli_main.app, ["eval-abstention", "--k", "0"]).exit_code == 2
    assert RUNNER.invoke(cli_main.app, ["eval-abstention", "--threshold", "1.5"]).exit_code == 2

    store.delete(["products/Markellm.md"])
    res_empty = RUNNER.invoke(cli_main.app, ["eval-abstention", "--split", "calibration"])
    assert res_empty.exit_code == 1

    # Invalid dataset path -> exit 2.
    res_ds = RUNNER.invoke(
        cli_main.app, ["eval-abstention", "--dataset", str(workdir / "missing.jsonl")]
    )
    assert res_ds.exit_code == 2

    # RBAC leak detected -> exit 1.
    from rag_system.domain.errors import VectorStoreError
    from rag_system.domain.models import ScoredChunk

    hr_chunk = make_chunk("employees/alex.md", text="Salary", access_level="hr_confidential")
    store.search_hybrid = lambda *_a, **_kw: [  # type: ignore[method-assign]
        ScoredChunk(chunk=hr_chunk, score=0.03, dense_score=0.80)
    ]
    res_leak = RUNNER.invoke(cli_main.app, ["eval-abstention", "--split", "calibration"])
    assert res_leak.exit_code == 1
    assert "RBAC leak" in res_leak.stderr

    # Runtime VectorStoreError -> exit 1.
    def _boom(*_a: object, **_kw: object) -> list[ScoredChunk]:
        raise VectorStoreError("qdrant down")

    store.search_hybrid = _boom  # type: ignore[method-assign]
    res_err = RUNNER.invoke(cli_main.app, ["eval-abstention", "--split", "calibration"])
    assert res_err.exit_code == 1
    assert "qdrant down" in res_err.stderr
