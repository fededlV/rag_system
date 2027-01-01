"""Builds the system that `rag eval` measures, with the clients that can spend money."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from pathlib import Path

from rag_system.config import Settings
from rag_system.domain.ports import LLMClient
from rag_system.evaluation.baseline import FullCorpusBaseline, load_documents
from rag_system.evaluation.judge import AnthropicJudge
from rag_system.evaluation.plan import RunPlan, build_identity
from rag_system.evaluation.run_budget import RunBudget, RunReservations
from rag_system.evaluation.systems import BaselineSystem, EvaluatedSystem, RagSystem
from rag_system.generation.anthropic_transport import AnthropicTransport
from rag_system.observability.store import CallKind, RunIdentity
from rag_system.resilience.cost_guard import CostGuard
from rag_system.resilience.pricing import PricingTable
from rag_system.retrieval.hybrid import HybridRetriever

DATASET = Path("evals/dataset.jsonl")


@dataclass(frozen=True)
class Clients:
    """Factories of the adapters, which the command line also uses for `rag ask`."""

    cost_guard: Callable[[Settings, PricingTable], CostGuard]
    retriever: Callable[[Settings], AbstractContextManager[tuple[HybridRetriever, str]]]
    llm: Callable[..., LLMClient]
    transport: Callable[..., AnthropicTransport]


class PaidClients:
    """Builds the clients of one run, which share its ledger, its cap, and its key."""

    def __init__(
        self,
        settings: Settings,
        clients: Clients,
        api_key: str,
        guard: CostGuard,
        budget: RunBudget,
    ) -> None:
        self._settings = settings
        self._clients = clients
        self._api_key = api_key
        self._guard = guard
        self._budget = budget

    def llm(self) -> LLMClient:
        return self._clients.llm(
            settings=self._settings,
            api_key=self._api_key,
            cost_guard=self._guard,
            reservations=RunReservations(self._budget, "generation"),
        )

    def transport(self, kind: CallKind) -> AnthropicTransport:
        return self._clients.transport(
            settings=self._settings,
            api_key=self._api_key,
            cost_guard=self._guard,
            reservations=RunReservations(self._budget, kind),
        )

    def judge(self, model: str) -> AnthropicJudge:
        evaluation = self._settings.evaluation
        return AnthropicJudge(
            transport=self.transport("judge"),
            model=model,
            max_output_tokens=evaluation.judge_max_output_tokens,
            effort=evaluation.judge_effort,
            max_cost_per_call_usd=evaluation.max_cost_per_call_usd,
        )


@contextmanager
def open_system(
    plan: RunPlan, settings: Settings, clients: Clients, paid: PaidClients
) -> Iterator[tuple[EvaluatedSystem, RunIdentity]]:
    """Check the index or the corpus, and return the system with the identity of the run."""
    if plan.system == "rag":
        with clients.retriever(settings) as (retriever, index_state_hash):
            identity = build_identity(
                plan, settings, dataset=DATASET, index_state_hash=index_state_hash
            )
            yield (
                RagSystem(
                    retriever=retriever,
                    llm=paid.llm(),
                    top_k=settings.retrieval.top_k,
                    min_score=settings.retrieval.dense_min_score(settings.embedding.model),
                    reranker_min_score=settings.retrieval.reranker.min_score,
                    budget_limit_usd=settings.budget.max_budget_usd,
                ),
                identity,
            )
        return
    baseline = FullCorpusBaseline(
        transport=paid.transport("generation"),
        documents=load_documents(settings.corpus_dir),
        model=settings.generation.model,
        prompt_version=settings.generation.prompt_version,
        max_output_tokens=settings.generation.max_output_tokens,
        max_cost_per_call_usd=settings.evaluation.max_cost_per_call_usd,
        budget_limit_usd=settings.budget.max_budget_usd,
    )
    prefix_tokens = baseline.count_prefixes()
    yield (
        BaselineSystem(baseline, prefix_tokens),
        build_identity(plan, settings, dataset=DATASET, prefix_tokens=prefix_tokens),
    )
