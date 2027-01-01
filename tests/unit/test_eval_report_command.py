"""`rag eval-report`: files, exit codes, and growth projection (S7.1 to S7.4)."""

import dataclasses
import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from rag_system.cli import main as cli_main
from rag_system.evaluation.projection import project_growth
from rag_system.observability.store import CaseResult, EvaluationStore, JudgeScore, RunIdentity
from rag_system.resilience.pricing import load_pricing
from tests.unit.test_eval_aggregates import CASES, SCORES
from tests.unit.test_eval_comparison import BASELINE, FINAL
from tests.unit.test_evaluation_store import IDENTITY

ROOT = Path(__file__).resolve().parents[2]
PRICING = ROOT / "configs/pricing.yaml"
REPORTS = Path("evals/reports")
MAIN = ("--rag", "rag", "--baseline", "baseline")


@pytest.fixture(autouse=True)
def pricing(workdir: Path) -> None:
    shutil.copy(PRICING, "configs/pricing.yaml")


def report(*options: str) -> Result:
    return CliRunner().invoke(cli_main.app, ["eval-report", *options])


def add_run(
    run_id: str,
    identity: RunIdentity,
    cases: tuple[CaseResult, ...] = CASES,
    judges: tuple[str, ...] = ("claude-haiku-5-5",),
) -> None:
    store = EvaluationStore(".rag/eval.sqlite3")
    store.create_run(run_id, identity, git_commit="abc", git_dirty=False)
    names = dict(zip(("haiku", "sonnet"), judges, strict=False))
    for position, case in enumerate(cases):
        scores = [
            dataclasses.replace(score, judge_model=names[score.judge_model])
            for score in SCORES
            if score.case_id == case.case_id
            and score.judge_model in names
            and (identity.system == "rag" or score.metric != "faithfulness")
        ]
        store.save_case(run_id, dataclasses.replace(case, position=position), scores)
        call = store.reserve_call(
            run_id, kind="generation", model="m", case_id=case.case_id, role=case.role, cost_usd=0.1
        )
        assert call > 0
    store.set_status(run_id, "completed")


def add_main_pair(**changes: Any) -> None:
    prefix = '{"viewer": 60000, "admin": 100000}'
    add_run("rag", dataclasses.replace(IDENTITY, **changes))
    add_run("baseline", dataclasses.replace(BASELINE, role_prefix_tokens=prefix, **changes))


def test_two_executions_write_identical_files() -> None:
    add_main_pair()

    first = report(*MAIN)
    before = {path.name: path.read_bytes() for path in REPORTS.iterdir()}
    second = report(*MAIN)

    assert (first.exit_code, second.exit_code) == (0, 0), first.stderr
    assert sorted(before) == ["rag.json", "rag.md"]
    assert {path.name: path.read_bytes() for path in REPORTS.iterdir()} == before
    assert first.stdout.split() == ["evals/reports/rag.json", "evals/reports/rag.md"]


def test_report_holds_every_section() -> None:
    add_main_pair()
    assert report(*MAIN).exit_code == 0

    content = json.loads((REPORTS / "rag.json").read_text(encoding="utf-8"))
    text = (REPORTS / "rag.md").read_text(encoding="utf-8")

    assert content["runs"]["rag"]["identity"]["dataset_sha256"] == IDENTITY.dataset_sha256
    assert content["metrics"]["rag"]["retrieval"]["recall"] == 0.625
    assert content["metrics"]["baseline"]["retrieval"] is None
    assert {row["better"] for row in content["comparison"]} >= {"tie", "INCOMPLETE"}
    assert content["judge_agreement"] == []
    assert "| rag | claude-haiku-5-5 | faithfulness | 0.8 (2/2) |" in text
    assert "| rag | claude-haiku-5-5 | answer_correctness | 0.5 (2/3) INCOMPLETE |" in text
    assert "| baseline | claude-haiku-5-5 | faithfulness | n/a (not measured) |" in text
    assert "projection, not measured" in text
    tokens = content["metrics"]["rag"]["tokens_by_role"]["viewer"]
    # The calls were reserved and never settled, so all of them are estimates.
    assert (tokens["calls"], tokens["estimated_calls"], tokens["output_tokens"]) == (3, 3, 0)
    assert "| Run | Role | Calls | Estimated calls | Input |" in text
    assert "| rag | viewer | 3 | 3 | 0 | 0 | 0 | 0 |" in text
    assert "| Generation cost (USD) | Of which estimated (USD) | Judge cost (USD) |" in text
    # Six cases, with one reserved call of 0.1 each.
    assert content["metrics"]["rag"]["estimated_generation_cost_usd"] == pytest.approx(0.6)
    assert content["metrics"]["rag"]["estimated_judge_cost_usd"] == 0
    assert "no overall winner" in text
    for limit in (
        "6 cases",
        "statistical significance",
        "DeepEval version: 4.3.7",
        "favor its own",
    ):
        assert limit in text


def test_final_pair_adds_the_agreement_of_the_judges() -> None:
    judges = ("claude-haiku-5-5", "claude-sonnet-5-6")
    add_main_pair()
    add_run("final-rag", dataclasses.replace(IDENTITY, **FINAL), CASES[:3], judges)
    add_run("final-baseline", dataclasses.replace(BASELINE, **FINAL), CASES[:3], judges)

    result = report(*MAIN, "--final-rag", "final-rag", "--final-baseline", "final-baseline")

    assert result.exit_code == 0, result.stderr
    content = json.loads((REPORTS / "rag.json").read_text(encoding="utf-8"))
    assert content["judge_agreement"] == [
        {
            "run": name,
            "metric": "answer_correctness",
            "mean_absolute_difference": 0.4,
            "count": 1,
        }
        for name in ("final_rag", "final_baseline")
    ]
    assert "## Agreement between judges" in (REPORTS / "rag.md").read_text(encoding="utf-8")


def test_blocking_threshold_exits_1_after_the_files_are_written() -> None:
    bad = (dataclasses.replace(CASES[0], valid_citation_count=1), *CASES[1:])
    add_run("rag", IDENTITY, bad)
    add_run("baseline", BASELINE)

    result = report(*MAIN)

    assert result.exit_code == 1
    assert "blocking threshold" in result.stderr
    assert (REPORTS / "rag.md").exists()


def test_missed_goal_does_not_change_the_exit_code() -> None:
    add_main_pair()

    assert report(*MAIN).exit_code == 0
    content = json.loads((REPORTS / "rag.json").read_text(encoding="utf-8"))
    results = {item["name"]: item["result"] for item in content["thresholds"]}
    assert (results["recall_at_5"], results["citation_validity"]) == ("MISS", "PASS")


def test_missing_or_incomparable_runs_exit_2_and_write_nothing() -> None:
    result = report(*MAIN)
    assert (result.exit_code, "no stored runs" in result.stderr) == (2, True)
    assert not Path(".rag").exists()

    add_main_pair()
    assert report("--rag", "rag", "--baseline", "other").exit_code == 2
    assert report(*MAIN, "--final-rag", "rag").exit_code == 2
    assert report("--rag", "rag").exit_code == 2
    assert not REPORTS.exists()


def test_unusable_files_exit_with_the_documented_codes() -> None:
    add_main_pair()
    REPORTS.parent.mkdir()
    REPORTS.write_text("a file", encoding="utf-8")
    assert report(*MAIN).exit_code == 1

    Path(".rag/eval.sqlite3").write_bytes(b"not a database, and longer than its header" * 20)
    assert report(*MAIN).exit_code == 1

    Path("configs/pricing.yaml").write_text("[]", encoding="utf-8")
    assert report(*MAIN).exit_code == 2


def test_projection_uses_the_price_tier_of_each_size_and_the_context_limit() -> None:
    rows = project_growth(
        {"admin": 100_000}, model="claude-haiku-5-5", pricing=load_pricing(PRICING)
    )

    assert [(row.factor, row.tokens) for row in rows] == [
        (1, 100_000),
        (2, 200_000),
        (5, 500_000),
        (10, 1_000_000),
    ]
    # 100,000 tokens is the last size of the first tier. The next one costs five times more.
    assert [row.cache_read_usd for row in rows] == pytest.approx([0.001, 0.01, 0.025, 0.05])
    assert [row.cache_write_usd for row in rows] == pytest.approx([0.0125, 0.125, 0.3125, 0.625])

    over = project_growth(
        {"admin": 100_001}, model="claude-haiku-5-5", pricing=load_pricing(PRICING)
    )[-1]
    assert (over.tokens, over.cache_read_usd, over.cache_write_usd) == (1_000_010, None, None)


def test_prompt_over_the_context_is_named_in_the_report() -> None:
    add_run("rag", IDENTITY)
    add_run("baseline", dataclasses.replace(BASELINE, role_prefix_tokens='{"admin": 100001}'))

    assert report(*MAIN).exit_code == 0

    text = (REPORTS / "rag.md").read_text(encoding="utf-8")
    assert "| admin | 10x | 1000010 | exceeds context | exceeds context |" in text
    assert "| admin | 1x | 100001 | 0.005 |" in text


def test_judge_scores_of_other_runs_are_not_mixed() -> None:
    add_main_pair()
    store = EvaluationStore(".rag/eval.sqlite3")
    store.create_run("noise", IDENTITY, git_commit=None, git_dirty=False)
    store.save_case("noise", CASES[0], [JudgeScore("a", "claude-haiku-5-5", "faithfulness", 0.0)])

    assert report(*MAIN).exit_code == 0
    content = json.loads((REPORTS / "rag.json").read_text(encoding="utf-8"))
    judged = content["metrics"]["rag"]["judges"]["claude-haiku-5-5"]
    assert judged["faithfulness"]["all"]["mean"] == 0.8
