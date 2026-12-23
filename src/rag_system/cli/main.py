"""The `rag` command."""

import platform
import queue
import re
import threading

import httpx
import typer

from rag_system.config import QdrantSettings, SettingsError, load_settings

REQUIRED_PYTHON = "3.12"
MINIMUM_QDRANT = (1, 15, 3)
START_COMMAND = "docker compose up -d --wait"
LOGS_COMMAND = "docker compose logs qdrant"

_VERSION = re.compile(r"(\d{1,5})\.(\d{1,5})\.(\d{1,5})", re.ASCII)

EXIT_FAILED_CHECK = 1
EXIT_INVALID_CONFIGURATION = 2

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

    try:
        settings = load_settings()
    except SettingsError as error:
        typer.echo(f"FAIL Configuration:\n{error}", err=True)
        raise typer.Exit(EXIT_INVALID_CONFIGURATION) from None
    typer.echo("OK Configuration")

    try:
        typer.echo(f"OK Qdrant {_check_qdrant(settings.qdrant)}")
    except _CheckError as error:
        healthy = False
        typer.echo(f"FAIL Qdrant: {error}")

    if not healthy:
        raise typer.Exit(EXIT_FAILED_CHECK)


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
