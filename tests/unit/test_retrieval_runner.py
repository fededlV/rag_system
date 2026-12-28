"""Dense retrieval evaluation runner and RBAC leak detection (S8.3)."""

import pytest

from rag_system.domain.models import Chunk, Role, ScoredChunk
from rag_system.domain.ports import Vector
from rag_system.evaluation.dataset import Case, DatasetError, Evidence
from rag_system.evaluation.retrieval_runner import evaluate_dense_retrieval
from tests.fakes import FakeEmbedder, MemoryStore, make_chunk


def _case(
    case_id: str,
    *,
    split: str = "calibration",
    language: str = "en",
    role: Role = Role.VIEWER,
    category: str = "single_doc",
    doc_id: str = "products/Carllm.md",
) -> Case:
    is_abstain = category in ("rbac_denied", "no_answer")
    return Case(
        id=case_id,
        pair_id=case_id.removesuffix("-es").removesuffix("-en"),
        language=language,  # type: ignore[arg-type]
        question=f"Question {case_id}?",
        role=role,
        category=category,  # type: ignore[arg-type]
        split=split,  # type: ignore[arg-type]
        expected_behavior="abstain" if is_abstain else "answer",
        expected_answer=None if is_abstain else "Expected.",
        evidence=() if category == "no_answer" else (Evidence(doc_id=doc_id, quote="quote"),),
        as_of_date=None,
        note="not in corpus" if category == "no_answer" else None,
    )


def test_evaluates_calibration_and_report_separately_with_zero_rbac_leaks() -> None:
    store = MemoryStore()
    store.prepare()
    emb = FakeEmbedder()
    pub = make_chunk("products/Carllm.md", text="Carllm pricing", access_level="public")
    hr = make_chunk("employees/alex.md", text="Alex salary", access_level="hr_confidential")
    store.add([pub, hr], emb.embed_passages([pub.indexed_text, hr.indexed_text]))

    cases = [
        _case("cal-1-en", split="calibration", language="en", doc_id="products/Carllm.md"),
        _case("cal-1-es", split="calibration", language="es", doc_id="products/Carllm.md"),
        _case(
            "cal-rbac-en",
            split="calibration",
            category="rbac_denied",
            role=Role.VIEWER,
            doc_id="employees/alex.md",
        ),
        _case("rep-1-en", split="report", language="en", doc_id="products/Carllm.md"),
    ]
    reports = evaluate_dense_retrieval(cases, embedder=emb, store=store, k=5, split="all")

    assert [r.split for r in reports] == ["calibration", "report"]
    cal, rep = reports
    assert cal.evaluation.overall.recall == 1.0
    assert cal.rbac_leaks == 0
    assert cal.chunks_checked > 0
    assert rep.evaluation.overall.count == 1
    assert rep.rbac_leaks == 0


def test_detects_disallowed_access_level_on_any_case_and_gold_leak_on_rbac_denied() -> None:
    class _LeakyStore(MemoryStore):
        def __init__(self, leak: Chunk) -> None:
            super().__init__()
            self._leak = leak

        def search(self, query: Vector | str, role: Role, limit: int) -> list[ScoredChunk]:
            return [ScoredChunk(chunk=self._leak, score=0.95)]

    hr_chunk = make_chunk("employees/alex.md", text="Salary", access_level="hr_confidential")
    cases = [
        _case("cal-1-en", split="calibration", role=Role.VIEWER, doc_id="products/Carllm.md"),
        _case(
            "cal-rbac-en",
            split="calibration",
            role=Role.VIEWER,
            category="rbac_denied",
            doc_id="employees/alex.md",
        ),
    ]
    [report] = evaluate_dense_retrieval(
        cases, embedder=FakeEmbedder(), store=_LeakyStore(hr_chunk), k=5, split="calibration"
    )
    assert report.rbac_leaks == 2


def test_split_without_answer_cases_raises_dataset_error() -> None:
    store = MemoryStore()
    store.prepare()
    cases = [
        _case(
            "cal-rbac-en",
            split="calibration",
            category="rbac_denied",
            role=Role.VIEWER,
            doc_id="employees/alex.md",
        )
    ]
    with pytest.raises(DatasetError, match="calibration"):
        evaluate_dense_retrieval(
            cases, embedder=FakeEmbedder(), store=store, k=5, split="calibration"
        )
