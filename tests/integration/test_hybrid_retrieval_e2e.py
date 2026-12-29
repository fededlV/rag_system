"""Integration and real-model tests for hybrid retrieval, reindex, and gates (S9.1, S9.2)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from qdrant_client import QdrantClient
from typer.testing import CliRunner

from rag_system.cli import main as cli_main
from rag_system.config import QdrantSettings, load_settings
from rag_system.domain.models import Role
from rag_system.evaluation.dataset import load_dataset
from rag_system.retrieval import dense
from rag_system.retrieval.hybrid import HybridRetriever
from rag_system.retrieval.qdrant_store import QdrantStore
from tests.fakes import FakeEmbedder, FakeTokenizer

ROOT = Path(__file__).resolve().parents[2]
RUNNER = CliRunner()
OFF_TOPIC_QUERIES = (
    "¿Cómo se prepara una tortilla de papas?",
    "What is the capital of Mars?",
    "How to fix a bicycle chain?",
)


@pytest.mark.e2e
def test_reindex_recreate_rebuilds_collection_with_fake_encoder(
    client: QdrantClient,
    qdrant_settings: QdrantSettings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    corpus = tmp_path / "kb"
    (corpus / "company").mkdir(parents=True)
    (corpus / "company" / "overview.md").write_text("# Overview\nInsurellm.\n", encoding="utf-8")

    monkeypatch.setenv("RAG_CORPUS_DIR", str(corpus))
    monkeypatch.setenv("RAG_QDRANT__COLLECTION_PREFIX", qdrant_settings.collection_prefix)
    monkeypatch.setattr(
        cli_main,
        "_create_encoder",
        lambda _c, _m="e5-small": (FakeTokenizer(), FakeEmbedder()),
    )
    collection = f"{qdrant_settings.collection_prefix}_multilingual_e5_small_384"
    try:
        first = RUNNER.invoke(cli_main.app, ["reindex", "--embedder", "e5-small"])
        assert first.exit_code == 0, first.stderr
        assert "added=1" in first.stdout

        rebuilt = RUNNER.invoke(cli_main.app, ["reindex", "--embedder", "e5-small", "--recreate"])
        assert rebuilt.exit_code == 0, rebuilt.stderr
        assert "added=1" in rebuilt.stdout
        assert "unchanged=0" in rebuilt.stdout
        assert client.count(collection).count >= 1
    finally:
        client.delete_collection(collection)


@pytest.mark.model
def test_hybrid_e5_calibration_gates_in_isolated_collection(
    store: QdrantStore,
    qdrant_settings: QdrantSettings,
) -> None:
    """Ingest e5-small into an isolated collection and assert hybrid calibration + gate checks."""
    _ = store  # ensures teardown deletes this test's collection
    rag_bin = Path(sys.executable).with_name("rag")
    env = dict(os.environ)
    env["RAG_QDRANT__COLLECTION_PREFIX"] = qdrant_settings.collection_prefix

    reindexed = subprocess.run(  # noqa: S603 - fixed CLI command
        [rag_bin, "reindex", "--embedder", "e5-small"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert reindexed.returncode == 0, reindexed.stderr

    evaluated = subprocess.run(  # noqa: S603 - fixed CLI command
        [
            rag_bin,
            "eval-retrieval",
            "--split",
            "calibration",
            "--k",
            "5",
            "--mode",
            "hybrid",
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
    assert cal["overall"]["recall"] >= 0.85
    assert cal["recall_gap"] <= 0.10


@pytest.mark.model
def test_default_bge_m3_hybrid_calibration_gates_and_evidence_separation(
    client: QdrantClient,
    qdrant_settings: QdrantSettings,
) -> None:
    """Reindex default bge-m3 in an isolated collection and assert calibration IR and gates."""
    settings = load_settings()
    assert settings.embedding.model == "bge-m3"
    assert settings.retrieval.mode == "hybrid"

    rag_bin = Path(sys.executable).with_name("rag")
    env = dict(os.environ)
    env["RAG_QDRANT__COLLECTION_PREFIX"] = qdrant_settings.collection_prefix
    collection = f"{qdrant_settings.collection_prefix}_bge_m3_1024"

    try:
        reindexed = subprocess.run(  # noqa: S603 - fixed CLI command
            [rag_bin, "reindex", "--embedder", "bge-m3"],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert reindexed.returncode == 0, reindexed.stderr

        evaluated = subprocess.run(  # noqa: S603 - fixed CLI command
            [rag_bin, "eval-retrieval", "--split", "calibration", "--k", "5", "--json"],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert evaluated.returncode == 0, evaluated.stderr
        cal = json.loads(evaluated.stdout)["splits"]["calibration"]
        assert cal["rbac_leaks"] == 0
        assert cal["overall"]["recall"] >= 0.85
        assert cal["recall_gap"] <= 0.10

        cases = [c for c in load_dataset(ROOT / "evals/dataset.jsonl") if c.split == "calibration"]
        threshold = settings.retrieval.dense_min_score("bge-m3")
        _, emb = dense.create_encoder(ROOT / settings.embedding.cache_dir, "bge-m3")
        emb.load()
        bge_store = QdrantStore(
            client,
            qdrant_settings,
            dimension=emb.dimension,
            collection_slug=emb.collection_slug,
        )
        retriever = HybridRetriever(
            emb,
            bge_store,
            mode="hybrid",
            rrf_k=settings.retrieval.rrf_k,
            prefetch_limit=settings.retrieval.prefetch_limit,
        )
        for case in cases:
            if case.expected_behavior == "answer":
                res = retriever.retrieve(case.question, case.role, top_k=5)
                assert res.evidence_score >= threshold, case.id
        for off_topic in OFF_TOPIC_QUERIES:
            res = retriever.retrieve(off_topic, Role.ADMIN, top_k=5)
            assert res.evidence_score < threshold, off_topic
    finally:
        client.delete_collection(collection)
