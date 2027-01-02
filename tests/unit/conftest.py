"""Shared fixtures for tests that load settings."""

import os
from pathlib import Path

import pytest

from rag_system.observability.store import EvaluationStore
from tests.unit.test_evaluation_store import IDENTITY

YAML = """\
log_level: INFO
corpus_dir: knowledge-base
chunking:
  max_tokens: 400
  overlap_tokens: 40
embedding:
  model: e5-small
  cache_dir: .models
qdrant:
  url: http://yaml.test:6333
  timeout_seconds: 5
  collection_prefix: insurellm
retrieval:
  mode: hybrid
  top_k: 5
  min_score: 0.80
  bge_m3_min_score: 0.66
  rrf_k: 60
  prefetch_limit: 20
  reranker:
    enabled: false
    model: mmarco-minilm
    candidates: 15
    timeout_seconds: 2.0
    min_score: 0.50
generation:
  model: claude-haiku-5-5
  prompt_version: v1
  api_base_url: https://api.anthropic.com
  api_version: "2023-06-01"
  timeout_seconds: 30
  max_output_tokens: 1024
budget:
  pricing_file: configs/pricing.yaml
  ledger_path: .rag/cost_ledger.jsonl
  max_budget_usd: 5.0
  max_cost_per_query_usd: 0.05
  warn_threshold_ratio: 0.80
resilience:
  retry:
    max_attempts: 3
    base_delay_seconds: 0.5
    max_delay_seconds: 8.0
    jitter_ratio: 0.25
  circuit_breaker:
    failure_threshold: 3
    recovery_timeout_seconds: 30.0
    half_open_max_calls: 1
  cache:
    enabled: true
    path: .rag/response_cache.sqlite3
    ttl_seconds: 86400
    max_entries: 1000
security:
  max_query_chars: 2000
  rate_limit:
    enabled: true
    max_requests: 30
    window_seconds: 60.0
api:
  host: 127.0.0.1
  port: 8000
  keys_path: .rag/api_keys.json
  max_concurrent_queries: 4
  max_body_bytes: 65536
  web_dir: web/dist
evaluation:
  store_path: .rag/eval.sqlite3
  trace_enabled: true
  reports_dir: evals/reports
  final_subset: evals/final_subset.json
  routine_judge_model: claude-haiku-5-5
  final_judge_model: claude-sonnet-5-6
  judge_effort: low
  judge_max_output_tokens: 4096
  timeout_seconds: 120
  max_cost_per_call_usd: 0.10
  max_run_cost_usd: 1.00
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


@pytest.fixture
def store(tmp_path: Path) -> EvaluationStore:
    """An evaluation store with one started run, `run`."""
    store = EvaluationStore(tmp_path / "eval.sqlite3")
    store.create_run("run", IDENTITY, git_commit=None, git_dirty=False)
    return store
