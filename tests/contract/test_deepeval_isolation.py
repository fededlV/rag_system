"""DeepEval is loaded only by the judge, and never uses the network (S1.1, S1.2)."""

import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

_SCORE_A_CASE = """
import json, os, sys

connections = []
sys.addaudithook(
    lambda event, args: connections.append(event)
    if event in ("socket.connect", "socket.getaddrinfo") else None
)
import atexit
atexit.register(lambda: print("connections", connections))

import httpx
from pathlib import Path
from rag_system.evaluation.generation_metrics import MetricScorer
from rag_system.evaluation.judge import AnthropicJudge
from rag_system.generation.anthropic_transport import AnthropicTransport
from rag_system.resilience.cost_guard import CostGuard
from rag_system.resilience.pricing import load_pricing

def answer(request):
    text = json.dumps({"reason": "r", "score": 10})
    return httpx.Response(200, json={
        "stop_reason": "end_turn",
        "content": [{"type": "text", "text": text}],
        "usage": {"input_tokens": 1, "output_tokens": 1},
    })

transport = AnthropicTransport(
    api_key="k", api_base_url="https://api.test", api_version="v", timeout_seconds=5,
    cost_guard=CostGuard(
        pricing=load_pricing(Path(sys.argv[1])), ledger_path=Path("ledger.jsonl"),
        max_budget_usd=5.0, max_cost_per_query_usd=0.05,
    ),
    transport=httpx.MockTransport(answer),
)
judge = AnthropicJudge(
    transport=transport, model="claude-haiku-5-5", max_output_tokens=256, effort="low",
    max_cost_per_call_usd=0.1,
)
outcome = MetricScorer(judge).score(
    ("answer_correctness",), question="q", answer="a", expected_answer="e", chunks=()
)
print("score", outcome[0].score)
print("key", os.environ.get("CONFIDENT_API_KEY"))
print("opt-out", os.environ["DEEPEVAL_TELEMETRY_OPT_OUT"])
"""


def test_only_the_judge_module_imports_deepeval() -> None:
    importers = [
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / "src").rglob("*.py")
        if re.search(r"^\s*(from|import) deepeval", path.read_text(encoding="utf-8"), re.MULTILINE)
    ]

    assert importers == ["src/rag_system/evaluation/judge.py"]


def test_command_line_does_not_load_deepeval() -> None:
    code = (
        "import sys, rag_system.cli.main;"
        "print([name for name in sys.modules if name.split('.')[0] == 'deepeval'])"
    )

    result = subprocess.run(  # noqa: S603 - a fixed command
        [sys.executable, "-c", code], capture_output=True, text=True, check=True, cwd=ROOT
    )

    assert result.stdout.strip() == "[]"


def test_scoring_opens_no_connection_and_ignores_credentials(tmp_path: Path) -> None:
    (tmp_path / ".deepeval").mkdir()
    (tmp_path / ".deepeval/.deepeval").write_text(
        '{"CONFIDENT_API_KEY": "legacy", "DEEPEVAL_EVAL_MODE": "system_one"}', encoding="utf-8"
    )
    (tmp_path / ".env").write_text("CONFIDENT_API_KEY=dotenv\n", encoding="utf-8")
    environment = {
        **os.environ,
        "DEEPEVAL_TELEMETRY_OPT_OUT": "0",
        "DEEPEVAL_DISABLE_DOTENV": "0",
        "DEEPEVAL_DISABLE_LEGACY_KEYFILE": "0",
        "CONFIDENT_API_KEY": "environment",  # secret-scan: allow-fixture
    }

    result = subprocess.run(  # noqa: S603 - a fixed command
        [sys.executable, "-c", _SCORE_A_CASE, str(ROOT / "configs/pricing.yaml")],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env=environment,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.split("\n")[-5:] == [
        "score 1.0",
        "key None",
        "opt-out 1",
        "connections []",
        "",
    ]
