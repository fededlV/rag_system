"""Helpers for the tests of the HTTP service."""

import asyncio
import io
import json
import logging
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any
from unittest.mock import patch

from fastapi import FastAPI
from starlette.types import Message

from rag_system.observability.telemetry import configure_logging

JSON = ((b"content-type", b"application/json"),)


@contextmanager
def captured_logs() -> Iterator[io.StringIO]:
    """Capture the log lines of the service, and restore the handlers of pytest."""
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    stream = io.StringIO()
    try:
        with patch.object(sys, "stderr", stream):
            configure_logging("DEBUG")
        yield stream
    finally:
        root.handlers[:] = handlers
        root.setLevel(level)


def events(stream: io.StringIO, name: str) -> list[dict[str, Any]]:
    lines = [json.loads(line) for line in stream.getvalue().splitlines()]
    return [line for line in lines if line["event"] == name]


async def call(
    app: FastAPI,
    path: str,
    *,
    method: str = "POST",
    headers: Sequence[tuple[bytes, bytes]] = JSON,
    chunks: Sequence[bytes] = (b"",),
) -> tuple[int, dict[str, str], bytes, int]:
    """Send a request as a server would; return status, headers, body, and chunks read.

    Without chunks, the client disconnects before it sends the body.
    """
    read = 0
    sent: list[Message] = []

    async def receive() -> Message:
        nonlocal read
        if not chunks:
            return {"type": "http.disconnect"}
        if read == len(chunks):
            await asyncio.Event().wait()
        read += 1
        more = read < len(chunks)
        return {"type": "http.request", "body": chunks[read - 1], "more_body": more}

    async def send(message: Message) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "scheme": "http",
        "method": method,
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": list(headers),
        "client": ("127.0.0.1", 1),
        "server": ("127.0.0.1", 8000),
    }
    await app(scope, receive, send)
    start = sent[0]
    body = b"".join(message.get("body", b"") for message in sent[1:])
    response_headers = {name.decode(): value.decode() for name, value in start["headers"]}
    return start["status"], response_headers, body, read
