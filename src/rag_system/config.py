"""Validated settings from YAML, `.env`, and the process environment.

Errors name the offending key and where it was set, and never the rejected value.
"""

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, SecretStr, ValidationError
from pydantic_settings import BaseSettings, DotEnvSettingsSource

DEFAULT_CONFIG_FILE = "configs/settings.yaml"
CONFIG_FILE_VARIABLE = "RAG_CONFIG_FILE"
API_KEY_VARIABLE = "ANTHROPIC_API_KEY"
API_KEY_FIELD = "anthropic_api_key"
PREFIX = "RAG_"
DELIMITER = "__"
DOTENV_FILE = ".env"

type Variables = Mapping[str, str | None]


class SettingsError(Exception):
    """The configuration is invalid. The message is safe to print."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class QdrantSettings(_Model):
    url: HttpUrl
    timeout_seconds: float = Field(gt=0, allow_inf_nan=False)


class Settings(_Model):
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
    qdrant: QdrantSettings
    anthropic_api_key: SecretStr | None = None


def load_settings() -> Settings:
    """Load settings: the process environment wins over `.env`, and `.env` over YAML."""
    config_file = os.environ.get(CONFIG_FILE_VARIABLE, DEFAULT_CONFIG_FILE)
    environment = {key: value for key, value in os.environ.items() if key != CONFIG_FILE_VARIABLE}
    dotenv = _read_dotenv()

    layers = [_read_yaml(config_file), _nest(dotenv), _nest(environment)]
    origins = [("the environment", environment), (DOTENV_FILE, dotenv)]
    problems = [
        f"{_describe((API_KEY_FIELD,), origins, config_file)}: set {API_KEY_VARIABLE} instead"
        for layer in layers
        if API_KEY_FIELD in layer
    ]

    values: dict[str, Any] = {}
    for layer in layers:
        values = _merge(values, layer)
    values[API_KEY_FIELD] = environment.get(API_KEY_VARIABLE, dotenv.get(API_KEY_VARIABLE)) or None

    try:
        settings = Settings.model_validate(values)
    except ValidationError as error:
        problems += [
            f"{_describe(item['loc'], origins, config_file)}: {item['msg']}"
            for item in error.errors(include_url=False, include_context=False, include_input=False)
        ]
    # Raised outside the handler, so the error carries no reference to the rejected values.
    if problems:
        raise SettingsError("\n".join(problems))
    return settings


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


def _nest(variables: Variables) -> dict[Any, Any]:
    """Turn `RAG_QDRANT__URL=x` into `{"qdrant": {"url": x}}`."""
    nested: dict[Any, Any] = {}
    # Sorted, so `RAG_QDRANT` comes before `RAG_QDRANT__URL` and is reported as invalid.
    for name in sorted(variables):
        if not name.startswith(PREFIX):
            continue
        key = name.removeprefix(PREFIX)
        # Only upper-case names are settings; any other spelling stays an unknown key.
        *parents, last = key.lower().split(DELIMITER) if key == key.upper() else [key]
        section = nested
        for parent in parents:
            section = section.setdefault(parent, {})
            if not isinstance(section, dict):
                break
        else:
            section[last] = variables[name]
    return nested


def _merge(base: dict[Any, Any], override: dict[Any, Any]) -> dict[Any, Any]:
    merged = dict(base)
    for key, value in override.items():
        current = merged.get(key)
        if isinstance(current, dict) and isinstance(value, dict):
            merged[key] = _merge(current, value)
        else:
            merged[key] = value
    return merged


def _describe(
    location: tuple[int | str, ...], origins: list[tuple[str, Variables]], config_file: str
) -> str:
    key = ".".join(str(part) for part in location)
    path = DELIMITER.join(str(part) for part in location)
    for origin, variables in origins:
        for name in (PREFIX + path.upper(), PREFIX + path):
            if name in variables:
                return f"{key} ({name} in {origin})"
    return f"{key} ({config_file})"
