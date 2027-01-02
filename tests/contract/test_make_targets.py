"""Contract of the basic `make` targets (S1.1, S1.2, S1.3, S1.5, S1.6)."""

import hashlib
import json
import os
import re
import zipfile
from pathlib import Path

import pytest

from tests.contract.conftest import ROOT, RunGit, RunMake

UNUSED_IMPORT = '"""Defect."""\n\nimport os\n'
TYPE_ERROR = '"""Defect."""\n\nVALUE: int = "text"\n'
MISFORMATTED = '"""Defect."""\n\nVALUE   =   [1,2]\n'
FAILING_TEST = "def test_defect() -> None:\n    assert 1 == 2\n"

# What each target runs in `web/`, in order.
WEB_STEPS = {
    "setup": ["ci --ignore-scripts"],
    "lint": ["run lint"],
    "fmt": ["run fmt"],
    "fmt-fix": ["run fmt-fix"],
    "test": ["run test"],
    "test-diff": ["run test:coverage"],
    "build": ["run build", "run check-bundle"],
    "e2e": ["run build"],
}

CACHES = {"__pycache__", ".mypy_cache", ".ruff_cache", ".pytest_cache"}


def snapshot(project: Path) -> dict[str, str]:
    return {
        str(path.relative_to(project)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in project.rglob("*")
        if path.is_file() and not CACHES & set(path.parts)
    }


def changed(before: dict[str, str], after: dict[str, str]) -> set[str]:
    return {name for name in before | after if before.get(name) != after.get(name)}


@pytest.mark.parametrize("target", ["lint", "fmt", "test"])
def test_check_passes_and_modifies_nothing_on_a_clean_tree(
    project: Path, run_make: RunMake, target: str
) -> None:
    before = snapshot(project)

    result = run_make(target)

    assert result.returncode == 0, result.stdout + result.stderr
    assert changed(before, snapshot(project)) == set()


@pytest.mark.parametrize(
    ("target", "path", "content"),
    [
        ("lint", "src/rag_system/defect.py", UNUSED_IMPORT),
        ("lint", "tests/unit/defect.py", UNUSED_IMPORT),
        ("lint", "src/rag_system/defect.py", TYPE_ERROR),
        ("lint", "tests/unit/defect.py", TYPE_ERROR),
        ("fmt", "src/rag_system/defect.py", MISFORMATTED),
        ("fmt", "tests/unit/defect.py", MISFORMATTED),
        ("test", "tests/unit/test_defect.py", FAILING_TEST),
    ],
)
def test_check_fails_and_names_the_defective_file(
    project: Path, run_make: RunMake, target: str, path: str, content: str
) -> None:
    (project / path).write_text(content, encoding="utf-8")

    result = run_make(target)

    assert result.returncode != 0
    assert path in result.stdout + result.stderr


def test_test_target_leaves_e2e_tests_out(project: Path, run_make: RunMake) -> None:
    (project / "tests/unit/test_marked.py").write_text(
        "import pytest\n\n\n@pytest.mark.e2e\ndef test_marked() -> None:\n    assert 1 == 2\n",
        encoding="utf-8",
    )

    result = run_make("test")

    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("target", ["test", "test-diff", "e2e"])
def test_targets_deselect_the_tests_of_the_real_model(
    project: Path, run_make: RunMake, run_git: RunGit, tmp_path: Path, target: str
) -> None:
    passing = "\n\n@pytest.mark.{}\ndef test_{}() -> None:\n    assert True\n"
    failing = "\n\n{}def test_{}() -> None:\n    assert False\n"
    folder = project / "tests/integration"
    folder.mkdir()
    (folder / "test_marked.py").write_text(
        "import pytest\n"
        + passing.format("e2e", "infrastructure")
        + failing.format("@pytest.mark.model\n", "model")
        + failing.format("@pytest.mark.e2e\n@pytest.mark.model\n", "both"),
        encoding="utf-8",
    )
    docker = tmp_path / "bin/docker"
    docker.parent.mkdir()
    docker.write_text("#!/bin/sh\n", encoding="utf-8")
    docker.chmod(0o755)

    result = run_make(target, PATH=f"{docker.parent}{os.pathsep}{os.environ['PATH']}")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "deselected" in result.stdout
    assert "skipped" not in result.stdout


def test_fmt_fix_changes_only_the_misformatted_file(project: Path, run_make: RunMake) -> None:
    (project / "src/rag_system/defect.py").write_text(MISFORMATTED, encoding="utf-8")
    before = snapshot(project)

    fix, check = run_make("fmt-fix"), run_make("fmt")

    assert fix.returncode == 0, fix.stdout + fix.stderr
    assert check.returncode == 0, check.stdout + check.stderr
    assert changed(before, snapshot(project)) == {"src/rag_system/defect.py"}


def test_setup_installs_from_the_lock_and_rejects_an_outdated_one(
    project: Path, run_make: RunMake, tmp_path: Path
) -> None:
    # Without dependencies, uv can compare the manifest and the lock with no network or cache.
    manifest, lock = project / "pyproject.toml", project / "uv.lock"
    text = '[project]\nname = "demo"\nversion = "{}"\nrequires-python = "==3.12.*"\n'
    manifest.write_text(text.format("0.1.0"), encoding="utf-8")
    lock.write_text(
        'version = 1\nrevision = 3\nrequires-python = "==3.12.*"\n\n'
        '[[package]]\nname = "demo"\nversion = "0.1.0"\nsource = { virtual = "." }\n',
        encoding="utf-8",
    )
    locked = lock.read_bytes()
    venv = tmp_path / "venv"

    current = run_make("setup", UV_PROJECT_ENVIRONMENT=str(venv))

    assert current.returncode == 0, current.stdout + current.stderr
    assert "version_info = 3.12" in (venv / "pyvenv.cfg").read_text(encoding="utf-8")
    assert lock.read_bytes() == locked

    manifest.write_text(text.format("0.2.0"), encoding="utf-8")
    outdated = run_make("setup", UV_PROJECT_ENVIRONMENT=str(venv))

    assert outdated.returncode != 0
    assert "lockfile" in outdated.stderr
    assert lock.read_bytes() == locked


def test_build_replaces_dist_with_one_wheel_without_the_corpus(
    project: Path, run_make: RunMake
) -> None:
    stale = project / "dist" / "rag_system-0.0.1-py3-none-any.whl"
    stale.parent.mkdir()
    stale.touch()

    result = run_make("build")

    assert result.returncode == 0, result.stdout + result.stderr
    wheels = list((project / "dist").glob("*.whl"))
    assert len(wheels) == 1
    with zipfile.ZipFile(wheels[0]) as wheel:
        files = wheel.namelist()
    assert "rag_system/__init__.py" in files
    corpus = {path.name for path in (project / "knowledge-base").rglob("*.md")}
    assert corpus
    assert not [name for name in files if "knowledge-base" in name or Path(name).name in corpus]
    assert (project / "evals" / "dataset.jsonl").is_file()
    assert not [name for name in files if "evals" in name or Path(name).name == "dataset.jsonl"]


def test_release_is_a_dry_run(project: Path, run_make: RunMake, tmp_path: Path) -> None:
    calls = tmp_path / "calls"
    stubs = tmp_path / "bin"
    stubs.mkdir()
    for name in ("git", "gh", "twine"):
        stub = stubs / name
        stub.write_text(f'#!/bin/sh\necho "{name} $*" >> "{calls}"\n', encoding="utf-8")
        stub.chmod(0o755)

    result = run_make("release", PATH=f"{stubs}{os.pathsep}{os.environ['PATH']}")

    assert result.returncode == 0, result.stdout + result.stderr
    assert any(line.startswith("DRY_RUN") for line in result.stdout.splitlines())
    assert len(list((project / "dist").glob("*.whl"))) == 1
    assert not calls.exists()
    assert "publish" not in result.stdout + result.stderr


# The web project (S7.1 of 08-web-ui-chat)


@pytest.fixture
def python_steps_pass(tmp_path: Path) -> str:
    """Return a PATH where the other tools do nothing, because only npm matters."""
    stubs = tmp_path / "other-tools"
    stubs.mkdir()
    for name in ("uv", "docker"):
        (stubs / name).write_text("#!/bin/sh\n", encoding="utf-8")
        (stubs / name).chmod(0o755)
    return f"{stubs}{os.pathsep}{os.environ['PATH']}"


@pytest.mark.parametrize("target", WEB_STEPS)
def test_target_runs_its_web_steps_and_fails_with_any_of_them(
    run_git: RunGit, run_make: RunMake, npm_calls: Path, python_steps_pass: str, target: str
) -> None:
    steps = [f"--prefix web {step}" for step in WEB_STEPS[target]]

    result = run_make(target, PATH=python_steps_pass)

    assert result.returncode == 0, result.stdout + result.stderr
    assert npm_calls.read_text(encoding="utf-8").splitlines() == steps
    for step in steps:
        assert run_make(target, PATH=python_steps_pass, NPM_FAILS=step).returncode != 0


def test_web_packages_are_exact_and_run_no_install_script() -> None:
    package = json.loads((ROOT / "web/package.json").read_text(encoding="utf-8"))
    lock = json.loads((ROOT / "web/package-lock.json").read_text(encoding="utf-8"))
    versions = package["dependencies"] | package["devDependencies"]

    assert set(package["dependencies"]) == {"react", "react-dom", "react-markdown"}
    assert [name for name, value in versions.items() if not re.fullmatch(r"[\d.]+", value)] == []
    assert lock["packages"][""]["dependencies"] == package["dependencies"]
    assert lock["packages"][""]["devDependencies"] == package["devDependencies"]
    assert package["engines"] == {"node": ">=22.23.4 <23"}
    # npm skips `pre` and `post` scripts with `ignore-scripts`.
    assert [name for name in package["scripts"] if name.startswith(("pre", "post"))] == []
    options = (ROOT / "web/.npmrc").read_text(encoding="utf-8").splitlines()
    assert {"engine-strict=true", "ignore-scripts=true"} <= set(options)


def test_the_minimum_coverage_is_for_each_web_file() -> None:
    config = (ROOT / "web/vite.config.ts").read_text(encoding="utf-8")

    assert "thresholds: { lines: 90, perFile: true }" in config
    excluded = ["src/main.tsx", "src/test-setup.ts", "src/test-data.ts", "src/**/*.test.{ts,tsx}"]
    assert f"exclude: {json.dumps(excluded)}" in config
