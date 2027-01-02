"""Run the real Makefile against a disposable copy of the project."""

import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

# The copy has one small test module. With the contract tests, its `make test` would never
# end, and with every unit test, the time of this suite would grow several times faster.
COPIED = (
    ".gitignore",
    ".python-version",
    "LICENSE",
    "Makefile",
    "README.md",
    "THIRD_PARTY_NOTICES.md",
    "pyproject.toml",
    "ruff.toml",
    "scripts",
    "uv.lock",
    "evals",
    "knowledge-base",
    "src",
    "tests/__init__.py",
    "tests/unit/__init__.py",
    "tests/unit/test_project_metadata.py",
)

# A parent `make` exports these, and they would change how the nested one behaves.
MAKE_VARIABLES = ("MAKEFLAGS", "MFLAGS", "MAKELEVEL", "MAKEOVERRIDES")

# Replaces npm, so that no target needs the packages of `web/` or the network.
NPM = """\
#!/bin/sh
echo "$*" >> "$NPM_CALLS"
case "$*" in
  *"$NPM_FAILS") exit 1 ;;
esac
"""

RunGit = Callable[..., str]
RunMake = Callable[..., subprocess.CompletedProcess[str]]


@pytest.fixture
def project(tmp_path: Path) -> Path:
    copy = tmp_path / "project"
    for name in COPIED:
        source, target = ROOT / name, copy / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(source, target, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            shutil.copy2(source, target)
    return copy


@pytest.fixture(scope="session")
def mypy_cache(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Shared by the copies: without it, each `make lint` analyzes every dependency again."""
    return tmp_path_factory.mktemp("mypy-cache")


@pytest.fixture
def npm_calls(tmp_path: Path) -> Path:
    """The file with the arguments of each call to npm."""
    path = tmp_path / "npm-calls"
    path.touch()
    return path


@pytest.fixture
def run_make(project: Path, mypy_cache: Path, npm_calls: Path, tmp_path: Path) -> RunMake:
    """Return a runner that reuses the current virtual environment, so it needs no network."""
    make = shutil.which("make")
    assert make is not None, "make is required"

    stub = tmp_path / "npm-stub/npm"
    stub.parent.mkdir()
    stub.write_text(NPM, encoding="utf-8")
    stub.chmod(0o755)

    def run(*targets: str, **variables: str) -> subprocess.CompletedProcess[str]:
        env = {key: value for key, value in os.environ.items() if key not in MAKE_VARIABLES}
        env |= {"UV_PROJECT_ENVIRONMENT": sys.prefix, "UV_OFFLINE": "1", "NO_COLOR": "1"}
        env["MYPY_CACHE_DIR"] = str(mypy_cache)
        env |= {"NPM_CALLS": str(npm_calls), "NPM_FAILS": "nothing"} | variables
        env["PATH"] = f"{stub.parent}{os.pathsep}{env['PATH']}"
        return subprocess.run(  # noqa: S603
            [make, *targets],
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )

    return run


@pytest.fixture
def run_git(project: Path) -> RunGit:
    """Turn the copy into a repository with one commit on `main`, and return a Git runner."""
    git = shutil.which("git")
    assert git is not None, "git is required"
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env |= {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
    for role in ("AUTHOR", "COMMITTER"):
        env |= {f"GIT_{role}_NAME": "Test", f"GIT_{role}_EMAIL": "test@example.com"}

    def run(*arguments: str) -> str:
        result = subprocess.run(  # noqa: S603
            [git, *arguments], cwd=project, env=env, capture_output=True, text=True, check=False
        )
        assert result.returncode == 0, result.stderr
        return result.stdout.strip()

    run("init", "-q", "-b", "main")
    run("add", "-A")
    run("commit", "-q", "-m", "baseline")
    return run
