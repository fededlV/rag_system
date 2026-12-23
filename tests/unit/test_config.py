"""Settings precedence, validation, and secret masking (S2.1, S2.3, S2.4)."""

import os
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
    write_yaml(workdir, "log_level: INFO\nqdrant:\n")
    monkeypatch.setenv("RAG_QDRANT__URL", "http://environment.test")
    monkeypatch.setenv("RAG_QDRANT__TIMEOUT_SECONDS", "2")

    assert load_settings().qdrant.timeout_seconds == 2


def test_config_file_variable_is_unknown_in_dotenv(workdir: Path) -> None:
    write_dotenv(workdir, "RAG_CONFIG_FILE=other.yaml\n")

    assert "RAG_CONFIG_FILE in .env" in rejection()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (YAML + f"unknown: {SENTINEL}\n", "unknown"),
        (YAML + f"  unknown: {SENTINEL}\n", "qdrant.unknown"),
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


@pytest.mark.parametrize(("name", "code"), [(".env", 0), (".env.example", 1)])
def test_only_the_example_can_be_committed(workdir: Path, name: str, code: int) -> None:
    git = shutil.which("git")
    assert git is not None, "git is required"
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env |= {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
    shutil.copy(ROOT / ".gitignore", workdir / ".gitignore")
    subprocess.run([git, "init", "-q"], cwd=workdir, env=env, check=True)  # noqa: S603

    result = subprocess.run([git, "check-ignore", "-q", name], cwd=workdir, env=env, check=False)  # noqa: S603

    assert result.returncode == code
