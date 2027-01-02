"""The `rag serve` command: checks, model loading, and the life of the Uvicorn process.

The web packages are imported only when it runs, so that the other commands do not load them.
"""

from __future__ import annotations

import os
import signal
import sys
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from types import FrameType
from typing import TYPE_CHECKING, Any

import typer

from rag_system.application.factories import (
    create_cost_guard,
    load_model_pricing,
    read_api_key,
)
from rag_system.application.query import QueryFactories, QueryPipeline
from rag_system.config import Settings
from rag_system.observability.telemetry import get_logger
from rag_system.security.api_keys import ApiKeyStore

if TYPE_CHECKING:
    import socket

    import uvicorn

# The time after the grace of the shutdown in which the process must end by itself.
EXIT_MARGIN_SECONDS = 1.0

_LOGGER = get_logger("rag_system.cli.serve")


class ServeError(Exception):
    """The service cannot start. The message is safe to print."""


def run(
    settings: Settings,
    factories: QueryFactories | None = None,
    *,
    shutdown_grace_seconds: float | None = None,
) -> None:
    """Serve until a signal, and then end the process with the code 0.

    It only returns by raising: `ServeError`, or the error of the part that is not usable.
    """
    pricing = load_model_pricing(settings)
    api_key = read_api_key(settings)
    if not api_key:
        raise ServeError("ANTHROPIC_API_KEY is not set; add it to .env or the environment")
    if not any(key.active for key in ApiKeyStore(settings.api.keys_path).load()):
        _LOGGER.warning("api.no_active_keys")
    cost_guard = create_cost_guard(settings, pricing)
    cost_guard.check_usable()

    from rag_system.api.app import SHUTDOWN_GRACE_SECONDS, create_app

    grace = SHUTDOWN_GRACE_SECONDS if shutdown_grace_seconds is None else shutdown_grace_seconds
    pipeline = QueryPipeline(settings, api_key=api_key, cost_guard=cost_guard, factories=factories)
    try:
        app = create_app(settings, pipeline, shutdown_grace_seconds=grace)
        pipeline.load()

        def begin_shutdown() -> None:
            app.state.shutdown_started = time.monotonic()

        server = _create_server(app, settings, grace, begin_shutdown)
        try:
            server.run()
        except SystemExit:
            # Uvicorn exits this way, with its own code, if it cannot listen.
            if server.started:
                raise
            raise ServeError(
                "cannot listen on the address of api.host and api.port; it may be in use"
            ) from None
        _leave()
    finally:
        pipeline.close()


def _create_server(
    app: Callable[..., Any],
    settings: Settings,
    grace_seconds: float,
    begin_shutdown: Callable[[], None],
) -> uvicorn.Server:
    import uvicorn

    host, port = settings.api.host, settings.api.port
    address = f"http://{f'[{host}]' if ':' in host else host}:{port}"
    stopping = threading.Event()

    class Server(uvicorn.Server):
        async def startup(self, sockets: list[socket.socket] | None = None) -> None:
            await super().startup(sockets=sockets)
            typer.echo(f"Listening on {address}")

        def handle_exit(self, sig: int, frame: FrameType | None) -> None:
            if not stopping.is_set():
                begin_shutdown()
                stopping.set()
            super().handle_exit(sig, frame)

    server = Server(
        uvicorn.Config(
            app,
            host=host,
            port=port,
            workers=1,
            ws="none",
            lifespan="on",
            # Every record goes to the redacted handler of the process.
            log_config=None,
            access_log=False,
            proxy_headers=False,
            server_header=False,
            timeout_graceful_shutdown=int(grace_seconds),
        )
    )
    # Uvicorn restores the previous handlers at the end and raises the signal again, which by
    # default would end the process with the code of the signal.
    for number in (signal.SIGINT, signal.SIGTERM):
        signal.signal(number, server.handle_exit)

    def limit_shutdown() -> None:
        """End the process even if the event loop waits for a thread that is blocked."""
        stopping.wait()
        time.sleep(grace_seconds + EXIT_MARGIN_SECONDS)
        _leave()

    # It starts now, because a signal handler cannot start a thread safely.
    threading.Thread(target=limit_shutdown, name="rag-shutdown", daemon=True).start()
    return server


def _leave() -> None:
    """End the process with the code 0, without waiting for the threads that are blocked.

    The normal exit waits for some of them, and can abort if another one runs native code. An
    interrupted paid call keeps its reservation.
    """
    for stream in (sys.stdout, sys.stderr):
        with suppress(OSError, ValueError):
            stream.flush()
    os._exit(0)
