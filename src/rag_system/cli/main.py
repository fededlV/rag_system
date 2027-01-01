"""The `rag` command."""

import json
import logging
import math
import platform
import queue
import re
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Annotated, NoReturn, cast

import httpx
import typer

from rag_system.cli import api_key, stats
from rag_system.cli import eval as eval_command
from rag_system.cli.eval_systems import Clients
from rag_system.config import QdrantSettings, Settings, SettingsError, load_settings
from rag_system.domain.errors import (
    BudgetExceededError,
    CircuitOpenError,
    CorpusError,
    CostLedgerError,
    EvaluationStoreError,
    GenerationError,
    GuardrailError,
    PricingError,
    RerankerError,
    VectorStoreError,
)
from rag_system.domain.models import AnswerResult, RetrievalMode, Role
from rag_system.domain.ports import Embedder, LLMClient, Reranker, ResponseCache, Tokenizer
from rag_system.evaluation.abstention import SplitAbstentionReport, evaluate_abstention
from rag_system.evaluation.comparison import ReportError, load_runs
from rag_system.evaluation.dataset import DatasetError, load_dataset
from rag_system.evaluation.ir_metrics import MetricSummary
from rag_system.evaluation.judge import JudgeUnavailableError
from rag_system.evaluation.report_files import build_report, write_report
from rag_system.evaluation.retrieval_runner import (
    SplitRetrievalReport,
    SplitSelection,
    evaluate_retrieval_pipeline,
)
from rag_system.evaluation.runner import UnauthorizedContextError
from rag_system.generation.anthropic_client import AnthropicClient
from rag_system.generation.anthropic_transport import AnthropicTransport, CallReservations
from rag_system.generation.prompts import detect_language, get_prompt
from rag_system.generation.service import answer_question, build_cached_answer_result
from rag_system.ingestion.pipeline import ingest
from rag_system.observability.store import EvaluationStore, Trace
from rag_system.observability.telemetry import configure_logging, get_logger
from rag_system.resilience.cache import (
    SqliteResponseCache,
    build_cache_key,
    compute_index_state_hash,
)
from rag_system.resilience.cost_guard import CostGuard, ReleasedReservations
from rag_system.resilience.policies import CircuitBreaker, RetryPolicy
from rag_system.resilience.pricing import PricingTable, load_pricing
from rag_system.retrieval import dense, model_files, qdrant_store
from rag_system.retrieval.hybrid import HybridRetriever
from rag_system.retrieval.model_files import DEFAULT_MODEL_KEY, ModelFilesError
from rag_system.retrieval.qdrant_store import QdrantStore
from rag_system.retrieval.reranker import OnnxCrossEncoderReranker
from rag_system.security.guardrails import hash_query, validate_query

REQUIRED_PYTHON = "3.12"
MINIMUM_QDRANT = (1, 16, 0)
_EMBEDDER_KEYS = ("e5-small", "bge-m3")
_DOWNLOAD_CHOICES = (*model_files.ALL_MODEL_KEYS, "all")
MAXIMUM_DAYS = 36_500
START_COMMAND = "docker compose up -d --wait"
LOGS_COMMAND = "docker compose logs qdrant"

_VERSION = re.compile(r"(\d{1,5})\.(\d{1,5})\.(\d{1,5})", re.ASCII)

EXIT_FAILED_CHECK = 1
EXIT_INVALID_CONFIGURATION = 2

_LOGGER = get_logger("rag_system.cli")

app = typer.Typer(no_args_is_help=True, pretty_exceptions_show_locals=False)
app.add_typer(api_key.app, name="api-key")


@app.callback()
def main() -> None:
    """Bilingual RAG system over the Insurellm knowledge base."""


@app.command()
def doctor() -> None:
    """Check the Python version, the configuration, and Qdrant."""
    healthy = True
    try:
        typer.echo(f"OK Python {_check_python()}")
    except _CheckError as error:
        healthy = False
        typer.echo(f"FAIL Python: {error}")

    settings = _load_settings()
    typer.echo("OK Configuration")

    try:
        typer.echo(f"OK Qdrant {_check_qdrant(settings.qdrant)}")
    except _CheckError as error:
        healthy = False
        typer.echo(f"FAIL Qdrant: {error}")

    if not healthy:
        raise typer.Exit(EXIT_FAILED_CHECK)


@app.command()
def download_models(
    model: Annotated[
        str | None,
        typer.Option(
            "--model",
            help="Model key to download: e5-small, bge-m3, mmarco-minilm, or all.",
        ),
    ] = None,
) -> None:
    """Download pinned ONNX model files unless they are already installed."""
    if model is not None and model not in _DOWNLOAD_CHOICES:
        _fail_invalid(f"invalid --model '{model}'; expected {', '.join(_DOWNLOAD_CHOICES)}")
    settings = _load_settings()
    _configure_output(settings.log_level)
    cache_dir = settings.embedding.cache_dir

    if model == "all":
        targets = list(model_files.ALL_MODEL_KEYS)
    elif model is not None:
        targets = [model]
    else:
        targets = [settings.embedding.model]
        if settings.retrieval.reranker.enabled:
            targets.append(settings.retrieval.reranker.model)

    for key in targets:
        try:
            downloaded = model_files.download_models(cache_dir, key)
        except ModelFilesError as error:
            _fail(str(error))
        except KeyboardInterrupt:
            _fail("interrupted; the downloaded files were discarded")
        action = "downloaded to" if downloaded else "already installed in"
        typer.echo(f"OK Model files ({key}) {action} {model_files.model_directory(cache_dir, key)}")


def _run_ingestion(
    *,
    settings: Settings,
    embedder_key: str,
    recreate: bool,
    recovery_command: str,
    include_embedding_model: bool,
) -> None:
    client = qdrant_store.create_client(settings.qdrant)
    try:
        tokenizer, embedder = _create_encoder(settings.embedding.cache_dir, embedder_key)
        store = QdrantStore(
            client,
            settings.qdrant,
            dimension=embedder.dimension,
            collection_slug=embedder.collection_slug,
        )
        report = ingest(
            settings.corpus_dir,
            chunking=settings.chunking,
            tokenizer=tokenizer,
            embedder=embedder,
            store=store,
            recreate=recreate,
        )
    except CorpusError as error:
        _fail(
            f"Corpus:\n{error}\nNothing was written. Correct it and run `{recovery_command}` again"
        )
    except (ModelFilesError, VectorStoreError) as error:
        _fail(str(error))
    except KeyboardInterrupt:
        _fail(f"interrupted; run `{recovery_command}` again to complete the index")
    except Exception as error:
        # The message of an unexpected error could quote the corpus.
        _LOGGER.exception("ingest.failed")
        _fail(f"{type(error).__name__}; run `{recovery_command}` again to complete the index")
    finally:
        client.close()

    if include_embedding_model:
        _LOGGER.info("reindex.completed", embedder=embedder_key, collection=store.collection)

    contracts = report.contracts
    lines = [
        f"added={report.added} updated={report.updated} removed={report.removed}"
        f" unchanged={report.unchanged} chunks={report.chunks} embedded={report.embedded}",
        f"contracts entity={contracts.entity}/{contracts.total}"
        f" product={contracts.product}/{contracts.total}"
        f" contract_date={contracts.contract_date}/{contracts.total}",
        f"collection={store.collection}",
    ]
    if include_embedding_model:
        lines.append(f"embedding_model={embedder.model}")
    lines.append(f"index_version={report.index_version}")
    typer.echo("\n".join(lines))


@app.command(name="ingest")
def ingest_corpus() -> None:
    """Index the corpus in Qdrant. Documents that did not change are skipped."""
    settings = _load_settings()
    _configure_output(settings.log_level)
    _run_ingestion(
        settings=settings,
        embedder_key=settings.embedding.model,
        recreate=False,
        recovery_command="rag ingest",
        include_embedding_model=False,
    )


@app.command(name="reindex")
def reindex_corpus(
    embedder: Annotated[
        str | None,
        typer.Option("--embedder", help="Embedding model key: e5-small or bge-m3."),
    ] = None,
    recreate: Annotated[
        bool,
        typer.Option(
            "--recreate", help="Delete and rebuild the model collection after validation."
        ),
    ] = False,
) -> None:
    """Index or rebuild the corpus in the collection for the selected embedding model."""
    if embedder is not None and embedder not in _EMBEDDER_KEYS:
        _fail_invalid(f"invalid --embedder '{embedder}'; expected {', '.join(_EMBEDDER_KEYS)}")
    settings = _load_settings()
    _configure_output(settings.log_level)
    embedder_key = embedder or settings.embedding.model
    _run_ingestion(
        settings=settings,
        embedder_key=embedder_key,
        recreate=recreate,
        recovery_command=f"rag reindex --embedder {embedder_key}",
        include_embedding_model=True,
    )


@app.command(name="eval-retrieval")
def eval_retrieval(
    dataset: Annotated[
        Path, typer.Option("--dataset", help="Path to the golden dataset JSONL file.")
    ] = Path("evals/dataset.jsonl"),
    split: Annotated[
        str, typer.Option("--split", help="Dataset split: all, calibration, or report.")
    ] = "all",
    k: Annotated[int, typer.Option("--k", help="Top-k cutoff (1..50).")] = 5,
    mode: Annotated[
        str | None, typer.Option("--mode", help="Retrieval mode: dense or hybrid.")
    ] = None,
    embedder: Annotated[
        str | None, typer.Option("--embedder", help="Embedding model key: e5-small or bge-m3.")
    ] = None,
    rerank: Annotated[
        bool | None,
        typer.Option("--rerank/--no-rerank", help="Enable or disable cross-encoder reranking."),
    ] = None,
    json_output: Annotated[
        bool, typer.Option("--json", help="Print results as a single JSON object.")
    ] = False,
) -> None:
    """Measure retrieval IR metrics, latency, and verify zero RBAC leaks ($0 LLM cost)."""
    if split not in ("all", "calibration", "report"):
        _fail_invalid(f"invalid --split '{split}'; expected all, calibration, or report")
    if not (1 <= k <= 50):
        _fail_invalid(f"invalid --k {k}; expected an integer from 1 to 50")
    if mode is not None and mode not in ("dense", "hybrid"):
        _fail_invalid(f"invalid --mode '{mode}'; expected dense or hybrid")
    if embedder is not None and embedder not in _EMBEDDER_KEYS:
        _fail_invalid(f"invalid --embedder '{embedder}'; expected {', '.join(_EMBEDDER_KEYS)}")

    settings = _load_settings()
    _configure_output(settings.log_level)

    eff_mode = cast(RetrievalMode, mode or settings.retrieval.mode)
    eff_embedder = embedder or settings.embedding.model
    eff_rerank = settings.retrieval.reranker.enabled if rerank is None else rerank
    if eff_mode == "dense" and eff_rerank:
        _fail_invalid("--rerank cannot be combined with --mode dense")

    try:
        cases = load_dataset(dataset)
    except DatasetError as error:
        _fail_invalid(f"Dataset:\n{error}")

    eff_candidates = max(settings.retrieval.reranker.candidates, k)
    eff_prefetch = max(settings.retrieval.prefetch_limit, eff_candidates if eff_rerank else k)

    client = qdrant_store.create_client(settings.qdrant)
    try:
        _tokenizer, embedder_obj = _create_encoder(settings.embedding.cache_dir, eff_embedder)
        embedder_obj.load()
        store = QdrantStore(
            client,
            settings.qdrant,
            dimension=embedder_obj.dimension,
            collection_slug=embedder_obj.collection_slug,
        )
        reranker_obj: Reranker | None = None
        if eff_rerank:
            reranker_obj = _create_reranker(
                settings.embedding.cache_dir, settings.retrieval.reranker.model
            )
            reranker_obj.load()

        retriever = HybridRetriever(
            embedder_obj,
            store,
            mode=eff_mode,
            rrf_k=settings.retrieval.rrf_k,
            prefetch_limit=eff_prefetch,
            reranker=reranker_obj,
            reranker_candidates=eff_candidates,
            reranker_timeout_seconds=settings.retrieval.reranker.timeout_seconds,
        )
        reports = evaluate_retrieval_pipeline(
            cases,
            retriever=retriever,
            k=k,
            split=cast(SplitSelection, split),
        )
    except DatasetError as error:
        _fail_invalid(f"Dataset: {error}")
    except (ModelFilesError, VectorStoreError, RerankerError) as error:
        _fail(str(error))
    except KeyboardInterrupt:
        _fail("interrupted")
    except Exception as error:
        _LOGGER.exception("eval_retrieval.failed")
        _fail(type(error).__name__)
    finally:
        client.close()

    if json_output:
        payload = {
            "mode": eff_mode,
            "embedder": eff_embedder,
            "rerank": eff_rerank,
            "k": k,
            "splits": {r.split: _serialize_split_report(r) for r in reports},
        }
        typer.echo(json.dumps(payload, allow_nan=False))
    else:
        typer.echo(f"mode={eff_mode} embedder={eff_embedder} rerank={str(eff_rerank).lower()}")
        for report in reports:
            typer.echo(_format_split_report(report))

    for report in reports:
        if report.chunks_checked == 0:
            _fail(
                f"split '{report.split}' returned 0 chunks;"
                f" run `rag ingest` or `rag reindex --embedder {eff_embedder}` first"
            )
        if report.rbac_leaks > 0:
            _fail(f"RBAC leak detected in split '{report.split}': {report.rbac_leaks} chunks")


def _serialize_summary(summary: MetricSummary) -> dict[str, object]:
    return {
        "count": summary.count,
        "recall": summary.recall,
        "precision": summary.precision,
        "hit_rate": summary.hit_rate,
        "mrr": summary.mrr,
        "ndcg": summary.ndcg,
    }


def _serialize_split_report(report: SplitRetrievalReport) -> dict[str, object]:
    ev = report.evaluation
    return {
        "case_count": report.case_count,
        "chunks_checked": report.chunks_checked,
        "rbac_leaks": report.rbac_leaks,
        "p50_ms": report.p50_ms,
        "p95_ms": report.p95_ms,
        "mean_ms": report.mean_ms,
        "degraded_count": report.degraded_count,
        "overall": _serialize_summary(ev.overall),
        "by_language": {lang: _serialize_summary(s) for lang, s in ev.by_language.items()},
        "recall_gap": ev.recall_gap,
    }


def _format_split_report(report: SplitRetrievalReport) -> str:
    ev = report.evaluation
    o = ev.overall
    lines = [
        f"[{report.split}] cases={report.case_count} answer_cases={o.count} "
        f"chunks_checked={report.chunks_checked} rbac_leaks={report.rbac_leaks} "
        f"p50_ms={report.p50_ms:.2f} p95_ms={report.p95_ms:.2f} "
        f"mean_ms={report.mean_ms:.2f} degraded_count={report.degraded_count}",
        f"  Recall@{ev.k}={o.recall:.4f} Precision@{ev.k}={o.precision:.4f} "
        f"HitRate@{ev.k}={o.hit_rate:.4f} MRR={o.mrr:.4f} nDCG@{ev.k}={o.ndcg:.4f}",
    ]
    for lang, summary in sorted(ev.by_language.items()):
        lines.append(
            f"  {lang}: Recall@{ev.k}={summary.recall:.4f} MRR={summary.mrr:.4f} "
            f"nDCG@{ev.k}={summary.ndcg:.4f} (n={summary.count})"
        )
    if ev.recall_gap is not None:
        lines.append(f"  recall_gap={ev.recall_gap:.4f}")
    if report.degraded_count > 0:
        lines.append(f"  WARNING degraded_count={report.degraded_count}")
    return "\n".join(lines)


@app.command(name="eval-abstention")
def eval_abstention_cmd(
    dataset: Annotated[
        Path, typer.Option("--dataset", help="Path to the golden dataset JSONL file.")
    ] = Path("evals/dataset.jsonl"),
    split: Annotated[
        str, typer.Option("--split", help="Dataset split: all, calibration, or report.")
    ] = "all",
    k: Annotated[int, typer.Option("--k", help="Top-k cutoff (1..50).")] = 5,
    threshold: Annotated[
        float | None,
        typer.Option("--threshold", help="Override evidence-gate threshold (0.0..1.0)."),
    ] = None,
    json_output: Annotated[
        bool, typer.Option("--json", help="Print results as a single JSON object.")
    ] = False,
) -> None:
    """Measure deterministic evidence-gate abstention accuracy and RBAC leaks ($0 LLM cost)."""
    if split not in ("all", "calibration", "report"):
        _fail_invalid(f"invalid --split '{split}'; expected all, calibration, or report")
    if not (1 <= k <= 50):
        _fail_invalid(f"invalid --k {k}; expected an integer from 1 to 50")
    if threshold is not None and (not math.isfinite(threshold) or not (0.0 <= threshold <= 1.0)):
        _fail_invalid("invalid --threshold; expected a finite float in [0.0, 1.0]")

    settings = _load_settings()
    _configure_output(settings.log_level)

    try:
        cases = load_dataset(dataset)
    except DatasetError as error:
        _fail_invalid(f"Dataset:\n{error}")

    embedder_key = settings.embedding.model
    eff_threshold = (
        settings.retrieval.dense_min_score(embedder_key) if threshold is None else threshold
    )
    eff_reranker_threshold = (
        settings.retrieval.reranker.min_score if threshold is None else threshold
    )
    eff_rerank = settings.retrieval.reranker.enabled
    eff_candidates = max(settings.retrieval.reranker.candidates, k)
    eff_prefetch = max(settings.retrieval.prefetch_limit, eff_candidates if eff_rerank else k)

    client = qdrant_store.create_client(settings.qdrant)
    try:
        _tokenizer, embedder_obj = _create_encoder(settings.embedding.cache_dir, embedder_key)
        embedder_obj.load()
        store = QdrantStore(
            client,
            settings.qdrant,
            dimension=embedder_obj.dimension,
            collection_slug=embedder_obj.collection_slug,
        )
        reranker_obj: Reranker | None = None
        if eff_rerank:
            reranker_obj = _create_reranker(
                settings.embedding.cache_dir, settings.retrieval.reranker.model
            )
            reranker_obj.load()

        retriever = HybridRetriever(
            embedder_obj,
            store,
            mode=settings.retrieval.mode,
            rrf_k=settings.retrieval.rrf_k,
            prefetch_limit=eff_prefetch,
            reranker=reranker_obj,
            reranker_candidates=eff_candidates,
            reranker_timeout_seconds=settings.retrieval.reranker.timeout_seconds,
        )
        reports = evaluate_abstention(
            cases,
            retriever=retriever,
            top_k=k,
            threshold=eff_threshold,
            reranker_min_score=eff_reranker_threshold,
            split=cast(SplitSelection, split),
        )
    except DatasetError as error:
        _fail_invalid(f"Dataset: {error}")
    except (ModelFilesError, VectorStoreError, RerankerError) as error:
        _fail(str(error))
    except KeyboardInterrupt:
        _fail("interrupted")
    except Exception as error:
        _LOGGER.exception("eval_abstention.failed")
        _fail(type(error).__name__)
    finally:
        client.close()

    if json_output:
        payload = {
            "mode": settings.retrieval.mode,
            "embedder": embedder_key,
            "k": k,
            "threshold": eff_threshold,
            "splits": {r.split: _serialize_abstention_report(r) for r in reports},
        }
        typer.echo(json.dumps(payload, allow_nan=False))
    else:
        typer.echo(
            f"mode={settings.retrieval.mode} embedder={embedder_key} threshold={eff_threshold:.2f}"
        )
        for report in reports:
            typer.echo(_format_abstention_report(report))

    for report in reports:
        if report.chunks_checked == 0:
            _fail(
                f"split '{report.split}' returned 0 chunks;"
                f" run `rag ingest` or `rag reindex --embedder {embedder_key}` first"
            )
        if report.rbac_leaks > 0:
            _fail(f"RBAC leak detected in split '{report.split}': {report.rbac_leaks} chunks")


def _serialize_abstention_report(report: SplitAbstentionReport) -> dict[str, object]:
    return {
        "case_count": report.case_count,
        "expected_abstain_count": report.expected_abstain_count,
        "expected_answer_count": report.expected_answer_count,
        "true_abstentions": report.true_abstentions,
        "false_abstentions": report.false_abstentions,
        "true_answers": report.true_answers,
        "false_answers": report.false_answers,
        "abstention_accuracy": report.abstention_accuracy,
        "false_abstention_rate": report.false_abstention_rate,
        "overall_gate_accuracy": report.overall_gate_accuracy,
        "chunks_checked": report.chunks_checked,
        "rbac_leaks": report.rbac_leaks,
        "degraded_count": report.degraded_count,
        "answerable_min": report.answerable_min,
        "answerable_max": report.answerable_max,
        "abstain_min": report.abstain_min,
        "abstain_max": report.abstain_max,
    }


def _format_abstention_report(report: SplitAbstentionReport) -> str:
    abs_acc = (
        f"{report.abstention_accuracy:.4f}" if report.abstention_accuracy is not None else "n/a"
    )
    false_rate = (
        f"{report.false_abstention_rate:.4f}" if report.false_abstention_rate is not None else "n/a"
    )
    lines = [
        f"[{report.split}] cases={report.case_count} "
        f"chunks_checked={report.chunks_checked} rbac_leaks={report.rbac_leaks} "
        f"degraded_count={report.degraded_count}",
        f"  abstention_accuracy={abs_acc} "
        f"({report.true_abstentions}/{report.expected_abstain_count}) "
        f"false_abstentions={report.false_abstentions}/{report.expected_answer_count} "
        f"false_abstention_rate={false_rate} "
        f"overall_gate_accuracy={report.overall_gate_accuracy:.4f}",
    ]
    if report.answerable_min is not None and report.answerable_max is not None:
        lines.append(
            f"  answerable_scores=[{report.answerable_min:.4f}, {report.answerable_max:.4f}]"
        )
    if report.abstain_min is not None and report.abstain_max is not None:
        lines.append(f"  abstain_scores=[{report.abstain_min:.4f}, {report.abstain_max:.4f}]")
    return "\n".join(lines)


@app.command(name="eval")
def evaluate(
    system: Annotated[
        str | None, typer.Option("--system", help="System under evaluation: rag or baseline.")
    ] = None,
    split: Annotated[
        str | None, typer.Option("--split", help="calibration (default) or report.")
    ] = None,
    cases: Annotated[
        str | None, typer.Option("--cases", help="all (default), pilot, or final.")
    ] = None,
    judge: Annotated[
        str | None, typer.Option("--judge", help="routine (default), final, or none.")
    ] = None,
    resume: Annotated[
        str | None, typer.Option("--resume", help="ID of an unfinished run to continue.")
    ] = None,
    confirm_paid: Annotated[
        bool, typer.Option("--confirm-paid", help="Allow paid calls. Without it, only plan.")
    ] = False,
    json_output: Annotated[
        bool, typer.Option("--json", help="Print the result as a single JSON object.")
    ] = False,
) -> None:
    """Generate and judge the answers of one system. PAID: needs --confirm-paid."""
    options = eval_command.EvalOptions(
        system, split, cases, judge, resume, confirm_paid, json_output
    )
    settings = _load_settings()
    _configure_output(settings.log_level)
    clients = Clients(
        cost_guard=_create_cost_guard,
        retriever=_open_retriever,
        llm=_create_llm_client,
        transport=_create_evaluation_transport,
    )
    try:
        eval_command.run_command(options, settings, clients)
    except eval_command.InvalidEvaluationError as error:
        _fail_invalid(str(error))
    except (
        eval_command.FailedEvaluationError,
        UnauthorizedContextError,
        JudgeUnavailableError,
        CorpusError,
        ModelFilesError,
        VectorStoreError,
        RerankerError,
        EvaluationStoreError,
        CostLedgerError,
        BudgetExceededError,
        GenerationError,
    ) as error:
        _fail(str(error))
    except KeyboardInterrupt:
        _fail("interrupted; use `rag eval --resume` with the run ID to continue")
    except Exception as error:
        # The message of an unexpected error could quote the corpus.
        _LOGGER.exception("eval.failed")
        _fail(type(error).__name__)


@app.command(name="eval-report")
def evaluation_report(
    rag: Annotated[str, typer.Option("--rag", help="ID of the main RAG run.")],
    baseline: Annotated[str, typer.Option("--baseline", help="ID of the main baseline run.")],
    final_rag: Annotated[
        str | None, typer.Option("--final-rag", help="ID of the RAG run with the final judge.")
    ] = None,
    final_baseline: Annotated[
        str | None,
        typer.Option("--final-baseline", help="ID of the baseline run with the final judge."),
    ] = None,
) -> None:
    """Compare stored runs in a JSON and a Markdown file ($0, no network)."""
    settings = _load_settings()
    _configure_output(settings.log_level)
    try:
        pricing = load_pricing(settings.budget.pricing_file)
        store = EvaluationStore(settings.evaluation.store_path)
        if not store.exists():
            raise ReportError(f"{store.path}: there are no stored runs")
        runs = load_runs(
            store,
            rag=rag,
            baseline=baseline,
            final_rag=final_rag,
            final_baseline=final_baseline,
        )
        report = build_report(runs, pricing)
        paths = write_report(report, settings.evaluation.reports_dir)
    except PricingError as error:
        _fail_invalid(f"Pricing: {error}")
    except ReportError as error:
        _fail_invalid(str(error))
    except EvaluationStoreError as error:
        _fail(str(error))
    except OSError as error:
        _fail(f"cannot write the report ({type(error).__name__})")
    for path in paths:
        typer.echo(path)
    if report.blocked:
        _fail("a blocking threshold did not pass; see the report")


@app.command(name="budget")
def budget_status(
    json_output: Annotated[
        bool, typer.Option("--json", help="Print budget summary as a single JSON object.")
    ] = False,
    release_stale: Annotated[
        bool,
        typer.Option(
            "--release-stale",
            help="Record the reservations older than one hour as estimated spend. "
            "This does not restore the budget.",
        ),
    ] = False,
) -> None:
    """Show cumulative spend, reservations, remaining budget, and warning status."""
    settings = _load_settings()
    _configure_output(settings.log_level)
    try:
        pricing = load_pricing(settings.budget.pricing_file)
    except PricingError as error:
        _fail_invalid(f"Pricing: {error}")

    cost_guard = _create_cost_guard(settings, pricing)
    try:
        if release_stale:
            _print_released(cost_guard.release_stale(), json_output=json_output)
            return
        summary = cost_guard.budget_summary()
    except CostLedgerError as error:
        _fail(str(error))

    if json_output:
        payload = {
            "spent_usd": summary.spent_usd,
            "remaining_usd": summary.remaining_usd,
            "max_budget_usd": summary.max_budget_usd,
            "max_cost_per_query_usd": summary.max_cost_per_query_usd,
            "warn_threshold_ratio": summary.warn_threshold_ratio,
            "warning": summary.warning,
            "call_count": summary.call_count,
            "estimated_call_count": summary.estimated_call_count,
            "reserved_usd": summary.reserved_usd,
            "reserved_call_count": summary.reserved_call_count,
        }
        typer.echo(json.dumps(payload, allow_nan=False))
    else:
        warning_str = "true" if summary.warning else "false"
        typer.echo(
            f"spent=${summary.spent_usd:.6f} reserved=${summary.reserved_usd:.6f} "
            f"remaining=${summary.remaining_usd:.6f} "
            f"limit=${summary.max_budget_usd:.2f} "
            f"per_query_cap=${summary.max_cost_per_query_usd:.2f} "
            f"warn_at={int(round(summary.warn_threshold_ratio * 100))}% "
            f"warning={warning_str} calls={summary.call_count} "
            f"estimated_calls={summary.estimated_call_count} "
            f"reserved_calls={summary.reserved_call_count}"
        )


def _print_released(released: ReleasedReservations, *, json_output: bool) -> None:
    if json_output:
        payload = {"released_call_count": released.call_count, "released_usd": released.cost_usd}
        typer.echo(json.dumps(payload, allow_nan=False))
        return
    typer.echo(
        f"released_calls={released.call_count} released=${released.cost_usd:.6f}\n"
        "A release records the estimates as spend. It does not restore the budget."
    )


@app.command(name="stats")
def show_stats(
    days: Annotated[
        int | None, typer.Option("--days", help="Include only the last N days. Default: all.")
    ] = None,
    json_output: Annotated[
        bool, typer.Option("--json", help="Print the metrics as a single JSON object.")
    ] = False,
) -> None:
    """Show latency, cost, and outcome rates of the stored `rag ask` requests."""
    if days is not None and not 1 <= days <= MAXIMUM_DAYS:
        _fail_invalid(f"--days must be between 1 and {MAXIMUM_DAYS}")
    settings = _load_settings()
    _configure_output(settings.log_level)
    try:
        budget = _create_cost_guard(settings, load_pricing(settings.budget.pricing_file))
        summary = budget.budget_summary()
        result = stats.load_stats(EvaluationStore(settings.evaluation.store_path), days)
    except PricingError as error:
        _fail_invalid(f"Pricing: {error}")
    except (CostLedgerError, EvaluationStoreError) as error:
        _fail(str(error))
    typer.echo((stats.format_json if json_output else stats.format_text)(result, summary))


def _create_cost_guard(settings: Settings, pricing: PricingTable) -> CostGuard:
    return CostGuard(
        pricing=pricing,
        ledger_path=settings.budget.ledger_path,
        max_budget_usd=settings.budget.max_budget_usd,
        max_cost_per_query_usd=settings.budget.max_cost_per_query_usd,
        warn_threshold_ratio=settings.budget.warn_threshold_ratio,
    )


@app.command(name="ask")
def ask_question(
    question: Annotated[str, typer.Argument(help="Question in Spanish or English.")],
    role: Annotated[
        Role,
        typer.Option("--role", help="Demo RBAC role (viewer, sales, hr, admin)."),
    ] = Role.VIEWER,
    as_of: Annotated[
        str | None,
        typer.Option("--as-of", help="Optional reference date (YYYY-MM-DD) for temporal queries."),
    ] = None,
    no_cache: Annotated[
        bool,
        typer.Option("--no-cache", help="Bypass response cache lookup and write."),
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Print the response as a single JSON object."),
    ] = False,
) -> None:
    """Answer a question with role-filtered retrieval, native citations, and budget guard."""
    # Step 1: CLI arguments and configuration.
    if not question.strip():
        _fail_invalid("question must not be blank")
    as_of_date = _parse_as_of(as_of)
    settings = _load_settings()
    _configure_output(settings.log_level)

    # Step 2: Query sanitization & prompt-injection guardrail.
    try:
        cleaned = validate_query(question, max_chars=settings.security.max_query_chars)
    except GuardrailError as error:
        _fail_invalid(str(error))

    # Step 3: Pricing table + configured model check.
    try:
        pricing = load_pricing(settings.budget.pricing_file)
    except PricingError as error:
        _fail_invalid(f"Pricing: {error}")
    if not pricing.has_model(settings.generation.model):
        _fail_invalid(f"Pricing: generation.model is not defined in {settings.budget.pricing_file}")

    # Step 4: API key fail-fast before any model load, Qdrant call, or HTTP call.
    api_key = (
        settings.anthropic_api_key.get_secret_value().strip()
        if settings.anthropic_api_key is not None
        else ""
    )
    if not api_key:
        _fail("ANTHROPIC_API_KEY is not set; add it to .env or the environment")

    # Steps 5-8: Ledger check, cache lookup before model load, then retrieval + generation on miss.
    cost_guard = _create_cost_guard(settings, pricing)
    client = None
    try:
        spent = cost_guard.total_spent()
        cost_guard.check_writable()

        encoder_cfg = dense.get_encoder_config(settings.embedding.model)
        embedder_spec = model_files.get_spec(settings.embedding.model)
        client = qdrant_store.create_client(settings.qdrant)
        store = QdrantStore(
            client,
            settings.qdrant,
            dimension=encoder_cfg.dimension,
            collection_slug=encoder_cfg.collection_slug,
        )

        cache: ResponseCache | None = None
        cache_key: str | None = None
        cache_degraded = False
        result: AnswerResult | None = None

        if settings.resilience.cache.enabled and not no_cache:
            cache = SqliteResponseCache(
                settings.resilience.cache.path,
                max_entries=settings.resilience.cache.max_entries,
            )
            prompt_tpl = get_prompt(settings.generation.prompt_version)
            index_state_hash = compute_index_state_hash(store.point_ids())
            cache_key = build_cache_key(
                query_hash=hash_query(cleaned),
                role=role,
                model_id=settings.generation.model,
                prompt_version=prompt_tpl.version,
                prompt_sha256=prompt_tpl.sha256,
                index_state_hash=index_state_hash,
                retrieval_mode=settings.retrieval.mode,
                embedder_model=embedder_spec.model_id,
                top_k=settings.retrieval.top_k,
                min_score=settings.retrieval.dense_min_score(settings.embedding.model),
                rrf_k=settings.retrieval.rrf_k,
                prefetch_limit=settings.retrieval.prefetch_limit,
                reranker_enabled=settings.retrieval.reranker.enabled,
                reranker_model=settings.retrieval.reranker.model,
                reranker_candidates=settings.retrieval.reranker.candidates,
                reranker_min_score=settings.retrieval.reranker.min_score,
                as_of_date=as_of_date,
            )
            t_cache = time.perf_counter()
            try:
                cached_hit = cache.get(cache_key)
            except (sqlite3.Error, OSError) as error:
                _LOGGER.warning("cache.error", error_type=type(error).__name__)
                cache_degraded = True
                cached_hit = None
            if cached_hit is not None:
                result = build_cached_answer_result(
                    cached_hit,
                    role=role,
                    budget_spent_usd=spent,
                    budget_limit_usd=settings.budget.max_budget_usd,
                    budget_warn_threshold_ratio=settings.budget.warn_threshold_ratio,
                    duration_ms=(time.perf_counter() - t_cache) * 1000.0,
                )

        if result is None:
            tokenizer, embedder = _create_encoder(
                settings.embedding.cache_dir, settings.embedding.model
            )
            embedder.load()
            if tokenizer.count_query_input(cleaned) > tokenizer.max_input_tokens:
                _fail_invalid(f"question exceeds the limit of {tokenizer.max_input_tokens} tokens")

            reranker_obj: Reranker | None = None
            force_degraded = False
            if settings.retrieval.reranker.enabled:
                try:
                    reranker_obj = _create_reranker(
                        settings.embedding.cache_dir, settings.retrieval.reranker.model
                    )
                    reranker_obj.load()
                except (ModelFilesError, RerankerError) as error:
                    _LOGGER.warning(
                        "retrieval.reranker_degraded",
                        role=role.value,
                        mode=settings.retrieval.mode,
                        error_type=type(error).__name__,
                        degraded=True,
                    )
                    reranker_obj = None
                    force_degraded = True

            retriever = HybridRetriever(
                embedder,
                store,
                mode=settings.retrieval.mode,
                rrf_k=settings.retrieval.rrf_k,
                prefetch_limit=settings.retrieval.prefetch_limit,
                reranker=reranker_obj,
                reranker_candidates=settings.retrieval.reranker.candidates,
                reranker_timeout_seconds=settings.retrieval.reranker.timeout_seconds,
                force_degraded=force_degraded,
            )
            llm = _create_llm_client(settings=settings, api_key=api_key, cost_guard=cost_guard)
            result = answer_question(
                cleaned,
                role,
                retriever=retriever,
                llm=llm,
                top_k=settings.retrieval.top_k,
                min_score=settings.retrieval.dense_min_score(settings.embedding.model),
                reranker_min_score=settings.retrieval.reranker.min_score,
                budget_spent_usd=spent,
                budget_limit_usd=settings.budget.max_budget_usd,
                budget_warn_threshold_ratio=settings.budget.warn_threshold_ratio,
                as_of_date=as_of_date,
                cache=cache,
                cache_key=cache_key,
                cache_ttl_seconds=settings.resilience.cache.ttl_seconds,
                cache_degraded=cache_degraded,
                max_query_chars=settings.security.max_query_chars,
            )
    except typer.Exit:
        raise
    except (
        ModelFilesError,
        VectorStoreError,
        BudgetExceededError,
        CircuitOpenError,
        GenerationError,
        CostLedgerError,
    ) as error:
        _save_trace(settings, _failure_trace(settings, role, cleaned, error))
        _fail(str(error))
    except KeyboardInterrupt:
        _fail("interrupted")
    except Exception as error:
        _LOGGER.exception("ask.failed")
        _fail(type(error).__name__)
    finally:
        if client is not None:
            client.close()

    try:
        if json_output:
            typer.echo(json.dumps(_serialize_answer(result), allow_nan=False))
        else:
            typer.echo(_format_answer(result, settings.budget.warn_threshold_ratio))
    finally:
        _save_trace(settings, _answer_trace(result, cleaned))


def _answer_trace(result: AnswerResult, question: str) -> Trace:
    usage = result.usage
    return Trace(
        role=result.role.value,
        language=result.language or detect_language(question),
        model=result.model,
        prompt_version=result.prompt_version,
        abstained=result.abstained,
        degraded=result.degraded,
        cached=result.cached,
        retrieved_count=result.retrieved_count,
        citation_count=len(result.citations),
        input_tokens=usage.input_tokens if usage is not None else None,
        output_tokens=usage.output_tokens if usage is not None else None,
        cache_write_tokens=usage.cache_creation_input_tokens if usage is not None else None,
        cache_read_tokens=usage.cache_read_input_tokens if usage is not None else None,
        cost_usd=result.cost_usd,
        retrieval_ms=None if result.cached else result.retrieval_ms,
        generation_ms=result.generation_ms,
    )


def _failure_trace(settings: Settings, role: Role, question: str, error: Exception) -> Trace:
    return Trace(
        role=role.value,
        language=detect_language(question),
        model=settings.generation.model,
        prompt_version=settings.generation.prompt_version,
        error_type=type(error).__name__,
    )


def _save_trace(settings: Settings, trace: Trace) -> None:
    """Store the trace. A failure is only logged, because the user already has a result."""
    if not settings.evaluation.trace_enabled:
        return
    try:
        EvaluationStore(settings.evaluation.store_path).save_trace(trace)
    except EvaluationStoreError as error:
        _LOGGER.warning("trace.error", error_type=type(error).__name__)


def _parse_as_of(value: str | None) -> date | None:
    if value is None:
        return None
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        _fail_invalid("invalid --as-of date; expected YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError:
        _fail_invalid("invalid --as-of date; expected YYYY-MM-DD")


def _create_llm_client(
    *,
    settings: Settings,
    api_key: str,
    cost_guard: CostGuard,
    reservations: CallReservations | None = None,
) -> LLMClient:
    return AnthropicClient(
        api_key=api_key,
        model=settings.generation.model,
        api_base_url=str(settings.generation.api_base_url),
        api_version=settings.generation.api_version,
        timeout_seconds=settings.generation.timeout_seconds,
        max_output_tokens=settings.generation.max_output_tokens,
        cost_guard=cost_guard,
        prompt_version=settings.generation.prompt_version,
        retry_policy=_create_retry_policy(settings),
        circuit_breaker=_create_circuit_breaker(settings),
        reservations=reservations,
    )


def _create_evaluation_transport(
    *,
    settings: Settings,
    api_key: str,
    cost_guard: CostGuard,
    reservations: CallReservations,
) -> AnthropicTransport:
    """Return the transport of the baseline and the judge, which need more time than `ask`."""
    return AnthropicTransport(
        api_key=api_key,
        api_base_url=str(settings.generation.api_base_url),
        api_version=settings.generation.api_version,
        timeout_seconds=settings.evaluation.timeout_seconds,
        cost_guard=cost_guard,
        reservations=reservations,
        retry_policy=_create_retry_policy(settings),
        circuit_breaker=_create_circuit_breaker(settings),
    )


def _create_retry_policy(settings: Settings) -> RetryPolicy:
    retry = settings.resilience.retry
    return RetryPolicy(
        max_attempts=retry.max_attempts,
        base_delay_seconds=retry.base_delay_seconds,
        max_delay_seconds=retry.max_delay_seconds,
        jitter_ratio=retry.jitter_ratio,
    )


def _create_circuit_breaker(settings: Settings) -> CircuitBreaker:
    breaker = settings.resilience.circuit_breaker
    return CircuitBreaker(
        component="anthropic",
        failure_threshold=breaker.failure_threshold,
        recovery_timeout_seconds=breaker.recovery_timeout_seconds,
        half_open_max_calls=breaker.half_open_max_calls,
    )


@contextmanager
def _open_retriever(settings: Settings) -> Iterator[tuple[HybridRetriever, str]]:
    """Return the configured retriever and the hash of its index, which must not be empty."""
    client = qdrant_store.create_client(settings.qdrant)
    try:
        _, embedder = _create_encoder(settings.embedding.cache_dir, settings.embedding.model)
        store = QdrantStore(
            client,
            settings.qdrant,
            dimension=embedder.dimension,
            collection_slug=embedder.collection_slug,
        )
        points = store.point_ids()
        if not points:
            raise VectorStoreError("the index is empty; run `rag ingest` first")
        embedder.load()
        config = settings.retrieval
        reranker: Reranker | None = None
        if config.reranker.enabled:
            reranker = _create_reranker(settings.embedding.cache_dir, config.reranker.model)
            reranker.load()
        retriever = HybridRetriever(
            embedder,
            store,
            mode=config.mode,
            rrf_k=config.rrf_k,
            prefetch_limit=config.prefetch_limit,
            reranker=reranker,
            reranker_candidates=config.reranker.candidates,
            reranker_timeout_seconds=config.reranker.timeout_seconds,
        )
        yield retriever, compute_index_state_hash(points)
    finally:
        client.close()


def _serialize_answer(result: AnswerResult) -> dict[str, object]:
    return {
        "answer": result.answer,
        "abstained": result.abstained,
        "citations": [
            {
                "chunk_id": str(c.chunk_id),
                "doc_id": c.doc_id,
                "section": c.section,
                "cited_text": c.cited_text,
            }
            for c in result.citations
        ],
        "role": result.role.value,
        "model": result.model,
        "prompt_version": result.prompt_version,
        "cost_usd": result.cost_usd,
        "budget_spent_usd": result.budget_spent_usd,
        "budget_limit_usd": result.budget_limit_usd,
        "input_tokens": result.usage.input_tokens if result.usage is not None else None,
        "output_tokens": result.usage.output_tokens if result.usage is not None else None,
        "retrieval_ms": result.retrieval_ms,
        "generation_ms": result.generation_ms,
        "degraded": result.degraded,
        "cached": result.cached,
        "budget_warning": result.budget_warning,
    }


def _format_answer(result: AnswerResult, warn_threshold_ratio: float = 0.80) -> str:
    lines = [result.answer]
    for index, citation in enumerate(result.citations, start=1):
        quote = " ".join(citation.cited_text.splitlines())
        lines.append(f'[{index}] {citation.doc_id} ({citation.section}): "{quote}"')
    abstained = "true" if result.abstained else "false"
    suffixes = ""
    if result.cached:
        suffixes += " cached=true"
    if result.degraded:
        suffixes += " degraded=true"
    if result.budget_warning:
        pct = int(round(warn_threshold_ratio * 100))
        suffixes += f" WARNING budget>={pct}%"
    lines.append(
        f"role={result.role.value} model={result.model} abstained={abstained} "
        f"cost=${result.cost_usd:.6f} "
        f"budget=${result.budget_spent_usd:.6f}/${result.budget_limit_usd:.2f}"
        f"{suffixes}"
    )
    return "\n".join(lines)


def _create_encoder(
    cache_dir: Path, model_key: str = DEFAULT_MODEL_KEY
) -> tuple[Tokenizer, Embedder]:
    return dense.create_encoder(cache_dir, model_key)


def _create_reranker(cache_dir: Path, model_key: str) -> Reranker:
    return OnnxCrossEncoderReranker(cache_dir, model_key)


def _load_settings() -> Settings:
    try:
        return load_settings()
    except SettingsError as error:
        typer.echo(f"FAIL Configuration:\n{error}", err=True)
        raise typer.Exit(EXIT_INVALID_CONFIGURATION) from None


def _fail(cause: str) -> NoReturn:
    typer.echo(f"FAIL {cause}", err=True)
    raise typer.Exit(EXIT_FAILED_CHECK) from None


def _fail_invalid(cause: str) -> NoReturn:
    typer.echo(f"FAIL {cause}", err=True)
    raise typer.Exit(EXIT_INVALID_CONFIGURATION) from None


def _configure_output(level: str) -> None:
    """Send logs and warnings to stderr as redacted JSON.

    Libraries log each request at INFO, which would hide the errors of a command. Their records
    below WARNING are written only at the DEBUG level.
    """
    configure_logging(level)
    logging.captureWarnings(True)
    if level != "DEBUG":
        for handler in logging.getLogger().handlers:
            handler.addFilter(
                lambda record: (
                    record.levelno >= logging.WARNING or record.name.startswith("rag_system")
                )
            )


class _CheckError(Exception):
    """A failed check. The message holds the cause and a suggested command."""


def _check_python() -> str:
    version = platform.python_version()
    if not version.startswith(f"{REQUIRED_PYTHON}."):
        raise _CheckError(f"found {version}, required {REQUIRED_PYTHON}.x; run `make setup`")
    return version


def _check_qdrant(settings: QdrantSettings) -> str:
    """Return the server version, or fail within the configured timeout.

    The timeouts of httpx apply to each read, so a slow server could exceed them many times.
    The probe runs in a daemon thread, which also bounds the name resolution and does not
    delay the exit of the process.
    """
    results: queue.SimpleQueue[str | _CheckError] = queue.SimpleQueue()

    def run() -> None:
        try:
            results.put(_probe_qdrant(settings))
        except _CheckError as error:
            results.put(error)
        except Exception as error:
            results.put(_CheckError(f"{type(error).__name__}; run `{LOGS_COMMAND}`"))

    threading.Thread(target=run, daemon=True).start()
    try:
        result = results.get(timeout=settings.timeout_seconds)
    except queue.Empty:
        raise _no_answer(settings) from None
    if isinstance(result, _CheckError):
        raise result
    return result


def _probe_qdrant(settings: QdrantSettings) -> str:
    try:
        # Without `trust_env`, a proxy variable cannot divert the request.
        with httpx.Client(
            base_url=str(settings.url), timeout=settings.timeout_seconds, trust_env=False
        ) as client:
            ready = client.get("/readyz")
            if ready.status_code != httpx.codes.OK:
                raise _CheckError(f"not ready (HTTP {ready.status_code}); run `{LOGS_COMMAND}`")
            version = _parse_version(client.get("/"))
    except httpx.TimeoutException:
        raise _no_answer(settings) from None
    except httpx.ConnectError:
        address = f"{settings.url.host}:{settings.url.port}"
        raise _CheckError(f"cannot connect to {address}; run `{START_COMMAND}`") from None

    text = ".".join(map(str, version))
    if version < MINIMUM_QDRANT:
        minimum = ".".join(map(str, MINIMUM_QDRANT))
        raise _CheckError(f"found {text}, required {minimum} or later; run `{START_COMMAND}`")
    return text


def _parse_version(response: httpx.Response) -> tuple[int, ...]:
    try:
        content = response.json()
    except ValueError:
        content = None
    version = content.get("version") if isinstance(content, dict) else None
    # Only the numbers are shown, because the text comes from an unverified server.
    match = _VERSION.match(version) if isinstance(version, str) else None
    if match is None:
        raise _CheckError(f"not a Qdrant answer; check `qdrant.url`, then run `{START_COMMAND}`")
    return tuple(int(part) for part in match.groups())


def _no_answer(settings: QdrantSettings) -> _CheckError:
    return _CheckError(f"no answer in {settings.timeout_seconds:g} s; run `{LOGS_COMMAND}`")
