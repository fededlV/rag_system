"""Validated settings from YAML, `.env`, and the process environment.

Errors name the offending key and where it was set, and never the rejected value.
"""

import os
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Annotated, Any, Literal, Self

import yaml
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    HttpUrl,
    SecretStr,
    ValidationError,
    model_validator,
)
from pydantic_core import PydanticCustomError
from pydantic_settings import BaseSettings, DotEnvSettingsSource

DEFAULT_CONFIG_FILE = "configs/settings.yaml"
CONFIG_FILE_VARIABLE = "RAG_CONFIG_FILE"
API_KEY_VARIABLE = "ANTHROPIC_API_KEY"
API_KEY_FIELD = "anthropic_api_key"
PREFIX = "RAG_"
DELIMITER = "__"
DOTENV_FILE = ".env"

_OVERLAP_ERROR = "overlap_not_lower"
_QUERY_CAP_ERROR = "query_cap_exceeds_budget"
_DENSE_RERANKER_ERROR = "dense_mode_with_reranker"
_CANDIDATES_BELOW_TOP_K_ERROR = "reranker_candidates_below_top_k"
_CANDIDATES_ABOVE_PREFETCH_ERROR = "reranker_candidates_above_prefetch"
_RETRY_DELAY_ORDER_ERROR = "retry_max_delay_below_base"
_CALL_CAP_ERROR = "evaluation_call_cap_exceeds_budget"
_RUN_CAP_ERROR = "evaluation_run_cap_exceeds_budget"
_EVALUATION_CAPS = {
    _CALL_CAP_ERROR: "max_cost_per_call_usd",
    _RUN_CAP_ERROR: "max_run_cost_usd",
}
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

type Variables = Mapping[str, str | None]
type EmbedderModelKey = Literal["e5-small", "bge-m3"]
type RerankerModelKey = Literal["mmarco-minilm"]
type RetrievalModeSetting = Literal["dense", "hybrid"]
type PromptVersionKey = Literal["v1"]
type JudgeEffortSetting = Literal["low", "medium", "high"]
type LoopbackHost = Literal["127.0.0.1", "::1", "localhost"]


class SettingsError(Exception):
    """The configuration is invalid. The message is safe to print."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


def _reject_blank(value: object) -> object:
    # `Path("")` is the current directory, so an empty variable would silently select it.
    if isinstance(value, str) and not value.strip():
        raise PydanticCustomError("blank_path", "Input should not be blank")
    return value


def _reject_blank_str(value: object) -> object:
    if isinstance(value, str) and not value.strip():
        raise PydanticCustomError("blank_string", "Input should not be blank")
    return value


def _reject_boolean(value: object) -> object:
    # Pydantic would read the YAML value `true` as 1.
    if isinstance(value, bool):
        raise PydanticCustomError("boolean", "Input should be a valid integer")
    return value


def _parse_strict_bool(value: object) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered == "true":
            return True
        if lowered == "false":
            return False
    raise PydanticCustomError("strict_bool", "Input should be true or false")


def _reject_boolean_float(value: object) -> object:
    if isinstance(value, bool):
        raise PydanticCustomError("boolean", "Input should be a valid number")
    return value


type _FilledPath = Annotated[Path, BeforeValidator(_reject_blank)]
type _FilledStr = Annotated[str, BeforeValidator(_reject_blank_str)]
type _Integer = Annotated[int, BeforeValidator(_reject_boolean)]
type _Float = Annotated[float, BeforeValidator(_reject_boolean_float)]
type _StrictBool = Annotated[bool, BeforeValidator(_parse_strict_bool)]


class ChunkingSettings(_Model):
    max_tokens: _Integer = Field(ge=1, le=512)
    overlap_tokens: _Integer = Field(ge=0)

    @model_validator(mode="after")
    def _check_overlap(self) -> Self:
        if self.overlap_tokens >= self.max_tokens:
            raise PydanticCustomError(_OVERLAP_ERROR, "The overlap should be lower than the size")
        return self


class EmbeddingSettings(_Model):
    model: EmbedderModelKey
    cache_dir: _FilledPath


class QdrantSettings(_Model):
    url: HttpUrl
    timeout_seconds: float = Field(gt=0, allow_inf_nan=False)
    collection_prefix: str = Field(pattern=r"^[a-z][a-z0-9_]*$")


class RerankerSettings(_Model):
    enabled: _StrictBool
    model: RerankerModelKey
    candidates: _Integer = Field(ge=1, le=100)
    timeout_seconds: float = Field(gt=0, allow_inf_nan=False)
    min_score: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)


class RetrievalSettings(_Model):
    mode: RetrievalModeSetting
    top_k: _Integer = Field(ge=1, le=50)
    min_score: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)
    bge_m3_min_score: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)
    rrf_k: _Integer = Field(ge=1, le=1000)
    prefetch_limit: _Integer = Field(ge=1, le=200)
    reranker: RerankerSettings

    def dense_min_score(self, model_key: str) -> float:
        """Return the configured dense cosine evidence threshold for `model_key`."""
        if model_key == "e5-small":
            return self.min_score
        if model_key == "bge-m3":
            return self.bge_m3_min_score
        raise ValueError(f"unknown embedding model: {model_key}")

    @model_validator(mode="after")
    def _check_reranker(self) -> Self:
        if self.reranker.enabled:
            if self.mode == "dense":
                raise PydanticCustomError(
                    _DENSE_RERANKER_ERROR, "Reranker cannot be enabled when mode is dense"
                )
            if self.reranker.candidates < self.top_k:
                raise PydanticCustomError(
                    _CANDIDATES_BELOW_TOP_K_ERROR,
                    "Reranker candidates should be at least top_k",
                )
            if self.reranker.candidates > self.prefetch_limit:
                raise PydanticCustomError(
                    _CANDIDATES_ABOVE_PREFETCH_ERROR,
                    "Reranker candidates should not exceed prefetch_limit",
                )
        return self


class GenerationSettings(_Model):
    model: _FilledStr
    prompt_version: PromptVersionKey
    api_base_url: HttpUrl
    api_version: _FilledStr
    timeout_seconds: float = Field(gt=0, allow_inf_nan=False)
    max_output_tokens: _Integer = Field(ge=1, le=8192)

    @model_validator(mode="after")
    def _check_api_base_url(self) -> Self:
        url = self.api_base_url
        if url.username is not None or url.password is not None:
            raise PydanticCustomError("url_userinfo", "URL must not contain userinfo")
        if url.query is not None or url.fragment is not None:
            raise PydanticCustomError("url_extra", "URL must not contain a query or fragment")
        host = (url.host or "").strip("[]").lower()
        if url.scheme != "https" and host not in _LOOPBACK_HOSTS:
            raise PydanticCustomError("url_https", "URL must use https unless host is loopback")
        return self


class BudgetSettings(_Model):
    pricing_file: _FilledPath
    ledger_path: _FilledPath
    max_budget_usd: float = Field(gt=0, allow_inf_nan=False)
    max_cost_per_query_usd: float = Field(gt=0, allow_inf_nan=False)
    warn_threshold_ratio: _Float = Field(gt=0.0, le=1.0, allow_inf_nan=False)

    @model_validator(mode="after")
    def _check_query_cap(self) -> Self:
        if self.max_cost_per_query_usd > self.max_budget_usd:
            raise PydanticCustomError(
                _QUERY_CAP_ERROR, "Per-query cap should not exceed total budget"
            )
        return self


class RetrySettings(_Model):
    max_attempts: _Integer = Field(ge=1, le=10)
    base_delay_seconds: _Float = Field(gt=0.0, le=30.0, allow_inf_nan=False)
    max_delay_seconds: _Float = Field(gt=0.0, le=120.0, allow_inf_nan=False)
    jitter_ratio: _Float = Field(ge=0.0, le=1.0, allow_inf_nan=False)

    @model_validator(mode="after")
    def _check_delay_order(self) -> Self:
        if self.max_delay_seconds < self.base_delay_seconds:
            raise PydanticCustomError(
                _RETRY_DELAY_ORDER_ERROR,
                "max_delay_seconds should be at least base_delay_seconds",
            )
        return self


class CircuitBreakerSettings(_Model):
    failure_threshold: _Integer = Field(ge=1, le=100)
    recovery_timeout_seconds: _Float = Field(gt=0.0, le=3600.0, allow_inf_nan=False)
    half_open_max_calls: _Integer = Field(ge=1, le=10)


class CacheSettings(_Model):
    enabled: _StrictBool
    path: _FilledPath
    ttl_seconds: _Integer = Field(ge=1, le=31536000)
    max_entries: _Integer = Field(ge=1, le=100000)


class ResilienceSettings(_Model):
    retry: RetrySettings
    circuit_breaker: CircuitBreakerSettings
    cache: CacheSettings


class RateLimitSettings(_Model):
    enabled: _StrictBool
    max_requests: _Integer = Field(ge=1, le=10000)
    window_seconds: _Float = Field(gt=0.0, le=3600.0, allow_inf_nan=False)


class SecuritySettings(_Model):
    max_query_chars: _Integer = Field(ge=1, le=20000)
    rate_limit: RateLimitSettings


class ApiSettings(_Model):
    # Loopback only, because the API keys would travel without TLS.
    host: LoopbackHost
    port: _Integer = Field(ge=1, le=65535)
    keys_path: _FilledPath
    max_concurrent_queries: _Integer = Field(ge=1, le=32)
    max_body_bytes: _Integer = Field(ge=1024, le=1048576)
    web_dir: _FilledPath


class EvaluationSettings(_Model):
    store_path: _FilledPath
    trace_enabled: _StrictBool
    reports_dir: _FilledPath
    final_subset: _FilledPath
    routine_judge_model: _FilledStr
    final_judge_model: _FilledStr
    judge_effort: JudgeEffortSetting
    judge_max_output_tokens: _Integer = Field(ge=256, le=16000)
    timeout_seconds: _Float = Field(gt=0.0, le=600.0, allow_inf_nan=False)
    max_cost_per_call_usd: _Float = Field(gt=0.0, allow_inf_nan=False)
    max_run_cost_usd: _Float = Field(gt=0.0, allow_inf_nan=False)


class Settings(_Model):
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
    corpus_dir: _FilledPath
    chunking: ChunkingSettings
    embedding: EmbeddingSettings
    qdrant: QdrantSettings
    retrieval: RetrievalSettings
    generation: GenerationSettings
    budget: BudgetSettings
    resilience: ResilienceSettings
    security: SecuritySettings
    api: ApiSettings
    evaluation: EvaluationSettings
    anthropic_api_key: SecretStr | None = None

    @model_validator(mode="after")
    def _check_evaluation_caps(self) -> Self:
        for error_type, key in _EVALUATION_CAPS.items():
            if getattr(self.evaluation, key) > self.budget.max_budget_usd:
                raise PydanticCustomError(
                    error_type, "Evaluation cap should not exceed total budget"
                )
        return self


def load_settings() -> Settings:
    """Load settings: the process environment wins over `.env`, and `.env` over YAML."""
    config_file = os.environ.get(CONFIG_FILE_VARIABLE, DEFAULT_CONFIG_FILE)
    environment = {key: value for key, value in os.environ.items() if key != CONFIG_FILE_VARIABLE}
    dotenv = _read_dotenv()

    values = _read_yaml(config_file)
    problems = []
    if API_KEY_FIELD in values:
        problems.append(f"{API_KEY_FIELD} ({config_file}): set {API_KEY_VARIABLE} instead")

    # Every name is checked before the merge, so that no unknown variable can be hidden by a
    # known one.
    paths = {PREFIX + DELIMITER.join(path).upper(): path for path in _setting_paths(Settings)}
    origins: dict[tuple[int | str, ...], str] = {}
    for source, variables in ((DOTENV_FILE, dotenv), ("the environment", environment)):
        for name, value in variables.items():
            if not name.startswith(PREFIX):
                continue
            path = paths.get(name)
            if path is None:
                key = name.removeprefix(PREFIX).lower().replace(DELIMITER, ".")
                problems.append(f"{key} ({name} in {source}): unknown variable")
            elif _override(values, path, value):
                origins[path] = f"{name} in {source}"
    values[API_KEY_FIELD] = environment.get(API_KEY_VARIABLE, dotenv.get(API_KEY_VARIABLE)) or None

    try:
        settings = Settings.model_validate(values)
    except ValidationError as error:
        for item in error.errors(include_url=False, include_context=False, include_input=False):
            location = item["loc"]
            if item["type"] == _OVERLAP_ERROR:
                overlap = _describe((*location, "overlap_tokens"), origins, config_file)
                maximum = _describe((*location, "max_tokens"), origins, config_file)
                problems.append(f"{overlap}: Input should be lower than {maximum}")
            elif item["type"] == _QUERY_CAP_ERROR:
                per_query = _describe((*location, "max_cost_per_query_usd"), origins, config_file)
                total = _describe((*location, "max_budget_usd"), origins, config_file)
                problems.append(f"{per_query}: Input should be at most {total}")
            elif item["type"] in _EVALUATION_CAPS:
                cap = _describe(
                    ("evaluation", _EVALUATION_CAPS[item["type"]]), origins, config_file
                )
                total = _describe(("budget", "max_budget_usd"), origins, config_file)
                problems.append(f"{cap}: Input should be at most {total}")
            elif item["type"] == _DENSE_RERANKER_ERROR:
                mode_desc = _describe((*location, "mode"), origins, config_file)
                enabled_desc = _describe((*location, "reranker", "enabled"), origins, config_file)
                problems.append(f"{enabled_desc}: Cannot be enabled when {mode_desc} is dense")
            elif item["type"] == _CANDIDATES_BELOW_TOP_K_ERROR:
                cand_desc = _describe((*location, "reranker", "candidates"), origins, config_file)
                top_k_desc = _describe((*location, "top_k"), origins, config_file)
                problems.append(f"{cand_desc}: Input should be at least {top_k_desc}")
            elif item["type"] == _CANDIDATES_ABOVE_PREFETCH_ERROR:
                cand_desc = _describe((*location, "reranker", "candidates"), origins, config_file)
                prefetch_desc = _describe((*location, "prefetch_limit"), origins, config_file)
                problems.append(f"{cand_desc}: Input should be at most {prefetch_desc}")
            elif item["type"] == _RETRY_DELAY_ORDER_ERROR:
                max_desc = _describe((*location, "max_delay_seconds"), origins, config_file)
                base_desc = _describe((*location, "base_delay_seconds"), origins, config_file)
                problems.append(f"{max_desc}: Input should be at least {base_desc}")
            elif item["type"] in {"url_userinfo", "url_extra", "url_https"}:
                url_loc = (*location, "api_base_url")
                problems.append(f"{_describe(url_loc, origins, config_file)}: {item['msg']}")
            else:
                problems.append(f"{_describe(location, origins, config_file)}: {item['msg']}")
    # Raised outside the handler, so the error carries no reference to the rejected values.
    if problems:
        raise SettingsError("\n".join(problems))
    return settings


def _describe(
    location: tuple[int | str, ...], origins: Mapping[tuple[int | str, ...], str], default: str
) -> str:
    return f"{'.'.join(map(str, location))} ({origins.get(location, default)})"


class _DotEnv(BaseSettings):
    """Gives access to the `.env` parser of pydantic-settings; it declares no field."""


def _read_dotenv() -> Variables:
    try:
        source = DotEnvSettingsSource(_DotEnv, env_file=DOTENV_FILE, case_sensitive=True)
        return source.env_vars
    except (OSError, ValueError):
        problem = f"{DOTENV_FILE}: the file cannot be read as UTF-8 text"
    raise SettingsError(problem)


def _read_yaml(config_file: str) -> dict[Any, Any]:
    try:
        content = yaml.safe_load(Path(config_file).read_text(encoding="utf-8"))
    except OSError as error:
        problem = f"the file cannot be read ({type(error).__name__})"
    except yaml.MarkedYAMLError as error:
        # The text of the error quotes the file, so only the position is reported.
        mark = error.problem_mark
        problem = "malformed YAML" + (f" at line {mark.line + 1}" if mark else "")
    except (yaml.YAMLError, ValueError):
        problem = "malformed YAML"
    else:
        if content is None:
            return {}
        if isinstance(content, dict):
            return content
        problem = "the top level must be a mapping"
    raise SettingsError(f"{config_file}: {problem}")


def _setting_paths(model: type[BaseModel]) -> Iterator[tuple[str, ...]]:
    """List the settings that a variable can set, such as `("qdrant", "url")`."""
    for name, field in model.model_fields.items():
        if isinstance(field.annotation, type) and issubclass(field.annotation, BaseModel):
            yield from ((name, *path) for path in _setting_paths(field.annotation))
        elif name != API_KEY_FIELD:
            yield (name,)


def _override(values: dict[Any, Any], path: tuple[str, ...], value: str | None) -> bool:
    """Set the value, unless the YAML has a different structure there.

    In that case the YAML content stays, so that the validation reports it.
    """
    *parents, last = path
    section = values
    for parent in parents:
        if section.get(parent) is None:
            section[parent] = {}
        section = section[parent]
        if not isinstance(section, dict):
            return False
    if isinstance(section.get(last), dict | list):
        return False
    section[last] = value
    return True
