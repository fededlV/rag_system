"""The evaluated systems over fakes (S3.1, S6.1, S1.5)."""

from pathlib import Path
from typing import Any

import httpx
import pytest

from rag_system.domain.errors import GenerationError
from rag_system.domain.models import Role
from rag_system.evaluation.baseline import FullCorpusBaseline
from rag_system.evaluation.run_budget import RunBudget, RunReservations
from rag_system.evaluation.systems import BaselineSystem, RagSystem
from rag_system.observability.store import EvaluationStore
from rag_system.retrieval.hybrid import HybridRetriever
from tests.fakes import FakeEmbedder, FakeLLMClient, MemoryStore, make_chunk
from tests.unit.test_anthropic_transport import make_transport
from tests.unit.test_baseline import FakeApi
from tests.unit.test_eval_guard import make_case
from tests.unit.test_evaluation_store import IDENTITY

CASE = make_case("one")


def test_rag_system_retrieves_once_and_answers_from_that_result() -> None:
    chunks = (make_chunk("products/b.md"), make_chunk("products/a.md", text="Basic: $1,000"))
    vectors, embedder, llm = MemoryStore(), FakeEmbedder(), FakeLLMClient()
    vectors.prepare()
    vectors.add(chunks, embedder.embed_passages([chunk.indexed_text for chunk in chunks]))
    system = RagSystem(
        retriever=HybridRetriever(embedder, vectors, mode="dense"),
        llm=llm,
        top_k=5,
        min_score=0.0,
        reranker_min_score=0.0,
        budget_limit_usd=5.0,
    )

    context = system.supply(CASE)
    assert llm.calls == []
    answer = system.answer(CASE, context)

    assert vectors.search_roles == [Role.VIEWER]
    assert llm.calls == [(CASE.question, context.chunks, None)]
    assert len(context.chunks) == 2
    assert context.retrieval_ms == answer.retrieval_ms


def make_baseline_system(
    tmp_path: Path, api: Any
) -> tuple[BaselineSystem, RunBudget, EvaluationStore]:
    store = EvaluationStore(tmp_path / "eval.sqlite3")
    store.create_run("run", IDENTITY, git_commit=None, git_dirty=False)
    budget = RunBudget(store, "run", 1.0)
    budget.begin_case(CASE.id, CASE.role)
    baseline = FullCorpusBaseline(
        transport=make_transport(tmp_path, api, reservations=RunReservations(budget, "generation")),
        documents=(
            make_chunk("company/a.md", text="# About\n\nFounded in 2015."),
            make_chunk("employees/c.md", access_level="hr_confidential"),
        ),
        model="claude-haiku-5-5",
        prompt_version="v1",
        max_output_tokens=100,
        max_cost_per_call_usd=0.1,
        budget_limit_usd=5.0,
    )
    return BaselineSystem(baseline, dict.fromkeys(Role, 50)), budget, store


def test_baseline_system_supplies_the_permitted_documents(tmp_path: Path) -> None:
    api = FakeApi()
    system, _, store = make_baseline_system(tmp_path, api)

    context = system.supply(CASE)
    assert api.bodies == []
    answer = system.answer(CASE, context)

    assert [chunk.doc_id for chunk in context.chunks] == ["company/a.md"]
    assert (context.retrieval, context.retrieval_ms) == (None, None)
    assert answer.citations[0].chunk_id == context.chunks[0].chunk_id
    (call,) = store.paid_calls("run")
    assert (call.case_id, call.role, call.kind) == ("one", "viewer", "generation")
    assert call.cost_usd == answer.cost_usd > 0


def test_failed_request_keeps_its_estimate_in_the_run(tmp_path: Path) -> None:
    system, budget, _ = make_baseline_system(tmp_path, lambda request: httpx.Response(502))

    with pytest.raises(GenerationError):
        system.answer(CASE, system.supply(CASE))

    assert budget.spent() > 0
