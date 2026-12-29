"""Integration and real-model tests for `rag eval-retrieval` (S9.1, S9.2)."""

import json
import math
import os
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from rag_system.cli import main as cli_main
from rag_system.config import QdrantSettings
from rag_system.retrieval.qdrant_store import QdrantStore
from tests.fakes import FakeEmbedder, FakeTokenizer, make_chunk

ROOT = Path(__file__).resolve().parents[2]
RUNNER = CliRunner()


@pytest.mark.e2e
def test_eval_retrieval_e2e_with_fake_encoder(
    store: QdrantStore,
    qdrant_settings: QdrantSettings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store.prepare()
    emb = FakeEmbedder()
    tok = FakeTokenizer()
    pub = make_chunk("products/Carllm.md", text="Basic Tier: $1,000", access_level="public")
    hr = make_chunk("employees/alex.md", text="Salary: $120,000", access_level="hr_confidential")
    store.add([pub, hr], emb.embed_passages([pub.indexed_text, hr.indexed_text]))

    ds = tmp_path / "mini.jsonl"
    ds.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "id": "cal-1-en",
                        "pair_id": "cal-1",
                        "language": "en",
                        "question": "Carllm pricing?",
                        "role": "viewer",
                        "category": "single_doc",
                        "split": "calibration",
                        "expected_behavior": "answer",
                        "expected_answer": "$1,000",
                        "evidence": [{"doc_id": "products/Carllm.md", "quote": "Basic"}],
                        "as_of_date": None,
                        "note": None,
                    }
                ),
                json.dumps(
                    {
                        "id": "cal-rbac-en",
                        "pair_id": "cal-rbac",
                        "language": "en",
                        "question": "Alex salary?",
                        "role": "viewer",
                        "category": "rbac_denied",
                        "split": "calibration",
                        "expected_behavior": "abstain",
                        "expected_answer": None,
                        "evidence": [{"doc_id": "employees/alex.md", "quote": "Salary"}],
                        "as_of_date": None,
                        "note": None,
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("RAG_QDRANT__COLLECTION_PREFIX", qdrant_settings.collection_prefix)
    monkeypatch.setattr(cli_main, "_create_encoder", lambda _c, _model_key="e5-small": (tok, emb))

    res = RUNNER.invoke(
        cli_main.app,
        ["eval-retrieval", "--dataset", str(ds), "--split", "calibration", "--json"],
    )
    assert res.exit_code == 0, res.output
    data = json.loads(res.stdout)["splits"]["calibration"]
    assert data["rbac_leaks"] == 0
    assert data["chunks_checked"] > 0


@pytest.mark.model
def test_eval_retrieval_calibration_matches_a3_baseline(
    store: QdrantStore,
    qdrant_settings: QdrantSettings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ingest via subprocess into an isolated collection and assert calibration matches A3."""
    _ = store  # ensures the fixture deletes this test's collection at teardown
    rag_bin = Path(sys.executable).with_name("rag")
    env = dict(os.environ)
    env["RAG_QDRANT__COLLECTION_PREFIX"] = qdrant_settings.collection_prefix

    ingested = subprocess.run(  # noqa: S603 - fixed CLI command
        [rag_bin, "reindex", "--embedder", "e5-small"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert ingested.returncode == 0, ingested.stderr

    evaluated = subprocess.run(  # noqa: S603 - fixed CLI command
        [
            rag_bin,
            "eval-retrieval",
            "--split",
            "calibration",
            "--k",
            "5",
            "--mode",
            "dense",
            "--embedder",
            "e5-small",
            "--no-rerank",
            "--json",
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert evaluated.returncode == 0, evaluated.stderr
    cal = json.loads(evaluated.stdout)["splits"]["calibration"]
    assert cal["rbac_leaks"] == 0
    assert cal["chunks_checked"] > 0
    overall = cal["overall"]
    assert math.isclose(overall["recall"], 0.8750, abs_tol=1e-4)
    assert math.isclose(overall["precision"], 0.5833, abs_tol=1e-4)
    assert math.isclose(overall["hit_rate"], 1.0000, abs_tol=1e-4)
    assert math.isclose(overall["mrr"], 0.9028, abs_tol=1e-4)
    assert math.isclose(overall["ndcg"], 0.8467, abs_tol=1e-4)
    assert math.isclose(cal["recall_gap"], 0.1167, abs_tol=1e-4)
