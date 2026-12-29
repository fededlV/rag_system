"""Unit tests for `rag budget` CLI command (S7.3)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from rag_system.cli import main as cli_main

ROOT = Path(__file__).resolve().parents[2]
RUNNER = CliRunner()


def test_budget_command_works_without_api_key_text_json_and_corrupt_ledger(
    workdir: Path,
) -> None:
    shutil.copy(ROOT / "configs/pricing.yaml", workdir / "configs/pricing.yaml")

    # Empty ledger -> $0 spent, works without ANTHROPIC_API_KEY.
    res = RUNNER.invoke(cli_main.app, ["budget"])
    assert res.exit_code == 0, res.output
    assert "spent=$0.000000" in res.stdout
    assert "remaining=$5.000000" in res.stdout
    assert "warning=false" in res.stdout

    # Write a ledger entry crossing 80% ($4.10 / $5.00).
    ledger = workdir / ".rag/cost_ledger.jsonl"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text('{"cost_usd": 4.10, "estimated": true}\n', encoding="utf-8")

    res_json = RUNNER.invoke(cli_main.app, ["budget", "--json"])
    assert res_json.exit_code == 0, res_json.output
    data = json.loads(res_json.stdout)
    assert data["spent_usd"] == pytest.approx(4.10)
    assert data["remaining_usd"] == pytest.approx(0.90)
    assert data["warning"] is True
    assert data["call_count"] == 1
    assert data["estimated_call_count"] == 1

    # Corrupt ledger -> exit 1.
    ledger.write_text("{corrupt\n", encoding="utf-8")
    res_bad = RUNNER.invoke(cli_main.app, ["budget"])
    assert res_bad.exit_code == 1


def test_budget_command_exits_2_on_invalid_pricing_or_config(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Invalid / missing pricing file -> exit 2.
    monkeypatch.setenv("RAG_BUDGET__PRICING_FILE", str(workdir / "missing_pricing.yaml"))
    res_pricing = RUNNER.invoke(cli_main.app, ["budget"])
    assert res_pricing.exit_code == 2
    assert "Pricing:" in res_pricing.stderr

    # Invalid configuration -> exit 2.
    monkeypatch.delenv("RAG_BUDGET__PRICING_FILE")
    monkeypatch.setenv("RAG_LOG_LEVEL", "INVALID")
    res_cfg = RUNNER.invoke(cli_main.app, ["budget"])
    assert res_cfg.exit_code == 2
    assert "Configuration:" in res_cfg.stderr
