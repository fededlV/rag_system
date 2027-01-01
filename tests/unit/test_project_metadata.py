"""The project metadata declares and locks the dependencies."""

import re
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest

import rag_system

ROOT = Path(__file__).resolve().parents[2]

RUNTIME = {
    "pydantic",
    "pydantic-settings",
    "pyyaml",
    "typer",
    "httpx",
    "qdrant-client",
    "onnxruntime",
    "tokenizers",
    "numpy",
}
DEVELOPMENT = {
    "pytest",
    "pytest-cov",
    "diff-cover",
    "ruff",
    "mypy",
    "types-pyyaml",
    "pip-audit",
}
EVALUATION = {"deepeval"}


def load(name: str) -> dict[str, Any]:
    return tomllib.loads((ROOT / name).read_text(encoding="utf-8"))


def names(requirements: list[str]) -> set[str]:
    return {re.split(r"[^A-Za-z0-9_.-]", item, maxsplit=1)[0].lower() for item in requirements}


def test_dependencies_are_declared_and_locked() -> None:
    project = load("pyproject.toml")
    locked = {package["name"] for package in load("uv.lock")["package"]}

    assert names(project["project"]["dependencies"]) == RUNTIME
    assert names(project["dependency-groups"]["dev"]) == DEVELOPMENT
    assert names(project["dependency-groups"]["eval"]) == EVALUATION
    assert locked >= RUNTIME | DEVELOPMENT | EVALUATION


def test_deepeval_is_pinned_and_installed_only_as_a_group() -> None:
    project = load("pyproject.toml")

    assert project["dependency-groups"]["eval"] == ["deepeval>=4.3.7,<4.4"]
    assert project["tool"]["uv"]["default-groups"] == ["dev", "eval"]
    assert not project["project"].get("optional-dependencies")


def test_deepeval_pytest_plugin_is_disabled(pytestconfig: pytest.Config) -> None:
    options = load("pyproject.toml")["tool"]["pytest"]["ini_options"]["addopts"]

    assert "-p" in options
    assert options[options.index("-p") + 1] == "no:deepeval"
    assert not pytestconfig.pluginmanager.hasplugin("deepeval")


def test_interpreter_is_the_pinned_python() -> None:
    pinned = (ROOT / ".python-version").read_text(encoding="utf-8").strip()

    assert pinned == "3.12"
    assert load("pyproject.toml")["project"]["requires-python"] == f"=={pinned}.*"
    assert sys.version_info[:2] == (3, 12)


def test_markers_are_registered(pytestconfig: pytest.Config) -> None:
    markers = [line.split(":", maxsplit=1)[0] for line in pytestconfig.getini("markers")]

    assert {"e2e", "model"} <= set(markers)


def test_tests_import_the_package_from_this_checkout() -> None:
    assert rag_system.__file__ is not None
    assert Path(rag_system.__file__).is_relative_to(ROOT / "src")
