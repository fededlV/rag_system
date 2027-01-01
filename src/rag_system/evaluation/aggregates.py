"""Aggregates the stored measurements of one run. A missing value is `None`, never zero (S7.2)."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from rag_system.evaluation.comparison import RunData
from rag_system.evaluation.generation_metrics import ANSWER_CORRECTNESS, JUDGE_METRICS
from rag_system.evaluation.operations import mean_or_none, percentile_or_none
from rag_system.observability.store import CaseResult, JudgeScore

MINIMUM_SCORED_RATIO = 0.90
_LANGUAGES = ("es", "en")
_RETRIEVAL_METRICS = ("recall", "precision", "hit_rate", "mrr", "ndcg")


@dataclass(frozen=True)
class JudgeMean:
    """The mean of a judge metric, with the cases that the judge failed to score."""

    mean: float | None
    scored: int
    eligible: int

    @property
    def complete(self) -> bool:
        return self.eligible > 0 and self.scored >= MINIMUM_SCORED_RATIO * self.eligible


@dataclass(frozen=True)
class Ratio:
    count: int
    total: int

    @property
    def value(self) -> float | None:
        return self.count / self.total if self.total else None


@dataclass(frozen=True)
class RetrievalMeans:
    case_count: int
    recall: float | None
    precision: float | None
    hit_rate: float | None
    mrr: float | None
    ndcg: float | None
    recall_gap: float | None


@dataclass(frozen=True)
class Latency:
    p50_ms: float | None
    p95_ms: float | None


@dataclass(frozen=True)
class RoleTokens:
    """Generation calls of one role. The tokens are those of the measured calls only."""

    calls: int
    estimated_calls: int
    input_tokens: int
    output_tokens: int
    cache_write_tokens: int
    cache_read_tokens: int


@dataclass(frozen=True)
class RunMetrics:
    """All the results of one run. `judges` maps a model, a metric, and a language or `all`."""

    case_count: int
    retrieval: RetrievalMeans | None
    judges: dict[str, dict[str, dict[str, JudgeMean]]]
    correctness_when_answered: dict[str, JudgeMean]
    correct_abstentions: Ratio
    false_abstentions: Ratio
    unauthorized_count: int
    valid_citations: Ratio
    rejected_citations: int
    errors: Ratio
    retrieval_latency: Latency
    generation_latency: Latency
    total_latency: Latency
    mean_generation_cost_usd: float | None
    mean_generation_cost_without_first_usd: float | None
    generation_cost_usd: float
    estimated_generation_cost_usd: float
    judge_cost_usd: float
    estimated_judge_cost_usd: float
    tokens_by_role: dict[str, RoleTokens]


def summarize_run(data: RunData) -> RunMetrics:
    cases = data.cases
    expected_answers = [case for case in cases if case.expected_behavior == "answer"]
    expected_abstentions = [case for case in cases if case.expected_behavior == "abstain"]
    generated = [case for case in cases if case.error_type is None]
    answered = {case.case_id for case in expected_answers if case.abstained is False}
    models = sorted({score.judge_model for score in data.scores})
    costs, first_cases = _generation_costs(data)
    return RunMetrics(
        case_count=len(cases),
        retrieval=_retrieval(expected_answers) if data.run.identity.system == "rag" else None,
        judges={model: _judge_metrics(data, model) for model in models},
        correctness_when_answered={
            model: _judge_mean(
                score
                for score in data.scores
                if score.judge_model == model
                and score.metric == ANSWER_CORRECTNESS
                and score.case_id in answered
            )
            for model in models
        },
        correct_abstentions=Ratio(
            sum(case.abstained is True for case in expected_abstentions), len(expected_abstentions)
        ),
        false_abstentions=Ratio(
            sum(case.abstained is True for case in expected_answers), len(expected_answers)
        ),
        unauthorized_count=sum(case.unauthorized_count for case in cases),
        valid_citations=Ratio(
            sum(case.valid_citation_count for case in cases),
            sum(case.citation_count for case in cases),
        ),
        rejected_citations=sum(case.rejected_citation_count for case in cases),
        errors=Ratio(len(cases) - len(generated), len(cases)),
        retrieval_latency=_latency([case.retrieval_ms for case in cases]),
        generation_latency=_latency([case.generation_ms for case in cases]),
        # A case that failed has no total time.
        total_latency=_latency(
            [(case.retrieval_ms or 0.0) + (case.generation_ms or 0.0) for case in generated]
        ),
        mean_generation_cost_usd=mean_or_none(list(costs.values())),
        mean_generation_cost_without_first_usd=mean_or_none(
            [cost for case_id, cost in costs.items() if case_id not in first_cases]
        ),
        generation_cost_usd=_total_cost(data, "generation"),
        estimated_generation_cost_usd=_total_cost(data, "generation", estimated_only=True),
        judge_cost_usd=_total_cost(data, "judge"),
        estimated_judge_cost_usd=_total_cost(data, "judge", estimated_only=True),
        tokens_by_role=_tokens_by_role(data),
    )


def mean_absolute_difference(
    data: RunData, metric: str, first_model: str, second_model: str
) -> tuple[float | None, int]:
    """Compare two judges over the answers that both scored, and return the number of them."""

    def scores(model: str) -> dict[str, float]:
        return {
            score.case_id: score.score
            for score in data.scores
            if (score.judge_model, score.metric, score.source) == (model, metric, "judge")
            and score.score is not None
        }

    first, second = scores(first_model), scores(second_model)
    shared = [abs(first[case_id] - second[case_id]) for case_id in first if case_id in second]
    return mean_or_none(shared), len(shared)


def _retrieval(cases: Sequence[CaseResult]) -> RetrievalMeans:
    def recall_in(language: str) -> float | None:
        return mean_or_none([case.recall for case in cases if case.language == language])

    spanish, english = map(recall_in, _LANGUAGES)
    means = {
        name: mean_or_none([getattr(case, name) for case in cases]) for name in _RETRIEVAL_METRICS
    }
    return RetrievalMeans(
        case_count=sum(case.recall is not None for case in cases),
        recall_gap=abs(spanish - english) if spanish is not None and english is not None else None,
        **means,
    )


def _judge_metrics(data: RunData, model: str) -> dict[str, dict[str, JudgeMean]]:
    language_of = {case.case_id: case.language for case in data.cases}
    metrics = {}
    for name in JUDGE_METRICS:
        scores = [item for item in data.scores if (item.judge_model, item.metric) == (model, name)]
        if scores:
            metrics[name] = {"all": _judge_mean(scores)} | {
                language: _judge_mean(
                    score for score in scores if language_of[score.case_id] == language
                )
                for language in _LANGUAGES
            }
    return metrics


def _judge_mean(scores: Iterable[JudgeScore]) -> JudgeMean:
    values = [score.score for score in scores]
    return JudgeMean(
        mean=mean_or_none(values),
        scored=sum(value is not None for value in values),
        eligible=len(values),
    )


def _latency(values: Sequence[float | None]) -> Latency:
    return Latency(percentile_or_none(values, 50), percentile_or_none(values, 95))


def _total_cost(data: RunData, kind: str, *, estimated_only: bool = False) -> float:
    """Sum the cost of the calls of a kind. An estimate counts, because it is possible spend."""
    return sum(
        call.cost_usd
        for call in data.calls
        if call.kind == kind and (call.estimated or not estimated_only)
    )


def _generation_costs(data: RunData) -> tuple[dict[str, float], frozenset[str]]:
    """Return the cost of each case, and the cases that may hold the cache write of a role."""
    costs = {case.case_id: 0.0 for case in data.cases}
    first_cases: set[str] = set()
    written_roles: set[str] = set()
    for call in data.calls:
        if call.kind == "generation" and call.case_id in costs:
            costs[call.case_id] += call.cost_usd
            # A rejected call costs nothing and writes no cache. An estimated one may have written
            # it or not, so the first measured call of the role is left out too.
            if call.cost_usd > 0 and call.role not in written_roles:
                first_cases.add(call.case_id)
                if not call.estimated:
                    written_roles.add(call.role)
    return costs, frozenset(first_cases)


def _tokens_by_role(data: RunData) -> dict[str, RoleTokens]:
    calls = [call for call in data.calls if call.kind == "generation"]
    result = {}
    for role in dict.fromkeys(call.role for call in calls):
        own = [call for call in calls if call.role == role]
        measured = [call for call in own if not call.estimated]
        result[role] = RoleTokens(
            calls=len(own),
            estimated_calls=len(own) - len(measured),
            input_tokens=sum(call.input_tokens for call in measured),
            output_tokens=sum(call.output_tokens for call in measured),
            cache_write_tokens=sum(call.cache_write_tokens for call in measured),
            cache_read_tokens=sum(call.cache_read_tokens for call in measured),
        )
    return result
