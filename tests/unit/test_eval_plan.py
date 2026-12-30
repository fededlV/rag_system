"""Calls, upper cost, and identity of an evaluation run (S5.3, S6.1)."""

import dataclasses
import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from rag_system.config import Settings, load_settings
from rag_system.domain.models import Role
from rag_system.evaluation.plan import (
    JudgeOption,
    RunPlan,
    SystemName,
    build_identity,
    estimate_run,
)
from rag_system.resilience.pricing import load_pricing
from tests.unit.conftest import YAML, write_yaml
from tests.unit.test_eval_guard import make_case

ROOT = Path(__file__).resolve().parents[2]
CASES = (
    make_case("one"),
    make_case("two"),
    make_case("three", category="no_answer", evidence=[], note="n"),
)


@pytest.fixture
def settings(workdir: Path) -> Settings:
    write_yaml(workdir, YAML)
    shutil.copy(ROOT / "configs/pricing.yaml", workdir / "configs/pricing.yaml")
    (workdir / "knowledge-base/products").mkdir(parents=True)
    (workdir / "knowledge-base/products/a.md").write_text("# A\n\nText.\n", encoding="utf-8")
    (workdir / "dataset.jsonl").write_text("{}", encoding="utf-8")
    return load_settings()


def make_plan(system: SystemName, judge: JudgeOption) -> RunPlan:
    return RunPlan(system=system, split="report", selection="all", judge=judge, cases=CASES)


@pytest.mark.parametrize(
    ("system", "judge", "judge_calls", "cost"),
    [
        # 3 generations with 8,000 input and 1,024 output tokens of Haiku.
        ("rag", "none", 0, 3 * (8_000 * 0.1 + 1_024 * 0.5)),
        # 2 answer cases with 6 calls of 10,000 input and 4,096 output tokens.
        ("rag", "routine", 12, 3 * (8_000 * 0.1 + 1_024 * 0.5) + 12 * (1_000 + 4_096 * 0.5)),
        # 130,000 tokens are in the long-context tier, five times more expensive.
        ("baseline", "none", 0, 3 * (130_000 * 0.625 + 1_024 * 2.5)),
        # 3 routine calls and 1 Sonnet call for each answer case.
        (
            "baseline",
            "final",
            8,
            3 * (130_000 * 0.625 + 1_024 * 2.5)
            + 6 * (1_000 + 4_096 * 0.5)
            + 2 * (10_000 * 2 + 4_096 * 10),
        ),
    ],
)
def test_estimate_matches_a_hand_calculation(
    settings: Settings, system: SystemName, judge: JudgeOption, judge_calls: int, cost: float
) -> None:
    estimate = estimate_run(
        make_plan(system, judge), settings, load_pricing(settings.budget.pricing_file)
    )

    assert (estimate.generation_calls, estimate.judge_calls) == (3, judge_calls)
    assert estimate.cost_usd == pytest.approx(cost / 1e6)


def test_identity_describes_each_system(settings: Settings) -> None:
    dataset = Path("dataset.jsonl")
    rag = build_identity(
        make_plan("rag", "final"), settings, dataset=dataset, index_state_hash="hash"
    )
    baseline = build_identity(
        make_plan("baseline", "none"),
        settings,
        dataset=dataset,
        prefix_tokens=dict.fromkeys(Role, 7),
    )

    assert (rag.routine_judge_model, rag.final_judge_model) == (
        "claude-haiku-5-5",
        "claude-sonnet-5-6",
    )
    assert (rag.index_state_hash, rag.role_prefix_tokens) == ("hash", None)
    assert rag.retrieval_settings is not None
    assert json.loads(rag.retrieval_settings)["top_k"] == settings.retrieval.top_k
    assert (baseline.index_state_hash, baseline.retrieval_settings) == (None, None)
    assert json.loads(baseline.role_prefix_tokens or "") == {
        "viewer": 7,
        "sales": 7,
        "hr": 7,
        "admin": 7,
    }
    assert (baseline.routine_judge_model, baseline.deepeval_version) == (None, None)


@pytest.mark.parametrize(
    ("change", "field"),
    [
        (lambda: Path("dataset.jsonl").write_text("{ }"), "dataset_sha256"),
        (lambda: Path("knowledge-base/products/a.md").write_text("# A\n\nNew.\n"), "corpus_sha256"),
        (lambda: Path("configs/pricing.yaml").open("a").write("#\n"), "pricing_sha256"),
    ],
)
def test_changed_file_changes_the_identity(settings: Settings, change: Any, field: str) -> None:
    plan = make_plan("rag", "none")
    before = build_identity(plan, settings, dataset=Path("dataset.jsonl"))

    change()

    after = build_identity(plan, settings, dataset=Path("dataset.jsonl"))
    assert before.differences(after) == (field,)


def test_reranker_settings_count_only_when_it_is_enabled(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = make_plan("rag", "none")
    before = build_identity(plan, settings, dataset=Path("dataset.jsonl"))

    monkeypatch.setenv("RAG_RETRIEVAL__RERANKER__CANDIDATES", "7")
    changed = load_settings()
    same = build_identity(plan, changed, dataset=Path("dataset.jsonl"))
    monkeypatch.setenv("RAG_RETRIEVAL__RERANKER__ENABLED", "true")
    enabled = build_identity(plan, load_settings(), dataset=Path("dataset.jsonl"))
    # After this time, the reranker is skipped and the order of the chunks is another one.
    monkeypatch.setenv("RAG_RETRIEVAL__RERANKER__TIMEOUT_SECONDS", "9.5")
    slower = build_identity(plan, load_settings(), dataset=Path("dataset.jsonl"))

    assert before.differences(same) == ()
    assert before.differences(enabled) == ("retrieval_settings",)
    assert enabled.differences(slower) == ("retrieval_settings",)
    assert dataclasses.asdict(before)["system"] == "rag"
