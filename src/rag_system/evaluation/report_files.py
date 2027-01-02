"""Builds a report from stored runs, and writes it as JSON and Markdown (S7.1 to S7.3)."""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, fields, is_dataclass
from pathlib import Path
from typing import Any

from rag_system.evaluation.aggregates import (
    JudgeMean,
    Ratio,
    RunMetrics,
    mean_absolute_difference,
    summarize_run,
)
from rag_system.evaluation.comparison import ReportRuns, RunData
from rag_system.evaluation.generation_metrics import FAITHFULNESS, JUDGE_METRICS
from rag_system.evaluation.projection import CONTEXT_LIMIT_TOKENS, project_growth
from rag_system.evaluation.report import blocks_release, compare, evaluate_thresholds
from rag_system.resilience.pricing import PricingTable

_NOT_MEASURED = "n/a (not measured)"


@dataclass(frozen=True)
class Report:
    """The serializable content, and whether a blocking threshold failed."""

    content: dict[str, Any]
    blocked: bool


def build_report(runs: ReportRuns, pricing: PricingTable) -> Report:
    """Calculate everything from the stored rows, without the time or the network."""
    named = {
        "rag": runs.rag,
        "baseline": runs.baseline,
        "final_rag": runs.final_rag,
        "final_baseline": runs.final_baseline,
    }
    present = {name: data for name, data in named.items() if data is not None}
    metrics = {name: summarize_run(data) for name, data in present.items()}
    identity = runs.rag.run.identity
    final_judge = (
        runs.final_rag.run.identity.final_judge_model if runs.final_rag is not None else None
    )
    thresholds = evaluate_thresholds(
        metrics["rag"],
        split=identity.split,
        routine_judge=identity.routine_judge_model,
        final_rag=metrics.get("final_rag"),
        final_judge=final_judge,
    )
    prefix_tokens = json.loads(runs.baseline.run.identity.role_prefix_tokens or "{}")
    return Report(
        content={
            "runs": {name: _describe(data) for name, data in present.items()},
            "metrics": {name: to_json_types(value) for name, value in metrics.items()},
            "comparison": to_json_types(
                compare(metrics["rag"], metrics["baseline"], judge=identity.routine_judge_model)
            ),
            "thresholds": to_json_types(thresholds),
            "judge_agreement": _judge_agreement(present),
            "projection": {
                "label": "projection, not measured",
                "context_limit_tokens": CONTEXT_LIMIT_TOKENS,
                "rows": to_json_types(
                    project_growth(
                        prefix_tokens,
                        model=runs.baseline.run.identity.generation_model,
                        pricing=pricing,
                    )
                ),
            },
            "limits": _limits(metrics["rag"], identity.deepeval_version),
        },
        blocked=blocks_release(thresholds),
    )


def write_report(report: Report, reports_dir: Path) -> tuple[Path, Path]:
    """Write both files, named after the main RAG run."""
    run_id = report.content["runs"]["rag"]["run_id"]
    reports_dir.mkdir(parents=True, exist_ok=True)
    json_path, markdown_path = reports_dir / f"{run_id}.json", reports_dir / f"{run_id}.md"
    json_path.write_text(
        json.dumps(report.content, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    markdown_path.write_text(render_markdown(report.content), encoding="utf-8")
    return json_path, markdown_path


def render_markdown(content: dict[str, Any]) -> str:
    runs, metrics = content["runs"], content["metrics"]
    identity = runs["rag"]["identity"]
    parts = [
        "# Evaluation report",
        f"Split `{identity['split']}`, case selection `{identity['case_selection']}`, "
        f"generation model `{identity['generation_model']}`, prompt "
        f"`{identity['prompt_version']}`.",
        "## Runs",
        _table(
            ("Run", "ID", "Status", "Cases", "Started", "Commit", "Uncommitted changes"),
            (
                (
                    name,
                    run["run_id"],
                    run["status"],
                    metrics[name]["case_count"],
                    run["started_at"],
                    run["git_commit"],
                    "yes" if run["git_dirty"] else "no",
                )
                for name, run in runs.items()
            ),
        ),
        "## Thresholds",
        _table(
            ("Threshold", "Rule", "Type", "Value", "Result", "Final judge"),
            (
                (
                    item["name"],
                    item["rule"],
                    "blocking" if item["blocking"] else "goal",
                    item["value"],
                    item["result"],
                    item["final_judge_value"],
                )
                for item in content["thresholds"]
            ),
        ),
        "## Comparison",
        "The better system depends only on the two numbers of each row. "
        "There is no overall winner.",
        _table(
            ("Metric", "RAG", "Baseline", "Better"),
            ((r["metric"], r["rag"], r["baseline"], r["better"]) for r in content["comparison"]),
        ),
        "## Retrieval (RAG)",
        _retrieval_table(metrics),
        "## Generation",
        _generation_table(metrics),
        "## Abstention and safety",
        _outcome_table(metrics),
        "## Operation",
        _operation_table(metrics),
        "### Generation tokens by role",
        _token_table(metrics),
    ]
    if content["judge_agreement"]:
        parts += [
            "## Agreement between judges",
            _table(
                ("Run", "Metric", "Mean absolute difference", "Answers"),
                (
                    (r["run"], r["metric"], r["mean_absolute_difference"], r["count"])
                    for r in content["judge_agreement"]
                ),
            ),
        ]
    projection = content["projection"]
    parts += [
        "## Cost of a larger corpus without retrieval",
        f"This table is a {projection['label']}: input cost of one query, for a cache read and "
        f"for a cache write, with a context limit of {projection['context_limit_tokens']:,} "
        "tokens.",
        _table(
            ("Role", "Corpus size", "Tokens", "Cache read (USD)", "Cache write (USD)"),
            (
                (
                    row["role"],
                    f"{row['factor']}x",
                    row["tokens"],
                    _projected(row["cache_read_usd"]),
                    _projected(row["cache_write_usd"]),
                )
                for row in projection["rows"]
            ),
        ),
        "## Limits",
        "\n".join(f"- {text}" for text in content["limits"]),
    ]
    return "\n\n".join(parts) + "\n"


def _describe(data: RunData) -> dict[str, Any]:
    run = data.run
    return {
        "run_id": run.run_id,
        "status": run.status,
        "started_at": run.started_at,
        "git_commit": run.git_commit,
        "git_dirty": run.git_dirty,
        "identity": asdict(run.identity),
    }


def _judge_agreement(runs: dict[str, RunData]) -> list[dict[str, Any]]:
    rows = []
    for name, data in runs.items():
        routine = data.run.identity.routine_judge_model
        final = data.run.identity.final_judge_model
        if routine is None or final is None:
            continue
        for metric in JUDGE_METRICS:
            difference, count = mean_absolute_difference(data, metric, routine, final)
            if count:
                rows.append(
                    {
                        "run": name,
                        "metric": metric,
                        "mean_absolute_difference": to_json_types(difference),
                        "count": count,
                    }
                )
    return rows


def _limits(rag: RunMetrics, deepeval_version: str | None) -> list[str]:
    return [
        f"The sample has {rag.case_count} cases, {rag.false_abstentions.total} of them with an "
        "expected answer. The results are descriptive and support no claim of statistical "
        "significance.",
        f"DeepEval version: {deepeval_version or 'not used'}. Another version can change its "
        "prompts and the scores.",
        "The routine judge is the model that generates the answers, so it can favor its own "
        "style. The final judge, when present, is another model.",
        "The faithfulness of the baseline was not measured, because an extraction over the whole "
        "corpus would not be comparable.",
        "The final judge scores only the correctness of the baseline.",
        "The baseline has no retrieval stage, so it has no retrieval metrics.",
    ]


def to_json_types(value: Any) -> Any:
    """Convert to JSON types, with the ratio and the completeness that the classes calculate."""
    if isinstance(value, Ratio):
        return {"count": value.count, "total": value.total, "value": to_json_types(value.value)}
    if isinstance(value, JudgeMean):
        return {
            "mean": to_json_types(value.mean),
            "scored": value.scored,
            "eligible": value.eligible,
            "complete": value.complete,
        }
    if is_dataclass(value):
        return {item.name: to_json_types(getattr(value, item.name)) for item in fields(value)}
    if isinstance(value, dict):
        return {key: to_json_types(item) for key, item in value.items()}
    if isinstance(value, tuple | list):
        return [to_json_types(item) for item in value]
    return round(value, 6) if isinstance(value, float) else value


def _table(headers: Sequence[str], rows: Iterable[Sequence[object]]) -> str:
    lines = [f"| {' | '.join(headers)} |", f"|{'---|' * len(headers)}"]
    lines += [f"| {' | '.join(_cell(value) for value in row)} |" for row in rows]
    return "\n".join(lines)


def _cell(value: object) -> str:
    if value is None:
        return "n/a"
    return f"{value:.6g}" if isinstance(value, float) else str(value)


def _projected(value: float | None) -> object:
    return "exceeds context" if value is None else value


def _ratio(value: dict[str, Any]) -> str:
    return f"{_cell(value['value'])} ({value['count']}/{value['total']})"


def _judged(value: dict[str, Any]) -> str:
    mark = "" if value["complete"] else " INCOMPLETE"
    return f"{_cell(value['mean'])} ({value['scored']}/{value['eligible']}){mark}"


def _retrieval_table(metrics: dict[str, Any]) -> str:
    return _table(
        ("Run", "Cases", "Recall@5", "Precision@5", "Hit Rate@5", "MRR", "nDCG@5", "recall_gap"),
        (
            (
                name,
                *(
                    item["retrieval"][key]
                    for key in (
                        "case_count",
                        "recall",
                        "precision",
                        "hit_rate",
                        "mrr",
                        "ndcg",
                        "recall_gap",
                    )
                ),
            )
            for name, item in metrics.items()
            if item["retrieval"] is not None
        ),
    )


def _generation_table(metrics: dict[str, Any]) -> str:
    rows: list[Sequence[object]] = []
    for name, item in metrics.items():
        for judge, measured in item["judges"].items():
            for metric in JUDGE_METRICS:
                if metric in measured:
                    values = measured[metric]
                    rows.append(
                        (
                            name,
                            judge,
                            metric,
                            *(_judged(values[key]) for key in ("all", "es", "en")),
                        )
                    )
                elif metric == FAITHFULNESS:
                    rows.append((name, judge, metric, _NOT_MEASURED, _NOT_MEASURED, _NOT_MEASURED))
            answered = _judged(item["correctness_when_answered"][judge])
            rows.append((name, judge, "answer_correctness (answered cases only)", answered, "", ""))
    return _table(("Run", "Judge", "Metric", "All (scored/eligible)", "Spanish", "English"), rows)


def _outcome_table(metrics: dict[str, Any]) -> str:
    return _table(
        (
            "Run",
            "Correct abstentions",
            "False abstentions",
            "Unauthorized chunks or documents",
            "Citation validity",
            "Rejected citations",
            "Generation errors",
        ),
        (
            (
                name,
                _ratio(item["correct_abstentions"]),
                _ratio(item["false_abstentions"]),
                item["unauthorized_count"],
                _ratio(item["valid_citations"]),
                item["rejected_citations"],
                _ratio(item["errors"]),
            )
            for name, item in metrics.items()
        ),
    )


def _operation_table(metrics: dict[str, Any]) -> str:
    def latency(value: dict[str, Any]) -> str:
        return f"{_cell(value['p50_ms'])} / {_cell(value['p95_ms'])}"

    return _table(
        (
            "Run",
            "Retrieval p50 / p95 (ms)",
            "Generation p50 / p95 (ms)",
            "Total p50 / p95 (ms)",
            "Mean generation cost per query (USD)",
            "Without the first call of each role (USD)",
            "Generation cost (USD)",
            "Of which estimated (USD)",
            "Judge cost (USD)",
            "Of which estimated (USD)",
        ),
        (
            (
                name,
                latency(item["retrieval_latency"]),
                latency(item["generation_latency"]),
                latency(item["total_latency"]),
                item["mean_generation_cost_usd"],
                item["mean_generation_cost_without_first_usd"],
                item["generation_cost_usd"],
                item["estimated_generation_cost_usd"],
                item["judge_cost_usd"],
                item["estimated_judge_cost_usd"],
            )
            for name, item in metrics.items()
        ),
    )


def _token_table(metrics: dict[str, Any]) -> str:
    return _table(
        (
            "Run",
            "Role",
            "Calls",
            "Estimated calls",
            "Input",
            "Output",
            "Written to cache",
            "Read from cache",
        ),
        (
            (
                name,
                role,
                *(
                    tokens[key]
                    for key in (
                        "calls",
                        "estimated_calls",
                        "input_tokens",
                        "output_tokens",
                        "cache_write_tokens",
                        "cache_read_tokens",
                    )
                ),
            )
            for name, item in metrics.items()
            for role, tokens in item["tokens_by_role"].items()
        ),
    )
