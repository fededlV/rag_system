"""Contract of the CI workflow (S6.3)."""

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/ci.yml"
TEXT = WORKFLOW.read_text(encoding="utf-8")
CONTENT: dict[Any, Any] = yaml.safe_load(TEXT)
JOBS: dict[str, dict[str, Any]] = CONTENT["jobs"]

# The make targets of each job, in order. `make setup` comes first in all of them.
TARGETS = {
    "lint": ["setup", "lint", "fmt"],
    "test": ["setup", "test", "test-diff"],
    "scan": ["setup", "scan"],
    "build": ["setup", "build"],
    "e2e": ["setup", "e2e"],
}

each_job = pytest.mark.parametrize("name", sorted(JOBS))


def steps_using(name: str, action: str) -> list[dict[str, Any]]:
    return [step for step in JOBS[name]["steps"] if step.get("uses", "").startswith(f"{action}@")]


def make_targets(name: str) -> list[str]:
    commands = "\n".join(step.get("run", "") for step in JOBS[name]["steps"])
    return re.findall(r"\bmake ([\w-]+)", commands)


def test_triggers_are_pull_requests_and_pushes_to_main() -> None:
    # YAML 1.1 reads the key `on` as a boolean.
    assert CONTENT[True] == {"push": {"branches": ["main"]}, "pull_request": {"branches": ["main"]}}


def test_jobs_run_the_expected_targets() -> None:
    assert {name: make_targets(name) for name in JOBS} == TARGETS


def test_every_target_exists() -> None:
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    defined = set(re.findall(r"^([\w-]+):(?!=)", makefile, re.MULTILINE))

    assert {target for name in JOBS for target in make_targets(name)} <= defined


def test_only_the_diff_check_is_conditional() -> None:
    assert not [name for name, job in JOBS.items() if "if" in job or "continue-on-error" in job]
    steps = [step for job in JOBS.values() for step in job["steps"]]
    assert not [step for step in steps if "continue-on-error" in step]
    [conditional] = [step for step in steps if "if" in step]
    assert conditional["run"] == "make test-diff"
    assert conditional["if"] == "github.event_name == 'pull_request'"


def test_permissions_are_read_only_and_no_secret_is_used() -> None:
    assert CONTENT["permissions"] == {"contents": "read"}
    assert not [name for name, job in JOBS.items() if "permissions" in job]
    assert not re.search(r"\bsecrets\b|github\.token", TEXT)


@each_job
def test_job_has_a_timeout(name: str) -> None:
    assert 0 < JOBS[name]["timeout-minutes"] <= 15


@each_job
def test_checkout_has_the_full_history_and_no_credentials(name: str) -> None:
    [checkout] = steps_using(name, "actions/checkout")

    assert checkout["with"] == {"fetch-depth": 0, "persist-credentials": False}


@each_job
def test_uv_is_pinned_and_installed_before_setup(name: str) -> None:
    steps = JOBS[name]["steps"]
    [install] = steps_using(name, "astral-sh/setup-uv")
    setup = next(index for index, step in enumerate(steps) if step.get("run") == "make setup")

    assert re.fullmatch(r"\d+\.\d+\.\d+", install["with"]["version"])
    assert steps.index(install) < setup


@each_job
def test_node_is_the_version_of_the_web_project_and_comes_before_setup(name: str) -> None:
    steps = JOBS[name]["steps"]
    [install] = steps_using(name, "actions/setup-node")
    setup = next(index for index, step in enumerate(steps) if step.get("run") == "make setup")

    version = (ROOT / "web/.nvmrc").read_text(encoding="utf-8").strip()
    assert install["with"] == {"node-version": version}
    assert steps.index(install) < setup


def test_only_the_e2e_job_installs_the_locked_browser() -> None:
    command = "npx --no-install playwright install --with-deps chromium"
    found = {
        name: [step.get("run") for step in job["steps"] if "playwright" in step.get("run", "")]
        for name, job in JOBS.items()
    }
    assert {name: commands for name, commands in found.items() if commands} == {"e2e": [command]}

    runs = [step.get("run") for step in JOBS["e2e"]["steps"]]
    assert runs.index("make setup") < runs.index(command) < runs.index("make e2e")
    [step] = [step for step in JOBS["e2e"]["steps"] if step.get("run") == command]
    assert step["working-directory"] == "web"


@each_job
def test_actions_are_pinned_to_a_commit(name: str) -> None:
    actions = [step["uses"] for step in JOBS[name]["steps"] if "uses" in step]

    assert actions
    assert all(re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", action) for action in actions)
