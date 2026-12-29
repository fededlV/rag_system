"""CLI tests for `rag reindex` and `rag download-models --model` (S8.1, S8.2)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from rag_system.cli import main
from rag_system.cli.main import app
from rag_system.retrieval import model_files, qdrant_store
from rag_system.retrieval.model_files import ModelFilesError
from tests.fakes import FakeEmbedder, FakeTokenizer, MemoryStore

pytestmark = pytest.mark.usefixtures("workdir")


def test_download_models_flag_default_with_reranker_and_all_partial_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bad = CliRunner().invoke(app, ["download-models", "--model", "nope"])
    assert bad.exit_code == 2

    downloaded: list[str] = []

    def fake_download(cache_dir: Path, model_key: str = "e5-small") -> bool:
        downloaded.append(model_key)
        return True

    monkeypatch.setattr(model_files, "download_models", fake_download)
    monkeypatch.setenv("RAG_RETRIEVAL__RERANKER__ENABLED", "true")
    res = CliRunner().invoke(app, ["download-models"])
    assert res.exit_code == 0
    assert downloaded == ["e5-small", "mmarco-minilm"]

    downloaded.clear()

    def partial_fail(cache_dir: Path, model_key: str = "e5-small") -> bool:
        downloaded.append(model_key)
        if model_key == "bge-m3":
            raise ModelFilesError("bge-m3 failed")
        return True

    monkeypatch.setattr(model_files, "download_models", partial_fail)
    partial = CliRunner().invoke(app, ["download-models", "--model", "all"])
    assert partial.exit_code == 1
    assert downloaded == ["e5-small", "bge-m3"]
    assert "bge-m3 failed" in partial.stderr


def test_reindex_builds_model_collection_recreate_and_recovery_messages(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad = CliRunner().invoke(app, ["reindex", "--embedder", "invalid"])
    assert bad.exit_code == 2

    doc = workdir / "knowledge-base" / "company" / "overview.md"
    doc.parent.mkdir(parents=True)
    doc.write_text("# Overview\nInsurellm overview.\n", encoding="utf-8")

    created_slugs: list[tuple[int, str]] = []
    store = MemoryStore()

    class _Client:
        def close(self) -> None:
            pass

    def fake_store(
        client: Any, settings: Any, *, dimension: int = 384, collection_slug: str = ""
    ) -> Any:
        created_slugs.append((dimension, collection_slug))
        store.collection = f"{settings.collection_prefix}_{collection_slug}"  # type: ignore[attr-defined]
        return store

    monkeypatch.setattr(qdrant_store, "create_client", lambda s: _Client())
    monkeypatch.setattr(main, "QdrantStore", fake_store)
    monkeypatch.setattr(
        main,
        "_create_encoder",
        lambda cache_dir, model_key="e5-small": (
            FakeTokenizer(),
            FakeEmbedder(
                model=f"fake-{model_key}@1",
                dimension=1024 if model_key == "bge-m3" else 384,
                collection_slug="bge_m3_1024"
                if model_key == "bge-m3"
                else "multilingual_e5_small_384",
            ),
        ),
    )

    first = CliRunner().invoke(app, ["reindex", "--embedder", "bge-m3"])
    assert first.exit_code == 0, first.stderr
    assert created_slugs == [(1024, "bge_m3_1024")]
    assert "collection=insurellm_bge_m3_1024" in first.stdout
    assert "embedding_model=fake-bge-m3@1" in first.stdout
    assert "added=1" in first.stdout

    rebuilt = CliRunner().invoke(app, ["reindex", "--embedder", "bge-m3", "--recreate"])
    assert rebuilt.exit_code == 0, rebuilt.stderr
    assert "added=1" in rebuilt.stdout
    assert "unchanged=0" in rebuilt.stdout

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise KeyboardInterrupt

    monkeypatch.setattr(main, "ingest", boom)
    interrupted = CliRunner().invoke(app, ["reindex", "--embedder", "bge-m3", "--recreate"])
    assert interrupted.exit_code == 1
    assert "rag reindex --embedder bge-m3" in interrupted.stderr
    assert "--recreate" not in interrupted.stderr
    assert "rag ingest" not in interrupted.stderr
