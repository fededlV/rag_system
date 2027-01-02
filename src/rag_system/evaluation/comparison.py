"""Loads stored runs, and rejects the pairs that a report cannot compare (S7.1)."""

from __future__ import annotations

from dataclasses import dataclass

from rag_system.observability.store import (
    CaseResult,
    EvaluationStore,
    JudgeScore,
    PaidCall,
    StoredRun,
)

_FINISHED = ("completed", "completed_with_errors")
_COMMON_FIELDS = (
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
)
_PAIR_FIELDS = (*_COMMON_FIELDS, "case_selection", "case_ids_sha256", "final_judge_model")
_RETRIEVAL_FIELDS = ("index_state_hash", "retrieval_settings")


class ReportError(Exception):
    """The runs do not allow a report."""


@dataclass(frozen=True)
class RunData:
    """A run with everything that the store has about it."""

    run: StoredRun
    cases: tuple[CaseResult, ...]
    scores: tuple[JudgeScore, ...]
    calls: tuple[PaidCall, ...]

    @property
    def finished(self) -> bool:
        """Whether the measurements are complete enough for aggregates."""
        return self.run.status in _FINISHED


@dataclass(frozen=True)
class ReportRuns:
    """The main pair, and the optional pair that the final judge also scored."""

    rag: RunData
    baseline: RunData
    final_rag: RunData | None = None
    final_baseline: RunData | None = None


def load_runs(
    store: EvaluationStore,
    *,
    rag: str,
    baseline: str,
    final_rag: str | None = None,
    final_baseline: str | None = None,
) -> ReportRuns:
    """Return comparable runs, or raise `ReportError` with the reason."""
    if (final_rag is None) != (final_baseline is None):
        raise ReportError("--final-rag and --final-baseline must be given together")
    main_rag = _load(store, "--rag", rag, "rag")
    main_baseline = _load(store, "--baseline", baseline, "baseline")
    _require_equal("--rag", main_rag, "--baseline", main_baseline, _PAIR_FIELDS)
    if final_rag is None or final_baseline is None:
        return ReportRuns(main_rag, main_baseline)

    last_rag = _load(store, "--final-rag", final_rag, "rag")
    last_baseline = _load(store, "--final-baseline", final_baseline, "baseline")
    _require_equal("--final-rag", last_rag, "--final-baseline", last_baseline, _PAIR_FIELDS)
    for option, data in (("--final-rag", last_rag), ("--final-baseline", last_baseline)):
        identity = data.run.identity
        if (identity.case_selection, identity.judge) != ("final", "final"):
            raise ReportError(f"{option} must be a run with `--cases final --judge final`")
    _require_equal(
        "--rag", main_rag, "--final-rag", last_rag, (*_COMMON_FIELDS, *_RETRIEVAL_FIELDS)
    )
    return ReportRuns(main_rag, main_baseline, last_rag, last_baseline)


def find_run(store: EvaluationStore, run_id: str) -> RunData | None:
    """Return a run in any state, or `None` if the run or the store does not exist."""
    run = store.get_run(run_id) if store.has_data() else None
    return None if run is None else _with_measurements(store, run)


def _load(store: EvaluationStore, option: str, run_id: str, system: str) -> RunData:
    run = store.get_run(run_id)
    if run is None:
        raise ReportError(f"{option}: unknown run '{run_id}'")
    if run.identity.system != system:
        raise ReportError(f"{option}: '{run_id}' is a run of {run.identity.system}, not {system}")
    if run.status not in _FINISHED:
        raise ReportError(f"{option}: '{run_id}' has the status {run.status}")
    return _with_measurements(store, run)


def _with_measurements(store: EvaluationStore, run: StoredRun) -> RunData:
    return RunData(
        run=run,
        cases=store.case_results(run.run_id),
        scores=store.judge_scores(run.run_id),
        calls=store.paid_calls(run.run_id),
    )


def _require_equal(
    left_name: str, left: RunData, right_name: str, right: RunData, fields: tuple[str, ...]
) -> None:
    changed = left.run.identity.differences(right.run.identity)
    different = [name for name in fields if name in changed]
    if different:
        raise ReportError(
            f"{left_name} and {right_name} are not comparable; "
            f"they differ in: {', '.join(different)}"
        )
