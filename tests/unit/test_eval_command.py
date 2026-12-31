"""`rag eval`: options, order of the checks, exit codes, and resume (S1.3, S5.4, S6.1, S6.2)."""

import dataclasses
import json
import shutil
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner, Result

from rag_system.cli import main as cli_main
from rag_system.evaluation import judge as judge_module
from rag_system.observability.store import EvaluationStore, StoredRun
from rag_system.retrieval import qdrant_store
from tests.fake_anthropic import FakeAnthropic
from tests.fakes import FakeEmbedder, FakeTokenizer, MemoryStore, make_chunk
from tests.unit.test_eval_guard import make_case

ROOT = Path(__file__).resolve().parents[2]
STORE = Path(".rag/eval.sqlite3")
CASES = (
    make_case("one", split="calibration"),
    make_case("two", split="calibration", role="hr", language="en", question="What is it?"),
    make_case("three", split="calibration", category="no_answer", evidence=[], note="n"),
)
CHUNK = make_chunk("products/a.md", text="Basic: $1,000")


class _Client:
    def close(self) -> None:
        return


@pytest.fixture
def api(workdir: Path, monkeypatch: pytest.MonkeyPatch) -> FakeAnthropic:
    """A project with three cases, two documents, one indexed chunk, and a fake API."""
    fake = FakeAnthropic()

    def handle(self: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        status, body = fake.respond(request.url.path, request.read())
        return httpx.Response(status, json=body)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.setenv("RAG_RETRIEVAL__MIN_SCORE", "0.0")
    monkeypatch.setenv("RAG_RESILIENCE__RETRY__MAX_ATTEMPTS", "1")
    shutil.copy(ROOT / "configs/pricing.yaml", "configs/pricing.yaml")
    Path("evals").mkdir()
    write_cases()
    for name, text in {
        "products/a.md": "# Carllm\n\nBasic: $1,000\n",
        "employees/b.md": "# Person\n\nEarns $9.\n",
    }.items():
        path = Path("knowledge-base", name)
        path.parent.mkdir(parents=True)
        path.write_text(text, encoding="utf-8")

    store, embedder = MemoryStore(), FakeEmbedder()
    store.prepare()
    store.add([CHUNK], embedder.embed_passages([CHUNK.indexed_text]))
    monkeypatch.setattr(cli_main, "_create_encoder", lambda *_: (FakeTokenizer(), embedder))
    monkeypatch.setattr(qdrant_store, "create_client", lambda _: _Client())
    monkeypatch.setattr(cli_main, "QdrantStore", lambda *_, **__: store)
    return fake


def write_cases(*cases: Any) -> None:
    lines = [case.model_dump_json() for case in cases or CASES]
    Path("evals/dataset.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")


def run_eval(*options: str) -> Result:
    return CliRunner().invoke(cli_main.app, ["eval", *options])


def paid(*options: str) -> Result:
    return run_eval(*options, "--confirm-paid", "--json")


def stored(result: Result) -> StoredRun:
    run = EvaluationStore(STORE).get_run(json.loads(result.stdout)["run_id"])
    assert run is not None
    return run


@pytest.mark.parametrize(("system", "judge_calls"), [("rag", 12), ("baseline", 6)])
def test_plan_sends_nothing_and_writes_nothing(
    api: FakeAnthropic, system: str, judge_calls: int
) -> None:
    result = run_eval("--system", system, "--json")

    assert result.exit_code == 2
    plan = json.loads(result.stdout)
    assert (plan["case_count"], plan["max_generation_calls"]) == (3, 3)
    assert plan["max_judge_calls"] == judge_calls
    assert plan["upper_cost_estimate_usd"] > 0
    assert (plan["max_run_cost_usd"], plan["budget_remaining_usd"]) == (1.0, 5.0)
    assert "not a token count" in plan["estimate_source"]
    assert "--confirm-paid" in result.stderr
    assert api.paths == []
    assert not Path(".rag").exists()
    assert "max_run_cost_usd=1.0" in run_eval("--system", system).stdout


@pytest.mark.parametrize("system", ["rag", "baseline"])
def test_confirmed_run_completes(api: FakeAnthropic, system: str) -> None:
    result = paid("--system", system)

    # The fake answers the question without an answer, which is a measurement and not an error.
    assert result.exit_code == 0, result.stderr
    summary = json.loads(result.stdout)
    assert (summary["status"], summary["case_count"]) == ("completed", 3)
    assert summary["spent_usd"] > 0
    assert len(api.generations) == 3
    assert len(api.judgements) == (12 if system == "rag" else 6)
    counts = [path for path in api.paths if path.endswith("count_tokens")]
    assert len(counts) == (0 if system == "rag" else 4)
    assert api.paths[: len(counts)] == counts
    run = stored(result)
    assert (run.identity.system, run.identity.split) == (system, "calibration")
    assert (run.identity.case_selection, run.identity.judge) == ("all", "routine")
    assert not Path(".rag/response_cache.sqlite3").exists()
    retrieval = {
        (case.recall is None, case.retrieval_ms is None)
        for case in EvaluationStore(STORE).case_results(run.run_id)
        if case.expected_behavior == "answer"
    }
    assert retrieval == {(system == "baseline", system == "baseline")}


def test_final_judge_adds_the_second_model(api: FakeAnthropic) -> None:
    result = paid("--system", "baseline", "--judge", "final")

    assert result.exit_code == 0, result.stderr
    models = [body["model"] for body in api.judgements]
    assert models.count("claude-haiku-5-5") == 6
    assert models.count("claude-sonnet-5-6") == 2


@pytest.mark.parametrize(("system", "generation_seconds"), [("rag", 30.0), ("baseline", 120.0)])
def test_each_kind_of_call_has_its_timeout(
    api: FakeAnthropic, monkeypatch: pytest.MonkeyPatch, system: str, generation_seconds: float
) -> None:
    timeouts: dict[str, set[float]] = {"generation": set(), "judge": set()}

    def handle(self: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        generations, judgements = len(api.generations), len(api.judgements)
        status, body = api.respond(request.url.path, request.read())
        seconds = request.extensions["timeout"]["read"]
        if len(api.generations) > generations:
            timeouts["generation"].add(seconds)
        elif len(api.judgements) > judgements:
            timeouts["judge"].add(seconds)
        return httpx.Response(status, json=body)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)

    assert paid("--system", system).exit_code == 0
    assert timeouts == {"generation": {generation_seconds}, "judge": {120.0}}


def test_judge_none_makes_no_judge_call(api: FakeAnthropic) -> None:
    assert paid("--system", "rag", "--judge", "none").exit_code == 0
    assert api.judgements == []


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ([], "--system is required"),
        (["--system", "other"], "invalid --system"),
        (["--system", "rag", "--split", "all"], "invalid --split"),
        (["--system", "rag", "--cases", "some"], "invalid --cases"),
        (["--system", "rag", "--judge", "both"], "invalid --judge"),
        (["--system", "rag", "--cases", "final"], "requires --split report"),
        (["--system", "rag", "--cases", "pilot", "--split", "report"], "--split calibration"),
        (["--system", "rag", "--split", "report"], "no cases"),
        (["--resume", "missing"], "unknown run"),
    ],
)
def test_invalid_options_exit_2(api: FakeAnthropic, options: list[str], message: str) -> None:
    result = paid(*options)

    assert result.exit_code == 2
    assert message in result.stderr
    assert api.paths == []


def test_checks_follow_the_documented_order(
    api: FakeAnthropic, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every defect is present at the start, and each step removes the one that was reported."""
    ledger = Path(".rag/cost_ledger.jsonl")
    ledger.parent.mkdir()
    ledger.write_text("corrupt\n", encoding="utf-8")
    STORE.write_bytes(b"not a database, and longer than the header of one" * 20)
    Path("evals/dataset.jsonl").write_text("corrupt\n", encoding="utf-8")
    monkeypatch.setenv("ANTHROPIC_API_KEY", " ")
    monkeypatch.setenv("RAG_EVALUATION__FINAL_JUDGE_MODEL", "unknown")
    monkeypatch.setattr(cli_main, "QdrantStore", lambda *_, **__: MemoryStore())

    def check(code: int, message: str) -> None:
        result = paid("--system", "rag")
        assert (result.exit_code, message in result.stderr) == (code, True), result.stderr

    check(2, "evaluation.final_judge_model")
    monkeypatch.setenv("RAG_EVALUATION__FINAL_JUDGE_MODEL", "claude-sonnet-5-6")
    check(2, "Dataset")
    write_cases()
    check(1, "ANTHROPIC_API_KEY")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "key")
    check(1, "ledger")
    ledger.unlink()
    check(1, "eval.sqlite3")
    STORE.unlink()
    check(1, "rag ingest")
    assert api.paths == []


def test_invalid_corpus_and_failed_count_stop_the_baseline(
    api: FakeAnthropic, monkeypatch: pytest.MonkeyPatch
) -> None:
    Path("knowledge-base/products/a.md").write_text("no title", encoding="utf-8")
    assert paid("--system", "baseline").exit_code == 1
    assert api.paths == []

    Path("knowledge-base/products/a.md").write_text("# A\n\nText\n", encoding="utf-8")
    monkeypatch.setattr(api, "respond", lambda path, content: (500, {}))
    result = paid("--system", "baseline")
    assert result.exit_code == 1
    assert "token count failed" in result.stderr
    assert api.paid_calls == 0


def test_missing_judge_package_stops_before_any_request(
    api: FakeAnthropic, monkeypatch: pytest.MonkeyPatch
) -> None:
    def missing() -> None:
        raise judge_module.JudgeUnavailableError("install the group")

    monkeypatch.setattr("rag_system.evaluation.generation_metrics.load_deepeval", missing)

    result = paid("--system", "rag")

    assert (result.exit_code, "install the group" in result.stderr) == (1, True)
    assert api.paths == []


def test_unauthorized_chunk_stops_before_any_request(
    api: FakeAnthropic, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_cases(make_case("denied", split="calibration", category="rbac_denied"))

    result = paid("--system", "rag")

    assert result.exit_code == 1
    assert "unauthorized" in result.stderr
    assert api.paths == []


def test_run_cap_stops_the_run_and_keeps_its_cases(
    api: FakeAnthropic, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RAG_EVALUATION__MAX_RUN_COST_USD", "0.0008")

    result = paid("--system", "rag", "--judge", "none")

    assert result.exit_code == 1
    assert "run cap ($0.000800)" in result.stderr
    run_id = result.stderr.split("run_id=")[1].split()[0]
    run = EvaluationStore(STORE).get_run(run_id)
    assert run is not None
    assert run.status == "stopped_budget"
    summary = json.loads(result.stdout)
    assert (summary["run_id"], summary["status"]) == (run_id, "stopped_budget")
    assert summary["case_count"] == len(api.generations)
    assert summary["spent_usd"] > 0

    plan = json.loads(run_eval("--resume", run_id, "--json").stdout)
    assert plan["run_spent_usd"] == summary["spent_usd"]
    assert len(EvaluationStore(STORE).case_results(run_id)) == len(api.generations) > 0


def test_resume_takes_the_options_of_the_run_and_repeats_only_errors(api: FakeAnthropic) -> None:
    api.statuses = [200, 502]
    first = paid("--system", "rag", "--judge", "none")
    assert first.exit_code == 1
    run = stored(first)
    assert run.status == "completed_with_errors"
    assert f"--resume {run.run_id}" in first.stderr

    second = paid("--resume", run.run_id)

    assert second.exit_code == 0, second.stderr
    assert len(api.generations) == 4
    assert api.judgements == []
    assert stored(second).status == "completed"
    spent = [json.loads(result.stdout)["spent_usd"] for result in (first, second)]
    assert spent[1] > spent[0]

    third = paid("--resume", run.run_id)
    assert (third.exit_code, "already completed" in third.stderr) == (2, True)


def test_resume_rejects_other_options_and_a_changed_identity(
    api: FakeAnthropic, monkeypatch: pytest.MonkeyPatch
) -> None:
    api.statuses = [502]
    run_id = stored(paid("--system", "baseline", "--judge", "none")).run_id
    before = api.paid_calls

    result = paid("--resume", run_id, "--system", "rag", "--judge", "none", "--split", "report")
    assert result.exit_code == 2
    assert "--system, --split" in result.stderr
    assert "--judge" not in result.stderr

    monkeypatch.setenv("RAG_GENERATION__MAX_OUTPUT_TOKENS", "500")
    Path("knowledge-base/products/a.md").write_text("# Other\n\nText\n", encoding="utf-8")
    result = paid("--resume", run_id)
    assert result.exit_code == 2
    assert "generation_max_output_tokens, corpus_sha256" in result.stderr
    assert api.paid_calls == before


def test_plan_of_a_resumed_run_sends_nothing(api: FakeAnthropic) -> None:
    api.statuses = [502]
    run_id = stored(paid("--system", "rag", "--judge", "none")).run_id
    before = len(api.paths)

    result = run_eval("--resume", run_id, "--json")

    assert (result.exit_code, json.loads(result.stdout)["judge"]) == (2, "none")
    assert len(api.paths) == before


def test_unexpected_error_does_not_show_its_message(
    api: FakeAnthropic, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_: object) -> None:
        raise RuntimeError("private text")

    monkeypatch.setattr("rag_system.cli.eval.EvaluationRunner.run", fail)

    result = paid("--system", "rag")

    assert (result.exit_code, "RuntimeError" in result.stderr) == (1, True)
    assert "private text" not in result.output


def test_accepted_citation_outside_the_context_exits_1(api: FakeAnthropic) -> None:
    api.statuses = [502]
    first = paid("--system", "rag", "--judge", "none")
    assert first.exit_code == 1
    assert f"--resume {json.loads(first.stdout)['run_id']}" in first.stderr
    run_id = json.loads(first.stdout)["run_id"]
    store = EvaluationStore(STORE)
    case = next(item for item in store.case_results(run_id) if item.citation_count)
    store.save_case(run_id, dataclasses.replace(case, valid_citation_count=0), [])

    result = paid("--resume", run_id)

    assert result.exit_code == 1
    summary = json.loads(result.stdout)
    assert (summary["status"], summary["invalid_citations"]) == ("completed", case.citation_count)
    assert "outside the supplied context" in result.stderr


def test_final_judge_equal_to_the_routine_one_stops_before_any_request(
    api: FakeAnthropic, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Both judges would store their scores under the same model name.
    monkeypatch.setenv("RAG_EVALUATION__FINAL_JUDGE_MODEL", "claude-haiku-5-5")

    result = paid("--system", "rag", "--judge", "final")

    assert result.exit_code == 2
    assert "evaluation.final_judge_model" in result.stderr
    assert api.paths == []
    assert not Path(".rag").exists()
    assert paid("--system", "rag", "--judge", "routine").exit_code == 0
