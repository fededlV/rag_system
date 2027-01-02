"""Settings precedence, validation, and secret masking.

Covers S2.1, S2.3, and S2.4 of 00-foundation, S8.5 of 02-ingestion-pipeline, and S1.1 of
07-api-service.
"""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from rag_system.config import Settings, SettingsError, load_settings
from tests.unit.conftest import YAML, write_yaml

ROOT = Path(__file__).resolve().parents[2]
SENTINEL = "sentinel-3f9a1c"

pytestmark = pytest.mark.usefixtures("workdir")


def write_dotenv(workdir: Path, text: str) -> None:
    (workdir / ".env").write_text(text, encoding="utf-8")


def rejection() -> str:
    with pytest.raises(SettingsError) as caught:
        load_settings()
    assert SENTINEL not in str(caught.value)
    assert SENTINEL not in repr(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
    return str(caught.value)


def test_environment_wins_over_dotenv_and_dotenv_over_yaml(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert load_settings().qdrant.url.host == "yaml.test"

    write_dotenv(workdir, "RAG_QDRANT__URL=http://dotenv.test:6333\n")
    assert load_settings().qdrant.url.host == "dotenv.test"

    monkeypatch.setenv("RAG_QDRANT__URL", "http://environment.test:6333")
    settings = load_settings()
    assert settings.qdrant.url.host == "environment.test"
    assert settings.qdrant.timeout_seconds == 5
    assert settings.log_level == "INFO"


def test_api_key_follows_the_same_precedence(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert load_settings().anthropic_api_key is None

    write_dotenv(workdir, "ANTHROPIC_API_KEY=from-dotenv\n")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "from-environment")

    key = load_settings().anthropic_api_key
    assert key is not None
    assert key.get_secret_value() == "from-environment"


def test_config_file_variable_replaces_the_yaml_path(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (workdir / "other.yaml").write_text(YAML.replace("INFO", "DEBUG"), encoding="utf-8")
    monkeypatch.setenv("RAG_CONFIG_FILE", "other.yaml")

    assert load_settings().log_level == "DEBUG"


def test_variables_without_the_prefix_are_ignored(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_dotenv(workdir, "QDRANT_HOST_PORT=7000\n")
    monkeypatch.setenv("QDRANT__URL", "http://ignored.test")

    assert load_settings().qdrant.url.host == "yaml.test"


@pytest.mark.parametrize(
    ("name", "value", "key"),
    [
        ("RAG_UNKNOWN", SENTINEL, "unknown"),
        ("RAG_QDRANT__UNKNOWN", SENTINEL, "qdrant.unknown"),
        ("RAG_QDRANT", SENTINEL, "qdrant"),
        ("RAG_qdrant__url", f"http://{SENTINEL}", "qdrant__url"),
        ("RAG_ANTHROPIC_API_KEY", SENTINEL, "anthropic_api_key"),
        ("RAG_QDRANT__URL", f"ftp://{SENTINEL}", "qdrant.url"),
        ("RAG_QDRANT__URL", SENTINEL, "qdrant.url"),
        ("RAG_QDRANT__TIMEOUT_SECONDS", SENTINEL, "qdrant.timeout_seconds"),
        ("RAG_QDRANT__TIMEOUT_SECONDS", "0", "qdrant.timeout_seconds"),
        ("RAG_QDRANT__TIMEOUT_SECONDS", "-1", "qdrant.timeout_seconds"),
        ("RAG_QDRANT__TIMEOUT_SECONDS", "nan", "qdrant.timeout_seconds"),
        ("RAG_QDRANT__TIMEOUT_SECONDS", "inf", "qdrant.timeout_seconds"),
        ("RAG_LOG_LEVEL", SENTINEL, "log_level"),
        ("RAG_CORPUS_DIR", "", "corpus_dir"),
        ("RAG_EMBEDDING__CACHE_DIR", "", "embedding.cache_dir"),
        ("RAG_CHUNKING__MAX_TOKENS", SENTINEL, "chunking.max_tokens"),
        ("RAG_CHUNKING__MAX_TOKENS", "0", "chunking.max_tokens"),
        ("RAG_CHUNKING__MAX_TOKENS", "513", "chunking.max_tokens"),
        ("RAG_CHUNKING__MAX_TOKENS", "400.5", "chunking.max_tokens"),
        ("RAG_CHUNKING__OVERLAP_TOKENS", "-1", "chunking.overlap_tokens"),
        ("RAG_QDRANT__COLLECTION_PREFIX", "", "qdrant.collection_prefix"),
        ("RAG_QDRANT__COLLECTION_PREFIX", f"A{SENTINEL}", "qdrant.collection_prefix"),
        ("RAG_QDRANT__COLLECTION_PREFIX", "1abc", "qdrant.collection_prefix"),
        ("RAG_RETRIEVAL__TOP_K", "0", "retrieval.top_k"),
        ("RAG_RETRIEVAL__TOP_K", "51", "retrieval.top_k"),
        ("RAG_RETRIEVAL__MIN_SCORE", "-0.01", "retrieval.min_score"),
        ("RAG_RETRIEVAL__MIN_SCORE", "1.01", "retrieval.min_score"),
        ("RAG_RETRIEVAL__MIN_SCORE", "nan", "retrieval.min_score"),
        ("RAG_EMBEDDING__MODEL", SENTINEL, "embedding.model"),
        ("RAG_RETRIEVAL__MODE", SENTINEL, "retrieval.mode"),
        ("RAG_RETRIEVAL__BGE_M3_MIN_SCORE", "-0.1", "retrieval.bge_m3_min_score"),
        ("RAG_RETRIEVAL__BGE_M3_MIN_SCORE", "1.1", "retrieval.bge_m3_min_score"),
        ("RAG_RETRIEVAL__BGE_M3_MIN_SCORE", "nan", "retrieval.bge_m3_min_score"),
        ("RAG_RETRIEVAL__RRF_K", "0", "retrieval.rrf_k"),
        ("RAG_RETRIEVAL__RRF_K", "1001", "retrieval.rrf_k"),
        ("RAG_RETRIEVAL__PREFETCH_LIMIT", "0", "retrieval.prefetch_limit"),
        ("RAG_RETRIEVAL__PREFETCH_LIMIT", "201", "retrieval.prefetch_limit"),
        ("RAG_RETRIEVAL__RERANKER__ENABLED", "1", "retrieval.reranker.enabled"),
        ("RAG_RETRIEVAL__RERANKER__ENABLED", "yes", "retrieval.reranker.enabled"),
        ("RAG_RETRIEVAL__RERANKER__ENABLED", SENTINEL, "retrieval.reranker.enabled"),
        ("RAG_RETRIEVAL__RERANKER__MODEL", SENTINEL, "retrieval.reranker.model"),
        ("RAG_RETRIEVAL__RERANKER__CANDIDATES", "0", "retrieval.reranker.candidates"),
        ("RAG_RETRIEVAL__RERANKER__CANDIDATES", "101", "retrieval.reranker.candidates"),
        ("RAG_RETRIEVAL__RERANKER__TIMEOUT_SECONDS", "0", "retrieval.reranker.timeout_seconds"),
        ("RAG_RETRIEVAL__RERANKER__TIMEOUT_SECONDS", "inf", "retrieval.reranker.timeout_seconds"),
        ("RAG_RETRIEVAL__RERANKER__MIN_SCORE", "-0.01", "retrieval.reranker.min_score"),
        ("RAG_RETRIEVAL__RERANKER__MIN_SCORE", "1.01", "retrieval.reranker.min_score"),
        ("RAG_RETRIEVAL__RERANKER__MIN_SCORE", "nan", "retrieval.reranker.min_score"),
        ("RAG_GENERATION__MODEL", "   ", "generation.model"),
        (
            "RAG_GENERATION__API_BASE_URL",
            f"http://{SENTINEL}.example.com",
            "generation.api_base_url",
        ),
        (
            "RAG_GENERATION__API_BASE_URL",
            f"https://user:{SENTINEL}@api.anthropic.com",
            "generation.api_base_url",
        ),
        (
            "RAG_GENERATION__API_BASE_URL",
            f"https://api.anthropic.com?q={SENTINEL}",
            "generation.api_base_url",
        ),
        (
            "RAG_GENERATION__API_BASE_URL",
            f"https://api.anthropic.com#{SENTINEL}",
            "generation.api_base_url",
        ),
        ("RAG_GENERATION__API_VERSION", "", "generation.api_version"),
        ("RAG_GENERATION__TIMEOUT_SECONDS", "0", "generation.timeout_seconds"),
        ("RAG_GENERATION__TIMEOUT_SECONDS", "inf", "generation.timeout_seconds"),
        ("RAG_GENERATION__MAX_OUTPUT_TOKENS", "0", "generation.max_output_tokens"),
        ("RAG_GENERATION__MAX_OUTPUT_TOKENS", "8193", "generation.max_output_tokens"),
        ("RAG_BUDGET__PRICING_FILE", " ", "budget.pricing_file"),
        ("RAG_BUDGET__LEDGER_PATH", "", "budget.ledger_path"),
        ("RAG_BUDGET__MAX_BUDGET_USD", "0", "budget.max_budget_usd"),
        ("RAG_BUDGET__MAX_COST_PER_QUERY_USD", "-0.01", "budget.max_cost_per_query_usd"),
    ],
)
def test_invalid_variable_is_named_with_its_source(
    workdir: Path, monkeypatch: pytest.MonkeyPatch, name: str, value: str, key: str
) -> None:
    write_dotenv(workdir, f"{name}={value}\n")
    message = rejection()
    assert key in message
    assert f"{name} in .env" in message

    write_dotenv(workdir, "")
    monkeypatch.setenv(name, value)
    message = rejection()
    assert key in message
    assert f"{name} in the environment" in message


@pytest.mark.parametrize(
    ("known", "value", "unknown"),
    [
        ("RAG_QDRANT__URL", "http://known.test", "RAG_QDRANT__URL__EXTRA"),
        ("RAG_LOG_LEVEL", "INFO", "RAG_LOG_LEVEL__EXTRA"),
        ("RAG_QDRANT__URL", "http://known.test", "RAG_QDRANT"),
        ("RAG_LOG_LEVEL", "INFO", "RAG_LOGGING__LEVEL"),
    ],
)
@pytest.mark.parametrize("known_in_dotenv", [True, False])
@pytest.mark.parametrize("unknown_in_dotenv", [True, False])
def test_unknown_variable_is_never_hidden_by_a_known_one(
    workdir: Path,
    monkeypatch: pytest.MonkeyPatch,
    known: str,
    value: str,
    unknown: str,
    known_in_dotenv: bool,
    unknown_in_dotenv: bool,
) -> None:
    dotenv = ""
    for name, content, in_dotenv in (
        (known, value, known_in_dotenv),
        (unknown, SENTINEL, unknown_in_dotenv),
    ):
        if in_dotenv:
            dotenv += f"{name}={content}\n"
        else:
            monkeypatch.setenv(name, content)
    write_dotenv(workdir, dotenv)

    source = ".env" if unknown_in_dotenv else "the environment"
    assert f"{unknown} in {source}" in rejection()


@pytest.mark.parametrize(
    ("text", "variable", "value", "key"),
    [
        (f"log_level: INFO\nqdrant: {SENTINEL}\n", "RAG_QDRANT__URL", "http://a.test", "qdrant"),
        (YAML.replace("INFO", f"{{extra: {SENTINEL}}}"), "RAG_LOG_LEVEL", "INFO", "log_level"),
        (YAML.replace("INFO", f"[{SENTINEL}]"), "RAG_LOG_LEVEL", "INFO", "log_level"),
    ],
)
def test_variable_does_not_hide_yaml_with_the_wrong_structure(
    workdir: Path,
    monkeypatch: pytest.MonkeyPatch,
    text: str,
    variable: str,
    value: str,
    key: str,
) -> None:
    write_yaml(workdir, text)
    monkeypatch.setenv(variable, value)

    assert f"{key} (configs/settings.yaml)" in rejection()


def test_variables_can_fill_an_empty_yaml_section(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prefix, _, rest = YAML.partition("qdrant:")
    after_qdrant = rest.partition("retrieval:")[2]
    write_yaml(workdir, prefix + "qdrant:\nretrieval:" + after_qdrant)
    monkeypatch.setenv("RAG_QDRANT__URL", "http://environment.test")
    monkeypatch.setenv("RAG_QDRANT__TIMEOUT_SECONDS", "2")
    monkeypatch.setenv("RAG_QDRANT__COLLECTION_PREFIX", "other")

    assert load_settings().qdrant.timeout_seconds == 2


def test_config_file_variable_is_unknown_in_dotenv(workdir: Path) -> None:
    write_dotenv(workdir, "RAG_CONFIG_FILE=other.yaml\n")

    assert "RAG_CONFIG_FILE in .env" in rejection()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (YAML + f"unknown: {SENTINEL}\n", "unknown"),
        (YAML + f"  unknown: {SENTINEL}\n", "evaluation.unknown"),
        (YAML + f"anthropic_api_key: {SENTINEL}\n", "anthropic_api_key"),
        (YAML + "anthropic_api_key: null\n", "anthropic_api_key"),
        (YAML + f"1: {SENTINEL}\n", "1"),
        (YAML.replace("INFO", SENTINEL), "log_level"),
        (YAML.replace("log_level: INFO\n", ""), "log_level"),
        (f"key: [{SENTINEL}\n", "line"),
        (f"- {SENTINEL}\n", "mapping"),
        ("date: 2026-99-99\n", "malformed"),
        ("", "qdrant"),
    ],
)
def test_invalid_yaml_names_the_key_and_the_file(workdir: Path, text: str, expected: str) -> None:
    write_yaml(workdir, text)

    message = rejection()

    assert expected in message
    assert "configs/settings.yaml" in message


@pytest.mark.parametrize(
    ("line", "key"),
    [
        ("corpus_dir: knowledge-base\n", "corpus_dir"),
        ("  max_tokens: 400\n", "chunking.max_tokens"),
        ("  overlap_tokens: 40\n", "chunking.overlap_tokens"),
        ("  cache_dir: .models\n", "embedding.cache_dir"),
        ("  model: e5-small\n", "embedding.model"),
        ("  collection_prefix: insurellm\n", "qdrant.collection_prefix"),
        ("  mode: hybrid\n", "retrieval.mode"),
        ("  bge_m3_min_score: 0.66\n", "retrieval.bge_m3_min_score"),
        ("  prompt_version: v1\n", "generation.prompt_version"),
        ("  warn_threshold_ratio: 0.80\n", "budget.warn_threshold_ratio"),
        ("    max_attempts: 3\n", "resilience.retry.max_attempts"),
        ("    base_delay_seconds: 0.5\n", "resilience.retry.base_delay_seconds"),
        ("    max_delay_seconds: 8.0\n", "resilience.retry.max_delay_seconds"),
        ("    jitter_ratio: 0.25\n", "resilience.retry.jitter_ratio"),
        ("    failure_threshold: 3\n", "resilience.circuit_breaker.failure_threshold"),
        (
            "    recovery_timeout_seconds: 30.0\n",
            "resilience.circuit_breaker.recovery_timeout_seconds",
        ),
        ("    half_open_max_calls: 1\n", "resilience.circuit_breaker.half_open_max_calls"),
        ("    path: .rag/response_cache.sqlite3\n", "resilience.cache.path"),
        ("    ttl_seconds: 86400\n", "resilience.cache.ttl_seconds"),
        ("    max_entries: 1000\n", "resilience.cache.max_entries"),
        ("  max_query_chars: 2000\n", "security.max_query_chars"),
        ("    max_requests: 30\n", "security.rate_limit.max_requests"),
        ("    window_seconds: 60.0\n", "security.rate_limit.window_seconds"),
        ("  rrf_k: 60\n", "retrieval.rrf_k"),
        ("  prefetch_limit: 20\n", "retrieval.prefetch_limit"),
        ("    enabled: false\n", "retrieval.reranker.enabled"),
        ("    model: mmarco-minilm\n", "retrieval.reranker.model"),
        ("    candidates: 15\n", "retrieval.reranker.candidates"),
        ("    timeout_seconds: 2.0\n", "retrieval.reranker.timeout_seconds"),
        ("    min_score: 0.50\n", "retrieval.reranker.min_score"),
    ],
)
def test_missing_ingestion_setting_is_named(workdir: Path, line: str, key: str) -> None:
    assert line in YAML
    write_yaml(workdir, YAML.replace(line, ""))

    assert f"{key} (configs/settings.yaml)" in rejection()


@pytest.mark.parametrize(
    ("old", "new", "key"),
    [
        ("corpus_dir: knowledge-base", "corpus_dir: '  '", "corpus_dir"),
        ("cache_dir: .models", "cache_dir:", "embedding.cache_dir"),
        ("max_tokens: 400", "max_tokens: true", "chunking.max_tokens"),
        ("overlap_tokens: 40", "overlap_tokens: false", "chunking.overlap_tokens"),
        ("prefix: insurellm", 'prefix: "insurellm\\n"', "qdrant.collection_prefix"),
        ("top_k: 5", "top_k: true", "retrieval.top_k"),
        ("rrf_k: 60", "rrf_k: true", "retrieval.rrf_k"),
        ("prefetch_limit: 20", "prefetch_limit: false", "retrieval.prefetch_limit"),
        ("candidates: 15", "candidates: true", "retrieval.reranker.candidates"),
        ("enabled: false", "enabled: 0", "retrieval.reranker.enabled"),
        ("max_output_tokens: 1024", "max_output_tokens: false", "generation.max_output_tokens"),
    ],
)
def test_invalid_ingestion_setting_in_yaml_is_named(
    workdir: Path, old: str, new: str, key: str
) -> None:
    assert old in YAML
    write_yaml(workdir, YAML.replace(old, new))

    assert f"{key} (configs/settings.yaml)" in rejection()


@pytest.mark.parametrize(
    ("variable", "value", "overlap_origin", "max_origin"),
    [
        (
            "RAG_CHUNKING__OVERLAP_TOKENS",
            "400",
            "RAG_CHUNKING__OVERLAP_TOKENS in the environment",
            "configs/settings.yaml",
        ),
        (
            "RAG_CHUNKING__MAX_TOKENS",
            "40",
            "configs/settings.yaml",
            "RAG_CHUNKING__MAX_TOKENS in the environment",
        ),
    ],
)
def test_overlap_that_is_not_lower_names_both_keys_with_their_origins(
    monkeypatch: pytest.MonkeyPatch,
    variable: str,
    value: str,
    overlap_origin: str,
    max_origin: str,
) -> None:
    monkeypatch.setenv(variable, value)
    # Another invalid section must not hide this problem.
    monkeypatch.setenv("RAG_LOG_LEVEL", SENTINEL)

    message = rejection()

    assert f"chunking.overlap_tokens ({overlap_origin})" in message
    assert f"chunking.max_tokens ({max_origin})" in message
    assert "log_level" in message


@pytest.mark.parametrize(("max_tokens", "overlap"), [("1", "0"), ("512", "511")])
def test_limits_of_the_chunk_size_are_accepted(
    monkeypatch: pytest.MonkeyPatch, max_tokens: str, overlap: str
) -> None:
    monkeypatch.setenv("RAG_CHUNKING__MAX_TOKENS", max_tokens)
    monkeypatch.setenv("RAG_CHUNKING__OVERLAP_TOKENS", overlap)

    chunking = load_settings().chunking

    assert (chunking.max_tokens, chunking.overlap_tokens) == (int(max_tokens), int(overlap))


def test_missing_or_undecodable_yaml_names_the_file(workdir: Path) -> None:
    (workdir / "configs/settings.yaml").write_bytes(b"\xff\xfe\x00")
    assert "configs/settings.yaml" in rejection()

    (workdir / "configs/settings.yaml").unlink()
    assert "configs/settings.yaml" in rejection()


def test_undecodable_dotenv_names_the_file(workdir: Path) -> None:
    (workdir / ".env").write_bytes(b"RAG_LOG_LEVEL=\xff\n")

    assert ".env" in rejection()


def test_every_problem_is_reported_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RAG_LOG_LEVEL", "LOUD")
    monkeypatch.setenv("RAG_UNKNOWN", "1")

    message = rejection()

    assert "RAG_LOG_LEVEL" in message
    assert "RAG_UNKNOWN" in message


def test_api_key_is_masked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", SENTINEL)

    settings = load_settings()

    assert settings.anthropic_api_key is not None
    assert settings.anthropic_api_key.get_secret_value() == SENTINEL
    for output in (repr(settings), str(settings), settings.model_dump_json()):
        assert SENTINEL not in output


def test_env_example_and_versioned_yaml_validate(workdir: Path) -> None:
    shutil.copy(ROOT / ".env.example", workdir / ".env")
    shutil.copy(ROOT / "configs/settings.yaml", workdir / "configs/settings.yaml")

    settings = load_settings()

    assert isinstance(settings, Settings)
    assert settings.anthropic_api_key is None
    assert settings.corpus_dir == Path("knowledge-base")
    assert settings.chunking.max_tokens == 400
    assert settings.chunking.overlap_tokens == 40
    assert settings.embedding.model == "bge-m3"
    assert settings.embedding.cache_dir == Path(".models")
    assert settings.qdrant.collection_prefix == "insurellm"
    assert settings.retrieval.mode == "hybrid"
    assert settings.retrieval.top_k == 5
    assert settings.retrieval.min_score == 0.80
    assert settings.retrieval.bge_m3_min_score == 0.66
    assert settings.retrieval.rrf_k == 60
    assert settings.retrieval.prefetch_limit == 20
    assert settings.retrieval.reranker.enabled is False
    assert settings.retrieval.reranker.model == "mmarco-minilm"
    assert settings.retrieval.reranker.candidates == 15
    assert settings.retrieval.reranker.timeout_seconds == 2.0
    assert settings.retrieval.reranker.min_score == 0.50
    assert settings.retrieval.dense_min_score("e5-small") == 0.80
    assert settings.retrieval.dense_min_score("bge-m3") == 0.66
    assert settings.generation.model == "claude-haiku-5-5"
    assert settings.generation.prompt_version == "v1"
    assert str(settings.generation.api_base_url).rstrip("/") == "https://api.anthropic.com"
    assert settings.generation.api_version == "2023-06-01"
    assert settings.generation.timeout_seconds == 30
    assert settings.generation.max_output_tokens == 4096
    assert settings.budget.pricing_file == Path("configs/pricing.yaml")
    assert settings.budget.ledger_path == Path(".rag/cost_ledger.jsonl")
    assert settings.budget.max_budget_usd == 5.0
    assert settings.budget.max_cost_per_query_usd == 0.05
    assert settings.budget.warn_threshold_ratio == 0.80
    assert settings.evaluation.model_dump() == {
        "store_path": Path(".rag/eval.sqlite3"),
        "trace_enabled": True,
        "reports_dir": Path("evals/reports"),
        "final_subset": Path("evals/final_subset.json"),
        "routine_judge_model": "claude-haiku-5-5",
        "final_judge_model": "claude-sonnet-5-6",
        "judge_effort": "low",
        "judge_max_output_tokens": 4096,
        "timeout_seconds": 120.0,
        "max_cost_per_call_usd": 0.15,
        "max_run_cost_usd": 1.00,
    }
    assert settings.resilience.retry.max_attempts == 3
    assert settings.resilience.retry.base_delay_seconds == 0.5
    assert settings.resilience.retry.max_delay_seconds == 8.0
    assert settings.resilience.retry.jitter_ratio == 0.25
    assert settings.resilience.circuit_breaker.failure_threshold == 3
    assert settings.resilience.circuit_breaker.recovery_timeout_seconds == 30.0
    assert settings.resilience.circuit_breaker.half_open_max_calls == 1
    assert settings.resilience.cache.enabled is True
    assert settings.resilience.cache.path == Path(".rag/response_cache.sqlite3")
    assert settings.resilience.cache.ttl_seconds == 86400
    assert settings.resilience.cache.max_entries == 1000
    assert settings.security.max_query_chars == 2000
    assert settings.security.rate_limit.enabled is True
    assert settings.security.rate_limit.max_requests == 30
    assert settings.security.rate_limit.window_seconds == 60.0
    assert settings.api.model_dump() == {
        "host": "127.0.0.1",
        "port": 8000,
        "keys_path": Path(".rag/api_keys.json"),
        "max_concurrent_queries": 4,
        "max_body_bytes": 65536,
        "web_dir": Path("web/dist"),
    }


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:8080",
        "http://localhost:8080",
        "http://[::1]:8080",
        "https://api.anthropic.com",
    ],
)
def test_api_base_url_allows_https_and_loopback_http(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    monkeypatch.setenv("RAG_GENERATION__API_BASE_URL", url)

    assert load_settings().generation.api_base_url is not None


@pytest.mark.parametrize(
    ("variable", "value", "query_origin", "budget_origin"),
    [
        (
            "RAG_BUDGET__MAX_COST_PER_QUERY_USD",
            "5.01",
            "RAG_BUDGET__MAX_COST_PER_QUERY_USD in the environment",
            "configs/settings.yaml",
        ),
        (
            "RAG_BUDGET__MAX_BUDGET_USD",
            "0.04",
            "configs/settings.yaml",
            "RAG_BUDGET__MAX_BUDGET_USD in the environment",
        ),
    ],
)
def test_per_query_cap_above_total_budget_names_both_keys_with_origins(
    monkeypatch: pytest.MonkeyPatch,
    variable: str,
    value: str,
    query_origin: str,
    budget_origin: str,
) -> None:
    monkeypatch.setenv(variable, value)

    message = rejection()

    assert f"budget.max_cost_per_query_usd ({query_origin})" in message
    assert f"budget.max_budget_usd ({budget_origin})" in message


@pytest.mark.parametrize(
    ("name", "code"),
    [(".env", 0), (".models/model.onnx", 0), (".rag/cost_ledger.jsonl", 0), (".env.example", 1)],
)
def test_secrets_and_model_files_cannot_be_committed(workdir: Path, name: str, code: int) -> None:
    git = shutil.which("git")
    assert git is not None, "git is required"
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env |= {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
    shutil.copy(ROOT / ".gitignore", workdir / ".gitignore")
    subprocess.run([git, "init", "-q"], cwd=workdir, env=env, check=True)  # noqa: S603

    result = subprocess.run([git, "check-ignore", "-q", name], cwd=workdir, env=env, check=False)  # noqa: S603

    assert result.returncode == code


def test_reranker_enabled_accepts_case_insensitive_env_booleans(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RAG_RETRIEVAL__RERANKER__ENABLED", "True")
    assert load_settings().retrieval.reranker.enabled is True

    monkeypatch.setenv("RAG_RETRIEVAL__RERANKER__ENABLED", "FALSE")
    assert load_settings().retrieval.reranker.enabled is False


def test_high_top_k_succeeds_when_reranker_is_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RAG_RETRIEVAL__TOP_K", "30")
    settings = load_settings()
    assert settings.retrieval.top_k == 30
    assert settings.retrieval.reranker.enabled is False


def test_dense_mode_with_reranker_enabled_names_both_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RAG_RETRIEVAL__MODE", "dense")
    monkeypatch.setenv("RAG_RETRIEVAL__RERANKER__ENABLED", "true")
    message = rejection()
    assert "retrieval.mode (RAG_RETRIEVAL__MODE in the environment)" in message
    assert (
        "retrieval.reranker.enabled (RAG_RETRIEVAL__RERANKER__ENABLED in the environment)"
        in message
    )


def test_reranker_candidates_cross_field_rules_when_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RAG_RETRIEVAL__RERANKER__ENABLED", "true")
    monkeypatch.setenv("RAG_RETRIEVAL__TOP_K", "16")
    message = rejection()
    assert "retrieval.reranker.candidates (configs/settings.yaml)" in message
    assert "retrieval.top_k (RAG_RETRIEVAL__TOP_K in the environment)" in message

    monkeypatch.setenv("RAG_RETRIEVAL__TOP_K", "5")
    monkeypatch.setenv("RAG_RETRIEVAL__RERANKER__CANDIDATES", "25")
    message = rejection()
    assert (
        "retrieval.reranker.candidates (RAG_RETRIEVAL__RERANKER__CANDIDATES in the environment)"
        in message
    )
    assert "retrieval.prefetch_limit (configs/settings.yaml)" in message


@pytest.mark.parametrize(
    ("var", "value", "key"),
    [
        ("RAG_GENERATION__PROMPT_VERSION", "v99", "generation.prompt_version"),
        ("RAG_BUDGET__WARN_THRESHOLD_RATIO", "0.0", "budget.warn_threshold_ratio"),
        ("RAG_BUDGET__WARN_THRESHOLD_RATIO", "1.01", "budget.warn_threshold_ratio"),
        ("RAG_BUDGET__WARN_THRESHOLD_RATIO", "nan", "budget.warn_threshold_ratio"),
        ("RAG_RESILIENCE__RETRY__MAX_ATTEMPTS", "0", "resilience.retry.max_attempts"),
        ("RAG_RESILIENCE__RETRY__MAX_ATTEMPTS", "11", "resilience.retry.max_attempts"),
        ("RAG_RESILIENCE__RETRY__BASE_DELAY_SECONDS", "0", "resilience.retry.base_delay_seconds"),
        ("RAG_RESILIENCE__RETRY__MAX_DELAY_SECONDS", "inf", "resilience.retry.max_delay_seconds"),
        ("RAG_RESILIENCE__RETRY__JITTER_RATIO", "1.5", "resilience.retry.jitter_ratio"),
        (
            "RAG_RESILIENCE__CIRCUIT_BREAKER__FAILURE_THRESHOLD",
            "0",
            "resilience.circuit_breaker.failure_threshold",
        ),
        (
            "RAG_RESILIENCE__CIRCUIT_BREAKER__RECOVERY_TIMEOUT_SECONDS",
            "-1",
            "resilience.circuit_breaker.recovery_timeout_seconds",
        ),
        (
            "RAG_RESILIENCE__CIRCUIT_BREAKER__HALF_OPEN_MAX_CALLS",
            "0",
            "resilience.circuit_breaker.half_open_max_calls",
        ),
        ("RAG_RESILIENCE__CACHE__ENABLED", "1", "resilience.cache.enabled"),
        ("RAG_RESILIENCE__CACHE__ENABLED", "yes", "resilience.cache.enabled"),
        ("RAG_RESILIENCE__CACHE__PATH", "   ", "resilience.cache.path"),
        ("RAG_RESILIENCE__CACHE__TTL_SECONDS", "0", "resilience.cache.ttl_seconds"),
        ("RAG_RESILIENCE__CACHE__MAX_ENTRIES", "0", "resilience.cache.max_entries"),
        ("RAG_SECURITY__MAX_QUERY_CHARS", "0", "security.max_query_chars"),
        ("RAG_SECURITY__RATE_LIMIT__ENABLED", "0", "security.rate_limit.enabled"),
        ("RAG_SECURITY__RATE_LIMIT__MAX_REQUESTS", "0", "security.rate_limit.max_requests"),
        ("RAG_SECURITY__RATE_LIMIT__WINDOW_SECONDS", "0", "security.rate_limit.window_seconds"),
    ],
)
def test_phase5_invalid_env_values_rejected_without_leaking(
    monkeypatch: pytest.MonkeyPatch, var: str, value: str, key: str
) -> None:
    monkeypatch.setenv(var, value)
    message = rejection()
    assert f"{key} ({var} in the environment)" in message


def test_phase5_boolean_rejected_for_floats_and_ints_in_yaml(workdir: Path) -> None:
    for old, new, key in (
        ("warn_threshold_ratio: 0.80", "warn_threshold_ratio: true", "budget.warn_threshold_ratio"),
        ("max_attempts: 3", "max_attempts: true", "resilience.retry.max_attempts"),
        (
            "base_delay_seconds: 0.5",
            "base_delay_seconds: true",
            "resilience.retry.base_delay_seconds",
        ),
        ("jitter_ratio: 0.25", "jitter_ratio: false", "resilience.retry.jitter_ratio"),
        ("ttl_seconds: 86400", "ttl_seconds: true", "resilience.cache.ttl_seconds"),
        ("max_query_chars: 2000", "max_query_chars: true", "security.max_query_chars"),
    ):
        write_yaml(workdir, YAML.replace(old, new))
        assert f"{key} (configs/settings.yaml)" in rejection()


def test_phase5_retry_delay_cross_field_names_both_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RAG_RESILIENCE__RETRY__BASE_DELAY_SECONDS", "10.0")
    message = rejection()
    assert "resilience.retry.max_delay_seconds (configs/settings.yaml)" in message
    assert (
        "resilience.retry.base_delay_seconds "
        "(RAG_RESILIENCE__RETRY__BASE_DELAY_SECONDS in the environment)" in message
    )


def test_phase5_strict_bool_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RAG_RESILIENCE__CACHE__ENABLED", "FALSE")
    monkeypatch.setenv("RAG_SECURITY__RATE_LIMIT__ENABLED", "false")
    settings = load_settings()
    assert settings.resilience.cache.enabled is False
    assert settings.security.rate_limit.enabled is False


EVALUATION_LINES = [line for line in YAML.split("evaluation:\n")[1].splitlines() if line]


@pytest.mark.parametrize("line", EVALUATION_LINES)
def test_missing_evaluation_setting_is_named(workdir: Path, line: str) -> None:
    head, tail = YAML.split("evaluation:\n")
    write_yaml(workdir, f"{head}evaluation:\n{tail.replace(line, '', 1)}")

    key = line.split(":")[0].strip()
    assert f"evaluation.{key} (configs/settings.yaml): Field required" in rejection()


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("store_path", "  "),
        ("trace_enabled", "1"),
        ("reports_dir", ""),
        ("final_subset", " "),
        ("routine_judge_model", " "),
        ("final_judge_model", ""),
        ("judge_effort", SENTINEL),
        ("judge_effort", "max"),
        ("judge_max_output_tokens", "255"),
        ("judge_max_output_tokens", "16001"),
        ("judge_max_output_tokens", SENTINEL),
        ("timeout_seconds", "0"),
        ("timeout_seconds", "600.1"),
        ("timeout_seconds", "nan"),
        ("max_cost_per_call_usd", "0"),
        ("max_cost_per_call_usd", "inf"),
        ("max_run_cost_usd", "-1"),
        ("max_run_cost_usd", "nan"),
    ],
)
def test_invalid_evaluation_setting_names_its_variable(
    monkeypatch: pytest.MonkeyPatch, key: str, value: str
) -> None:
    variable = f"RAG_EVALUATION__{key.upper()}"
    monkeypatch.setenv(variable, value)

    assert f"evaluation.{key} ({variable} in the environment)" in rejection()


@pytest.mark.parametrize(
    "key",
    ["judge_max_output_tokens", "timeout_seconds", "max_cost_per_call_usd", "max_run_cost_usd"],
)
def test_boolean_is_not_a_number_in_evaluation_settings(workdir: Path, key: str) -> None:
    head, tail = YAML.split("evaluation:\n")
    changed = re.sub(rf"(?m)^  {key}: .*$", f"  {key}: true", tail)
    write_yaml(workdir, f"{head}evaluation:\n{changed}")

    assert f"evaluation.{key} (configs/settings.yaml)" in rejection()


@pytest.mark.parametrize("key", ["max_cost_per_call_usd", "max_run_cost_usd"])
def test_evaluation_cap_above_total_budget_names_both_keys(
    monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    variable = f"RAG_EVALUATION__{key.upper()}"
    monkeypatch.setenv(variable, "5.0")
    assert getattr(load_settings().evaluation, key) == 5.0

    monkeypatch.setenv(variable, "5.01")
    assert (
        f"evaluation.{key} ({variable} in the environment): "
        "Input should be at most budget.max_budget_usd (configs/settings.yaml)" in rejection()
    )


API_LINES = YAML.split("api:\n")[1].split("evaluation:\n")[0].splitlines()


def write_api_line(workdir: Path, line: str, replacement: str) -> None:
    assert YAML.count(f"{line}\n") == 1
    write_yaml(workdir, YAML.replace(f"{line}\n", replacement))


@pytest.mark.parametrize("line", API_LINES)
def test_missing_api_setting_is_named(workdir: Path, line: str) -> None:
    write_api_line(workdir, line, "")

    key = line.split(":")[0].strip()
    assert f"api.{key} (configs/settings.yaml): Field required" in rejection()


def test_missing_api_section_is_named(workdir: Path) -> None:
    write_yaml(workdir, YAML.replace("api:\n" + "\n".join(API_LINES) + "\n", ""))

    assert "api (configs/settings.yaml): Field required" in rejection()


@pytest.mark.parametrize(
    ("key", "value", "expected"),
    [
        ("host", "127.0.0.1", "127.0.0.1"),
        ("host", "::1", "::1"),
        ("host", "localhost", "localhost"),
        ("port", "1", 1),
        ("port", "65535", 65535),
        ("keys_path", "other/keys.json", Path("other/keys.json")),
        ("web_dir", "other/dist", Path("other/dist")),
        ("max_concurrent_queries", "1", 1),
        ("max_concurrent_queries", "32", 32),
        ("max_body_bytes", "1024", 1024),
        ("max_body_bytes", "1048576", 1048576),
    ],
)
def test_api_setting_is_overridden_up_to_its_limits(
    monkeypatch: pytest.MonkeyPatch, key: str, value: str, expected: object
) -> None:
    monkeypatch.setenv(f"RAG_API__{key.upper()}", value)

    assert load_settings().api.model_dump()[key] == expected


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("host", "0.0.0.0"),  # noqa: S104
        ("host", "::"),
        ("host", "127.0.0.2"),
        ("host", "192.168.1.10"),
        ("host", f"{SENTINEL}.example.com"),
        ("host", ""),
        ("port", "0"),
        ("port", "65536"),
        ("port", "80.5"),
        ("port", SENTINEL),
        ("keys_path", ""),
        ("keys_path", "  "),
        ("web_dir", ""),
        ("web_dir", "  "),
        ("max_concurrent_queries", "0"),
        ("max_concurrent_queries", "33"),
        ("max_concurrent_queries", SENTINEL),
        ("max_body_bytes", "1023"),
        ("max_body_bytes", "1048577"),
        ("max_body_bytes", SENTINEL),
    ],
)
def test_invalid_api_setting_names_its_variable_without_the_value(
    monkeypatch: pytest.MonkeyPatch, key: str, value: str
) -> None:
    variable = f"RAG_API__{key.upper()}"
    monkeypatch.setenv(variable, value)

    message = rejection()

    assert f"api.{key} ({variable} in the environment)" in message
    assert "unknown variable" not in message
    if key == "host" and value.strip(":"):
        assert value not in message


@pytest.mark.parametrize("line", API_LINES)
@pytest.mark.parametrize("value", ["true", "false", f"[{SENTINEL}]"])
def test_wrong_type_of_an_api_setting_in_yaml_is_named(
    workdir: Path, line: str, value: str
) -> None:
    key = line.split(":")[0].strip()
    write_api_line(workdir, line, f"  {key}: {value}\n")

    assert f"api.{key} (configs/settings.yaml)" in rejection()
