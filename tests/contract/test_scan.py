"""`make scan` with stub scanners (S6.1, S6.2). CI runs it with the real ones."""

import os
from collections.abc import Callable
from pathlib import Path
from subprocess import CompletedProcess

import pytest

from tests.contract.conftest import RunGit, RunMake

# gitleaks exits 0 when it cannot read the repository, so the stubs copy its output.
DOCKER = """\
#!/bin/sh
echo "docker $*" >> "$CALLS"
case "$DOCKER_MODE:$*" in
  missing:*) exit 127 ;;
  leak:*) echo "12:00AM WRN leaks found: 1"; exit 1 ;;
  leak-staged:*--staged*) echo "12:00AM WRN leaks found: 1"; exit 1 ;;
  unreadable:*) echo '12:00AM ERR error="stderr is not empty"' >&2 ;;
  empty:*) echo "12:00AM INF 0 commits scanned." >&2; exit 0 ;;
esac
case "$*" in
  *--staged*) echo "12:00AM INF 0 commits scanned." >&2 ;;
  *) echo "12:00AM INF 10 commits scanned." >&2 ;;
esac
echo "12:00AM INF no leaks found" >&2
"""

UV = """\
#!/bin/sh
echo "uv $*" >> "$CALLS"
case "$*" in
  *"$UV_FAILS"*) echo "stub failure"; exit "${UV_CODE:-1}" ;;
esac
"""

Scan = Callable[..., tuple[CompletedProcess[str], list[str]]]


@pytest.fixture
def scan(run_git: RunGit, run_make: RunMake, npm_calls: Path, tmp_path: Path) -> Scan:
    stubs, calls = tmp_path / "bin", tmp_path / "calls"
    stubs.mkdir()
    for name, content in (("docker", DOCKER), ("uv", UV)):
        (stubs / name).write_text(content, encoding="utf-8")
        (stubs / name).chmod(0o755)

    def run(*arguments: str, **variables: str) -> tuple[CompletedProcess[str], list[str]]:
        calls.write_text("", encoding="utf-8")
        defaults = {
            "CALLS": str(calls),
            "DOCKER_MODE": "clean",
            "UV_FAILS": "nothing",
            "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}",
        }
        npm_calls.write_text("", encoding="utf-8")
        result = run_make("scan", *arguments, **(defaults | variables))
        npm = [f"npm {line}" for line in npm_calls.read_text(encoding="utf-8").splitlines()]
        return result, [*calls.read_text(encoding="utf-8").splitlines(), *npm]

    return run


def assert_every_scanner_ran(calls: list[str]) -> None:
    gitleaks = [call for call in calls if call.startswith("docker") and "gitleaks" in call]
    assert len(gitleaks) == 2
    assert [("--staged" in call) for call in gitleaks] == [False, True]
    assert all("--redact" in call for call in gitleaks)
    assert any("ruff check" in call and "--select S" in call for call in calls)
    assert any("pip-audit" in call for call in calls)
    # Any severity, and also the development packages.
    assert "npm --prefix web audit" in calls


def test_clean_tree_runs_every_scanner_and_passes(scan: Scan) -> None:
    result, calls = scan()

    assert result.returncode == 0, result.stdout + result.stderr
    assert_every_scanner_ran(calls)
    [export] = [call for call in calls if call.startswith("uv export")]
    assert "--locked" in export


@pytest.mark.parametrize(
    ("variables", "scanner"),
    [
        ({"DOCKER_MODE": "leak"}, "gitleaks"),
        ({"DOCKER_MODE": "leak-staged"}, "gitleaks"),
        ({"DOCKER_MODE": "missing"}, "gitleaks"),
        ({"DOCKER_MODE": "unreadable"}, "gitleaks"),
        ({"DOCKER_MODE": "empty"}, "gitleaks"),
        ({"UV_FAILS": "ruff check"}, "ruff"),
        ({"UV_FAILS": "ruff check", "UV_CODE": "127"}, "ruff"),
        ({"UV_FAILS": "pip-audit"}, "pip-audit"),
        ({"UV_FAILS": "pip-audit", "UV_CODE": "127"}, "pip-audit"),
        ({"NPM_FAILS": "audit"}, "npm audit"),
    ],
)
def test_failing_scanner_is_named_and_the_others_still_run(
    scan: Scan, variables: dict[str, str], scanner: str
) -> None:
    result, calls = scan(**variables)

    assert result.returncode != 0
    failures = [line for line in result.stderr.splitlines() if line.startswith("FAIL")]
    assert failures
    assert all(scanner in line for line in failures)
    assert_every_scanner_ran(calls)


def test_failed_export_fails_the_dependency_audit(scan: Scan) -> None:
    result, _ = scan(UV_FAILS="export")

    assert result.returncode != 0
    assert "FAIL pip-audit" in result.stderr


def test_linked_worktree_mounts_the_common_directory_read_only(
    scan: Scan, run_git: RunGit, project: Path, tmp_path: Path
) -> None:
    _, calls = scan()
    assert all(f"{project}:{project}:ro" in call for call in calls if call.startswith("docker"))

    worktree = tmp_path / "linked"
    run_git("worktree", "add", "-q", str(worktree))
    result, calls = scan("-C", str(worktree))

    assert result.returncode == 0, result.stdout + result.stderr
    gitleaks = [call for call in calls if call.startswith("docker")]
    assert len(gitleaks) == 2
    for call in gitleaks:
        assert f"{worktree}:{worktree}:ro" in call
        assert f"{project}/.git:{project}/.git:ro" in call
