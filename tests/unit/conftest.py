"""Shared fixtures for tests that load settings."""

import os
from pathlib import Path

import pytest

YAML = """\
log_level: INFO
corpus_dir: knowledge-base
chunking:
  max_tokens: 400
  overlap_tokens: 40
embedding:
  cache_dir: .models
qdrant:
  url: http://yaml.test:6333
  timeout_seconds: 5
  collection_prefix: insurellm
retrieval:
  top_k: 5
  min_score: 0.80
generation:
  model: claude-haiku-5-5
  api_base_url: https://api.anthropic.com
  api_version: "2023-06-01"
  timeout_seconds: 30
  max_output_tokens: 1024
budget:
  pricing_file: configs/pricing.yaml
  ledger_path: .rag/cost_ledger.jsonl
  max_budget_usd: 5.0
  max_cost_per_query_usd: 0.05
"""


def write_yaml(workdir: Path, text: str) -> None:
    (workdir / "configs").mkdir(exist_ok=True)
    (workdir / "configs/settings.yaml").write_text(text, encoding="utf-8")


@pytest.fixture
def workdir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Work in an empty project, isolated from the developer's `.env` and environment."""
    for name in list(os.environ):
        if name.startswith("RAG_") or name == "ANTHROPIC_API_KEY":
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)
    write_yaml(tmp_path, YAML)
    return tmp_path
