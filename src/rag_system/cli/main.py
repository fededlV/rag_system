"""The `rag` command."""

import json
import logging
import platform
import queue
import re
import threading
from pathlib import Path
from typing import Annotated, NoReturn, cast

import httpx
import typer

from rag_system.config import QdrantSettings, Settings, SettingsError, load_settings
from rag_system.domain.errors import CorpusError, VectorStoreError
from rag_system.domain.ports import Embedder, Tokenizer
from rag_system.evaluation.dataset import DatasetError, load_dataset
from rag_system.evaluation.ir_metrics import MetricSummary
from rag_system.evaluation.retrieval_runner import (
    SplitRetrievalReport,
    SplitSelection,
    evaluate_dense_retrieval,
)
from rag_system.ingestion.pipeline import ingest
from rag_system.observability.telemetry import configure_logging, get_logger
from rag_system.retrieval import model_files, qdrant_store
from rag_system.retrieval.dense import E5Embedder, E5Tokenizer
from rag_system.retrieval.model_files import ModelFilesError
from rag_system.retrieval.qdrant_store import QdrantStore

REQUIRED_PYTHON = "3.12"
MINIMUM_QDRANT = (1, 15, 3)
START_COMMAND = "docker compose up -d --wait"
LOGS_COMMAND = "docker compose logs qdrant"

_VERSION = re.compile(r"(\d{1,5})\.(\d{1,5})\.(\d{1,5})", re.ASCII)

EXIT_FAILED_CHECK = 1
EXIT_INVALID_CONFIGURATION = 2

_LOGGER = get_logger("rag_system.cli")

app = typer.Typer(no_args_is_help=True, pretty_exceptions_show_locals=False)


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
def download_models() -> None:
    """Download the files of the embedding model, unless they are already installed."""
    settings = _load_settings()
    _configure_output(settings.log_level)
    cache_dir = settings.embedding.cache_dir
    try:
        downloaded = model_files.download_models(cache_dir)
    except ModelFilesError as error:
        _fail(str(error))
    except KeyboardInterrupt:
        _fail("interrupted; the downloaded files were discarded")
    action = "downloaded to" if downloaded else "already installed in"
    typer.echo(f"OK Model files {action} {model_files.model_directory(cache_dir)}")


@app.command(name="ingest")
def ingest_corpus() -> None:
    """Index the corpus in Qdrant. Documents that did not change are skipped."""
    settings = _load_settings()
    _configure_output(settings.log_level)
    client = qdrant_store.create_client(settings.qdrant)
    try:
        store = QdrantStore(client, settings.qdrant)
        tokenizer, embedder = _create_encoder(settings.embedding.cache_dir)
        report = ingest(
            settings.corpus_dir,
            chunking=settings.chunking,
            tokenizer=tokenizer,
            embedder=embedder,
            store=store,
        )
    except CorpusError as error:
        _fail(f"Corpus:\n{error}\nNothing was written. Correct it and run `rag ingest` again")
    except (ModelFilesError, VectorStoreError) as error:
        _fail(str(error))
    except KeyboardInterrupt:
        _fail("interrupted; run `rag ingest` again to complete the index")
    except Exception as error:
        # The message of an unexpected error could quote the corpus.
        _LOGGER.exception("ingest.failed")
        _fail(f"{type(error).__name__}; run `rag ingest` again to complete the index")
    finally:
        client.close()

    contracts = report.contracts
    typer.echo(
        f"added={report.added} updated={report.updated} removed={report.removed}"
        f" unchanged={report.unchanged} chunks={report.chunks} embedded={report.embedded}\n"
        f"contracts entity={contracts.entity}/{contracts.total}"
        f" product={contracts.product}/{contracts.total}"
        f" contract_date={contracts.contract_date}/{contracts.total}\n"
        f"collection={store.collection}\n"
        f"index_version={report.index_version}"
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
    json_output: Annotated[
        bool, typer.Option("--json", help="Print results as a single JSON object.")
    ] = False,
) -> None:
    """Measure dense retrieval IR metrics and verify zero RBAC leaks ($0 LLM cost)."""
    if split not in ("all", "calibration", "report"):
        _fail_invalid(f"invalid --split '{split}'; expected all, calibration, or report")
    if not (1 <= k <= 50):
        _fail_invalid(f"invalid --k {k}; expected an integer from 1 to 50")

    settings = _load_settings()
    _configure_output(settings.log_level)
    try:
        cases = load_dataset(dataset)
    except DatasetError as error:
        _fail_invalid(f"Dataset:\n{error}")

    client = qdrant_store.create_client(settings.qdrant)
    try:
        store = QdrantStore(client, settings.qdrant)
        _tokenizer, embedder = _create_encoder(settings.embedding.cache_dir)
        embedder.load()
        reports = evaluate_dense_retrieval(
            cases,
            embedder=embedder,
            store=store,
            k=k,
            split=cast(SplitSelection, split),
        )
    except DatasetError as error:
        _fail_invalid(f"Dataset: {error}")
    except (ModelFilesError, VectorStoreError) as error:
        _fail(str(error))
    except KeyboardInterrupt:
        _fail("interrupted")
    except Exception as error:
        _LOGGER.exception("eval_retrieval.failed")
        _fail(type(error).__name__)
    finally:
        client.close()

    if json_output:
        payload = {"k": k, "splits": {r.split: _serialize_split_report(r) for r in reports}}
        typer.echo(json.dumps(payload, allow_nan=False))
    else:
        for report in reports:
            typer.echo(_format_split_report(report))

    for report in reports:
        if report.chunks_checked == 0:
            _fail(f"split '{report.split}' returned 0 chunks; run `rag ingest` first")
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
        "overall": _serialize_summary(ev.overall),
        "by_language": {lang: _serialize_summary(s) for lang, s in ev.by_language.items()},
        "recall_gap": ev.recall_gap,
    }


def _format_split_report(report: SplitRetrievalReport) -> str:
    ev = report.evaluation
    o = ev.overall
    lines = [
        f"[{report.split}] cases={report.case_count} answer_cases={o.count} "
        f"chunks_checked={report.chunks_checked} rbac_leaks={report.rbac_leaks}",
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
    return "\n".join(lines)


def _create_encoder(cache_dir: Path) -> tuple[Tokenizer, Embedder]:
    tokenizer = E5Tokenizer(cache_dir)
    return tokenizer, E5Embedder(cache_dir, tokenizer)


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
