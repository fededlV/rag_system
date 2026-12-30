"""What an evaluation run will do, its upper cost estimate, and its identity (S5.3, S6.1)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from rag_system.config import Settings
from rag_system.domain.models import Role, TokenUsage
from rag_system.evaluation.dataset import Case, Split
from rag_system.evaluation.generation_metrics import (
    CALLS_PER_METRIC,
    correctness_steps_sha256,
    planned_metrics,
)
from rag_system.evaluation.judge import deepeval_version
from rag_system.evaluation.selection import CaseSelection, case_ids_sha256
from rag_system.generation.prompts import get_prompt
from rag_system.ingestion.loader import load_corpus
from rag_system.observability.store import RunIdentity
from rag_system.resilience.pricing import PricingTable
from rag_system.retrieval.model_files import get_spec

type SystemName = Literal["rag", "baseline"]
type JudgeOption = Literal["routine", "final", "none"]

# Upper limits for the estimate. The real corpus and prompts are below them.
MAX_RAG_INPUT_TOKENS = 8_000
MAX_BASELINE_INPUT_TOKENS = 130_000
MAX_JUDGE_INPUT_TOKENS = 10_000


@dataclass(frozen=True)
class RunPlan:
    """The choices of a run and the cases that they select, in their order of execution."""

    system: SystemName
    split: Split
    selection: CaseSelection
    judge: JudgeOption
    cases: tuple[Case, ...]

    def judge_models(self, settings: Settings) -> tuple[str, ...]:
        """Return the routine judge and then the final one, if the run uses them."""
        evaluation = settings.evaluation
        if self.judge == "none":
            return ()
        if self.judge == "routine":
            return (evaluation.routine_judge_model,)
        return (evaluation.routine_judge_model, evaluation.final_judge_model)


@dataclass(frozen=True)
class RunEstimate:
    """The most calls that the plan needs without retries, and their highest cost."""

    generation_calls: int
    judge_calls: int
    cost_usd: float


def estimate_run(plan: RunPlan, settings: Settings, pricing: PricingTable) -> RunEstimate:
    """Price every planned call with its maximum input and output."""
    output = settings.generation.max_output_tokens
    if plan.system == "baseline":
        usage = TokenUsage(0, output, cache_creation_input_tokens=MAX_BASELINE_INPUT_TOKENS)
    else:
        usage = TokenUsage(MAX_RAG_INPUT_TOKENS, output)
    cost = len(plan.cases) * pricing.calculate_cost(settings.generation.model, usage)

    answer_cases = sum(case.expected_behavior == "answer" for case in plan.cases)
    judge_usage = TokenUsage(MAX_JUDGE_INPUT_TOKENS, settings.evaluation.judge_max_output_tokens)
    judge_calls = 0
    for index, model in enumerate(plan.judge_models(settings)):
        metrics = planned_metrics(plan.system, final_judge=index == 1)
        calls = answer_cases * sum(CALLS_PER_METRIC[name] for name in metrics)
        judge_calls += calls
        cost += calls * pricing.calculate_cost(model, judge_usage)
    return RunEstimate(len(plan.cases), judge_calls, cost)


def corpus_sha256(corpus_dir: Path) -> str:
    """Return the digest of the path and the content of every document."""
    return _digest([[item.doc_id, item.content_hash] for item in load_corpus(corpus_dir)])


def retrieval_settings(settings: Settings) -> str:
    """Return the settings that can change what RAG retrieves or answers."""
    retrieval = settings.retrieval
    values: dict[str, object] = {
        "mode": retrieval.mode,
        "embedder": get_spec(settings.embedding.model).model_id,
        "top_k": retrieval.top_k,
        "min_score": retrieval.dense_min_score(settings.embedding.model),
        "rrf_k": retrieval.rrf_k,
        "prefetch_limit": retrieval.prefetch_limit,
        "reranker": retrieval.reranker.enabled,
    }
    if retrieval.reranker.enabled:
        values |= {
            "reranker_model": retrieval.reranker.model,
            "reranker_candidates": retrieval.reranker.candidates,
            "reranker_min_score": retrieval.reranker.min_score,
            "reranker_timeout_seconds": retrieval.reranker.timeout_seconds,
        }
    return json.dumps(values, sort_keys=True)


def build_identity(
    plan: RunPlan,
    settings: Settings,
    *,
    dataset: Path,
    index_state_hash: str | None = None,
    prefix_tokens: Mapping[Role, int] | None = None,
) -> RunIdentity:
    judges = plan.judge_models(settings)
    prompt = get_prompt(settings.generation.prompt_version)
    is_rag = plan.system == "rag"
    return RunIdentity(
        system=plan.system,
        split=plan.split,
        case_selection=plan.selection,
        case_ids_sha256=case_ids_sha256(plan.cases),
        judge=plan.judge,
        generation_model=settings.generation.model,
        generation_max_output_tokens=settings.generation.max_output_tokens,
        routine_judge_model=judges[0] if judges else None,
        final_judge_model=judges[1] if len(judges) > 1 else None,
        judge_max_output_tokens=settings.evaluation.judge_max_output_tokens,
        judge_effort=settings.evaluation.judge_effort,
        judge_steps_sha256=correctness_steps_sha256(),
        prompt_version=prompt.version,
        prompt_sha256=prompt.sha256,
        dataset_sha256=_file_sha256(dataset),
        corpus_sha256=corpus_sha256(settings.corpus_dir),
        index_state_hash=index_state_hash,
        retrieval_settings=retrieval_settings(settings) if is_rag else None,
        role_prefix_tokens=(
            json.dumps({role.value: count for role, count in prefix_tokens.items()})
            if prefix_tokens is not None
            else None
        ),
        pricing_sha256=_file_sha256(settings.budget.pricing_file),
        deepeval_version=deepeval_version() if judges else None,
    )


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _digest(value: Sequence[object]) -> str:
    return hashlib.sha256(json.dumps(value).encode("utf-8")).hexdigest()
