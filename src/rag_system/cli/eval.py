"""Logic of `rag eval`. Nothing is sent to Anthropic without `--confirm-paid`."""

from __future__ import annotations

import json
import secrets
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import cast

import typer

from rag_system.cli.eval_systems import DATASET, Clients, PaidClients, open_system
from rag_system.config import Settings
from rag_system.domain.errors import EvaluationStoreError, PricingError
from rag_system.evaluation.dataset import DatasetError, Split, load_dataset
from rag_system.evaluation.generation_metrics import MetricScorer
from rag_system.evaluation.plan import (
    JudgeOption,
    RunPlan,
    SystemName,
    estimate_run,
)
from rag_system.evaluation.run_budget import RunBudget
from rag_system.evaluation.runner import EvaluationRunner
from rag_system.evaluation.selection import CaseSelection, check_selection, select_cases
from rag_system.observability.store import (
    CaseResult,
    EvaluationStore,
    RunIdentity,
    StoredRun,
)
from rag_system.resilience.cost_guard import CostGuard
from rag_system.resilience.pricing import PricingTable, load_pricing

CHOICES = {
    "system": ("rag", "baseline"),
    "split": ("calibration", "report"),
    "cases": ("all", "pilot", "final"),
    "judge": ("routine", "final", "none"),
}
_DEFAULTS = {"split": "calibration", "cases": "all", "judge": "routine"}


class InvalidEvaluationError(Exception):
    """The options or the configuration do not allow the run (exit code 2)."""


class FailedEvaluationError(Exception):
    """The run cannot start, or it ended with errors (exit code 1)."""


@dataclass(frozen=True)
class EvalOptions:
    system: str | None
    split: str | None
    cases: str | None
    judge: str | None
    resume: str | None
    confirm_paid: bool
    json_output: bool


def run_command(options: EvalOptions, settings: Settings, clients: Clients) -> None:
    """Print the plan and stop, or execute it after an explicit confirmation."""
    chosen: dict[str, str | None] = {name: getattr(options, name) for name in CHOICES}
    for name, value in chosen.items():
        if value is not None and value not in CHOICES[name]:
            raise InvalidEvaluationError(
                f"invalid --{name} '{value}'; expected {', '.join(CHOICES[name])}"
            )
    if options.resume is None and options.system is None:
        raise InvalidEvaluationError("--system is required without --resume")

    pricing = _load_pricing(settings)
    store = EvaluationStore(settings.evaluation.store_path)
    stored = None
    if options.resume is not None:
        stored = _load_unfinished(store, options.resume)
        chosen = {**_merge_stored(chosen, stored)}
    else:
        chosen = {name: value or _DEFAULTS.get(name) for name, value in chosen.items()}
    plan = _build_plan(chosen, settings)
    models = plan.judge_models(settings)
    if len(set(models)) != len(models):
        raise InvalidEvaluationError(
            "evaluation.final_judge_model must differ from evaluation.routine_judge_model"
        )
    guard = clients.cost_guard(settings, pricing)

    if not options.confirm_paid:
        run_spent = store.run_spent(stored.run_id) if stored is not None else None
        _print_plan(plan, settings, pricing, guard, run_spent, json_output=options.json_output)
        raise InvalidEvaluationError("nothing was sent; add --confirm-paid to run it")

    api_key = _require_api_key(settings)
    guard.total_spent()
    guard.check_writable()
    store.prepare()

    run_id = options.resume or _new_run_id(plan.system)
    budget = RunBudget(store, run_id, settings.evaluation.max_run_cost_usd)
    paid = PaidClients(settings, clients, api_key, guard, budget)
    scorers = [MetricScorer(paid.judge(model)) for model in models]
    with open_system(plan, settings, clients, paid) as (system, identity):
        if stored is None:
            commit, dirty = _git_state()
            store.create_run(run_id, identity, git_commit=commit, git_dirty=dirty)
        else:
            _require_same_identity(stored, identity)
        typer.echo(f"run_id={run_id}", err=True)
        runner = EvaluationRunner(
            store=store,
            run_id=run_id,
            system=system,
            scorers=scorers,
            budget=budget,
        )
        try:
            runner.run(plan.cases)
        except EvaluationStoreError:
            raise
        except Exception:
            # The cases before the error are stored and paid.
            _print_summary(store, run_id, budget, json_output=options.json_output)
            raise
    _print_summary(store, run_id, budget, json_output=options.json_output)
    _check_results(store, run_id)


def _load_pricing(settings: Settings) -> PricingTable:
    path = settings.budget.pricing_file
    try:
        pricing = load_pricing(path)
    except PricingError as error:
        raise InvalidEvaluationError(f"Pricing: {error}") from None
    for key, model in (
        ("generation.model", settings.generation.model),
        ("evaluation.routine_judge_model", settings.evaluation.routine_judge_model),
        ("evaluation.final_judge_model", settings.evaluation.final_judge_model),
    ):
        if not pricing.has_model(model):
            raise InvalidEvaluationError(f"Pricing: {key} is not defined in {path}")
    return pricing


def _load_unfinished(store: EvaluationStore, run_id: str) -> StoredRun:
    stored = store.get_run(run_id) if store.exists() else None
    if stored is None:
        raise InvalidEvaluationError(f"unknown run '{run_id}'")
    if stored.status == "completed":
        raise InvalidEvaluationError(f"run '{run_id}' is already completed")
    return stored


def _merge_stored(chosen: dict[str, str | None], stored: StoredRun) -> dict[str, str]:
    """Take the options of the stored run, and reject an option that contradicts it."""
    identity = stored.identity
    saved = {
        "system": identity.system,
        "split": identity.split,
        "cases": identity.case_selection,
        "judge": identity.judge,
    }
    different = [name for name, value in chosen.items() if value not in (None, saved[name])]
    if different:
        names = ", ".join(f"--{name}" for name in different)
        raise InvalidEvaluationError(f"the stored run has another value for: {names}")
    return saved


def _require_same_identity(stored: StoredRun, identity: RunIdentity) -> None:
    different = stored.identity.differences(identity)
    if different:
        raise InvalidEvaluationError(
            f"cannot resume '{stored.run_id}'; these fields changed: {', '.join(different)}"
        )


def _build_plan(chosen: Mapping[str, str | None], settings: Settings) -> RunPlan:
    split, selection = cast(Split, chosen["split"]), cast(CaseSelection, chosen["cases"])
    try:
        check_selection(split, selection)
    except ValueError as error:
        raise InvalidEvaluationError(str(error)) from None
    try:
        cases = select_cases(
            load_dataset(DATASET),
            split=split,
            selection=selection,
            final_subset=settings.evaluation.final_subset,
        )
    except DatasetError as error:
        raise InvalidEvaluationError(f"Dataset: {error}") from None
    return RunPlan(
        system=cast(SystemName, chosen["system"]),
        split=split,
        selection=selection,
        judge=cast(JudgeOption, chosen["judge"]),
        cases=cases,
    )


def _require_api_key(settings: Settings) -> str:
    secret = settings.anthropic_api_key
    api_key = secret.get_secret_value().strip() if secret is not None else ""
    if not api_key:
        raise FailedEvaluationError(
            "ANTHROPIC_API_KEY is not set; add it to .env or the environment"
        )
    return api_key


def _new_run_id(system: str) -> str:
    return f"{system}-{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{secrets.token_hex(3)}"


def _git_state() -> tuple[str | None, bool]:
    """Return the commit and whether there are changes, or no commit outside a repository."""
    git = shutil.which("git")
    if git is None:
        return None, False

    def ask(*arguments: str) -> str | None:
        result = subprocess.run(  # noqa: S603 - fixed arguments
            [git, *arguments], capture_output=True, text=True, check=False
        )
        return result.stdout.strip() if result.returncode == 0 else None

    commit = ask("rev-parse", "HEAD")
    return commit, commit is not None and bool(ask("status", "--porcelain"))


def _print_plan(
    plan: RunPlan,
    settings: Settings,
    pricing: PricingTable,
    guard: CostGuard,
    run_spent: float | None,
    *,
    json_output: bool,
) -> None:
    estimate = estimate_run(plan, settings, pricing)
    values: dict[str, object] = {
        "system": plan.system,
        "split": plan.split,
        "cases": plan.selection,
        "judge": plan.judge,
        "case_count": len(plan.cases),
        "max_generation_calls": estimate.generation_calls,
        "max_judge_calls": estimate.judge_calls,
        "upper_cost_estimate_usd": round(estimate.cost_usd, 6),
        "max_cost_per_query_usd": settings.budget.max_cost_per_query_usd,
        "max_cost_per_call_usd": settings.evaluation.max_cost_per_call_usd,
        "max_run_cost_usd": settings.evaluation.max_run_cost_usd,
        "budget_remaining_usd": round(guard.budget_summary().remaining_usd, 6),
        "estimate_source": (
            "constant upper limits for every selected case, not a token count; "
            "excludes retries, and includes cases already stored"
        ),
    }
    if run_spent is not None:
        values["run_spent_usd"] = round(run_spent, 6)
    if json_output:
        typer.echo(json.dumps(values, allow_nan=False))
    else:
        typer.echo("\n".join(f"{name}={value}" for name, value in values.items()))


def _print_summary(
    store: EvaluationStore, run_id: str, budget: RunBudget, *, json_output: bool
) -> None:
    results = store.case_results(run_id)
    run = store.get_run(run_id)
    values = {
        "run_id": run_id,
        "status": run.status if run is not None else None,
        "case_count": len(results),
        "generation_errors": sum(item.error_type is not None for item in results),
        "judge_errors": sum(item.error_type is not None for item in store.judge_scores(run_id)),
        "invalid_citations": _count_invalid_citations(results),
        "spent_usd": round(budget.spent(), 6),
    }
    if json_output:
        typer.echo(json.dumps(values, allow_nan=False))
    else:
        typer.echo("\n".join(f"{name}={value}" for name, value in values.items()))


def _count_invalid_citations(results: Sequence[CaseResult]) -> int:
    return sum(item.citation_count - item.valid_citation_count for item in results)


def _check_results(store: EvaluationStore, run_id: str) -> None:
    run = store.get_run(run_id)
    problems = []
    invalid = _count_invalid_citations(store.case_results(run_id))
    if invalid:
        problems.append(f"{invalid} citation(s) are outside the supplied context")
    if run is None or run.status != "completed":
        problems.append(
            f"the run has cases with errors; use `rag eval --resume {run_id} --confirm-paid`"
        )
    if problems:
        raise FailedEvaluationError("; ".join(problems))
