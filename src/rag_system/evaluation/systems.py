"""The two systems that an evaluation compares, behind one interface."""

from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol

from rag_system.domain.models import AnswerResult, Chunk, RetrievalResult, Role
from rag_system.domain.ports import LLMClient
from rag_system.evaluation.baseline import FullCorpusBaseline
from rag_system.evaluation.dataset import Case
from rag_system.generation.service import answer_from_retrieval
from rag_system.retrieval.hybrid import HybridRetriever
from rag_system.security.guardrails import validate_query


@dataclass(frozen=True)
class SuppliedContext:
    """The chunks that the model would receive for one case."""

    chunks: tuple[Chunk, ...]
    retrieval: RetrievalResult | None = None
    retrieval_ms: float | None = None


class EvaluatedSystem(Protocol):
    """A system under evaluation. `supply` sends no paid request."""

    @property
    def name(self) -> str: ...

    def supply(self, case: Case) -> SuppliedContext: ...

    def answer(self, case: Case, context: SuppliedContext) -> AnswerResult: ...


class RagSystem:
    """The pipeline of `rag ask`, without the response cache."""

    name = "rag"

    def __init__(
        self,
        *,
        retriever: HybridRetriever,
        llm: LLMClient,
        top_k: int,
        min_score: float,
        reranker_min_score: float,
        budget_limit_usd: float,
    ) -> None:
        self._retriever = retriever
        self._llm = llm
        self._top_k = top_k
        self._min_score = min_score
        self._reranker_min_score = reranker_min_score
        self._budget_limit_usd = budget_limit_usd

    def supply(self, case: Case) -> SuppliedContext:
        start = time.perf_counter()
        retrieval = self._retriever.retrieve(
            validate_query(case.question), case.role, top_k=self._top_k
        )
        return SuppliedContext(
            chunks=tuple(hit.chunk for hit in retrieval.hits),
            retrieval=retrieval,
            retrieval_ms=(time.perf_counter() - start) * 1000.0,
        )

    def answer(self, case: Case, context: SuppliedContext) -> AnswerResult:
        assert context.retrieval is not None and context.retrieval_ms is not None
        return answer_from_retrieval(
            validate_query(case.question),
            case.role,
            context.retrieval,
            retrieval_ms=context.retrieval_ms,
            llm=self._llm,
            min_score=self._min_score,
            reranker_min_score=self._reranker_min_score,
            # The runner reads the spend from the ledger and the store instead.
            budget_spent_usd=0.0,
            budget_limit_usd=self._budget_limit_usd,
            as_of_date=case.as_of_date,
        )


class BaselineSystem:
    """The whole permitted corpus in the prompt."""

    name = "baseline"

    def __init__(self, baseline: FullCorpusBaseline, prefix_tokens: Mapping[Role, int]) -> None:
        self._baseline = baseline
        self._prefix_tokens = prefix_tokens

    def supply(self, case: Case) -> SuppliedContext:
        return SuppliedContext(self._baseline.documents(case.role))

    def answer(self, case: Case, context: SuppliedContext) -> AnswerResult:
        return self._baseline.answer(
            case.question,
            case.role,
            prefix_tokens=self._prefix_tokens,
            as_of_date=case.as_of_date,
        )
