"""`make test-diff` on temporary repositories (S1.4)."""

import shutil
from pathlib import Path

import pytest

from tests.contract.conftest import RunGit, RunMake


@pytest.fixture(autouse=True)
def small_suite(project: Path) -> None:
    """Replace the unit tests of the copy: only the coverage of the change matters here."""
    shutil.rmtree(project / "tests/unit")
    (project / "tests/unit").mkdir()
    (project / "tests/unit/test_sample.py").write_text(
        "def test_sample() -> None:\n"
        "    from rag_system import sample\n\n"
        "    assert sample.classify(1) == 1\n",
        encoding="utf-8",
    )
    write_sample(project, covered=1, uncovered=0)


def write_sample(project: Path, *, covered: int, uncovered: int) -> None:
    """Write a module whose test runs `covered` of its new lines and skips `uncovered`."""
    lines = ["def classify(value: int) -> int:"]
    lines += [f"    value += {index} * 0" for index in range(covered)]
    lines += ["    if value > 0:", "        return value"]
    lines += [f"    value -= {index}" for index in range(uncovered)]
    (project / "src/rag_system/sample.py").write_text("\n".join(lines) + "\n", encoding="utf-8")


@pytest.mark.parametrize(("covered", "uncovered", "passes"), [(18, 2, True), (17, 3, False)])
def test_threshold_is_90_percent_of_the_changed_lines(
    project: Path, run_git: RunGit, run_make: RunMake, covered: int, uncovered: int, passes: bool
) -> None:
    # The first covered line is already in the baseline, so it does not count as a change.
    write_sample(project, covered=covered + 1, uncovered=uncovered)

    result = run_make("test-diff")

    assert (result.returncode == 0) is passes, result.stdout + result.stderr
    assert "sample.py" in result.stdout


def test_new_file_that_no_test_imports_fails(
    project: Path, run_git: RunGit, run_make: RunMake
) -> None:
    (project / "src/rag_system/untested.py").write_text("VALUE = 1\n", encoding="utf-8")

    result = run_make("test-diff")

    assert result.returncode != 0
    assert "untested.py" in result.stdout


def test_change_outside_src_passes(project: Path, run_git: RunGit, run_make: RunMake) -> None:
    with (project / "README.md").open("a", encoding="utf-8") as readme:
        readme.write("\nA change.\n")

    result = run_make("test-diff")

    assert result.returncode == 0, result.stdout + result.stderr


def test_failing_test_fails(project: Path, run_git: RunGit, run_make: RunMake) -> None:
    (project / "tests/unit/test_defect.py").write_text(
        "def test_defect() -> None:\n    assert 1 == 2\n", encoding="utf-8"
    )

    assert run_make("test-diff").returncode != 0


def test_base_is_origin_main_when_it_exists(
    project: Path, run_git: RunGit, run_make: RunMake
) -> None:
    run_git("switch", "-q", "-c", "feature")
    write_sample(project, covered=1, uncovered=20)
    run_git("commit", "-q", "-a", "-m", "uncovered")
    assert run_make("test-diff").returncode != 0

    run_git("update-ref", "refs/remotes/origin/main", "HEAD")
    assert run_make("test-diff").returncode == 0
    assert run_make("test-diff", "DIFF_BASE=main").returncode != 0


def test_unknown_base_fails_and_is_named(project: Path, run_git: RunGit, run_make: RunMake) -> None:
    result = run_make("test-diff", DIFF_BASE="no-such-ref")

    assert result.returncode != 0
    assert "no-such-ref" in result.stderr
    assert "pytest" not in result.stdout
