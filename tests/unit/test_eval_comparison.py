"""Pairs of runs that a report accepts or rejects (S7.1)."""

import dataclasses
from pathlib import Path
from typing import Any

import pytest

from rag_system.evaluation.comparison import ReportError, load_runs
from rag_system.observability.store import EvaluationStore, RunIdentity, RunStatus
from tests.unit.test_evaluation_store import IDENTITY

BASELINE = dataclasses.replace(
    IDENTITY,
    system="baseline",
    index_state_hash=None,
    retrieval_settings=None,
    role_prefix_tokens='{"viewer": 10}',
)
FINAL: dict[str, Any] = {
    "case_selection": "final",
    "case_ids_sha256": "9" * 64,
    "judge": "final",
    "final_judge_model": "claude-sonnet-5-6",
}
IDS = {
    "rag": "rag",
    "baseline": "baseline",
    "final_rag": "final_rag",
    "final_baseline": "final_baseline",
}


def add(
    store: EvaluationStore, run_id: str, identity: RunIdentity, status: RunStatus = "completed"
) -> None:
    store.create_run(run_id, identity, git_commit=None, git_dirty=False)
    store.set_status(run_id, status)


def make_store(tmp_path: Path, **changes: dict[str, Any]) -> EvaluationStore:
    """Store the four runs of a valid report, with changes in the identity of some."""
    store = EvaluationStore(tmp_path / "eval.sqlite3")
    identities = {
        "rag": IDENTITY,
        "baseline": BASELINE,
        "final_rag": dataclasses.replace(IDENTITY, **FINAL),
        "final_baseline": dataclasses.replace(BASELINE, **FINAL),
    }
    for run_id, identity in identities.items():
        add(store, run_id, dataclasses.replace(identity, **changes.get(run_id, {})))
    return store


def test_comparable_runs_are_loaded(tmp_path: Path) -> None:
    store = make_store(tmp_path)

    runs = load_runs(store, **IDS)
    assert runs.final_rag is not None
    assert runs.final_rag.run.run_id == "final_rag"

    store.set_status("rag", "completed_with_errors")
    main = load_runs(store, rag="rag", baseline="baseline")
    assert (main.rag.run.run_id, main.baseline.run.run_id) == ("rag", "baseline")
    assert (main.final_rag, main.final_baseline) == (None, None)


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"rag": "missing"}, "--rag: unknown run 'missing'"),
        ({"rag": "baseline"}, "--rag: 'baseline' is a run of baseline"),
        ({"baseline": "rag"}, "--baseline: 'rag' is a run of rag"),
        ({"final_rag": None}, "must be given together"),
        ({"final_baseline": None}, "must be given together"),
        ({"final_rag": "final_baseline"}, "--final-rag"),
        ({"final_rag": "rag", "final_baseline": "baseline"}, "--cases final --judge final"),
    ],
)
def test_wrong_run_is_rejected(
    tmp_path: Path, options: dict[str, str | None], message: str
) -> None:
    with pytest.raises(ReportError, match=message):
        load_runs(make_store(tmp_path), **{**IDS, **options})  # type: ignore[arg-type]


@pytest.mark.parametrize("status", ["running", "stopped_budget", "failed"])
def test_unfinished_run_is_rejected(tmp_path: Path, status: RunStatus) -> None:
    store = make_store(tmp_path)
    store.set_status("baseline", status)

    with pytest.raises(ReportError, match=f"has the status {status}"):
        load_runs(store, rag="rag", baseline="baseline")


COMMON = [
    "dataset_sha256",
    "corpus_sha256",
    "split",
    "generation_model",
    "generation_max_output_tokens",
    "judge_max_output_tokens",
    "prompt_version",
    "prompt_sha256",
    "pricing_sha256",
    "deepeval_version",
    "routine_judge_model",
    "judge_effort",
    "judge_steps_sha256",
]


@pytest.mark.parametrize("field", [*COMMON, "case_selection", "case_ids_sha256"])
def test_pair_that_differs_is_rejected(tmp_path: Path, field: str) -> None:
    store = make_store(tmp_path, baseline={field: "other"})

    with pytest.raises(ReportError, match=f"--rag and --baseline .*: {field}$"):
        load_runs(store, rag="rag", baseline="baseline")


@pytest.mark.parametrize("field", [*COMMON, "index_state_hash", "retrieval_settings"])
def test_final_pair_that_differs_from_the_main_pair_is_rejected(tmp_path: Path, field: str) -> None:
    is_rag_only = field in ("index_state_hash", "retrieval_settings")
    change = {field: "other"}
    store = make_store(
        tmp_path, final_rag=change, **({} if is_rag_only else {"final_baseline": change})
    )

    with pytest.raises(ReportError, match=f"--rag and --final-rag .*: {field}$"):
        load_runs(store, **IDS)


def test_final_pair_with_another_final_judge_is_rejected(tmp_path: Path) -> None:
    store = make_store(tmp_path, final_baseline={"final_judge_model": "other"})

    with pytest.raises(ReportError, match="--final-rag and --final-baseline .*final_judge_model"):
        load_runs(store, **IDS)
