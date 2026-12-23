"""Shared fixtures for tests that load settings."""

import os
from pathlib import Path

import pytest

YAML = """\
log_level: INFO
qdrant:
  url: http://yaml.test:6333
  timeout_seconds: 5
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
