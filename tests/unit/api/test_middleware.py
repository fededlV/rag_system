"""Request ID, body limit, request log, and access hook (S1.2, S8.3, S8.4, S8.5)."""

import asyncio
import json
import subprocess
import sys
from collections.abc import Iterator, MutableMapping
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID

import pytest
from fastapi import APIRouter, FastAPI, Query, Request
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict

from rag_system.api.app import create_app
from rag_system.api.errors import ApiError
from rag_system.api.middleware import ServiceRoute, request_context
from rag_system.config import load_settings
from rag_system.domain.models import Role
from rag_system.observability.telemetry import get_logger
from tests.unit.api import JSON, call, captured_logs, events

MARKER = "marker_7c1e"
LIMIT = 1024


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str


class Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    limit: int = 50


@pytest.fixture
def app(workdir: Path, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    monkeypatch.setenv("RAG_API__MAX_BODY_BYTES", str(LIMIT))
    app = create_app(load_settings())
    router = APIRouter(prefix="/test", route_class=ServiceRoute)

    @router.post("/body")
    def body(body: Body) -> dict[str, int]:
        get_logger("rag_system.test").info("test.worker")
        return {"length": len(body.question)}

    @router.post("/no-body")
    async def no_body() -> dict[str, bool]:
        return {"ok": True}

    @router.get("/items/{item}")
    def item(item: str, parameters: Annotated[Parameters, Query()]) -> dict[str, bool]:
        if item == "fail":
            raise RuntimeError(MARKER)
        return {"ok": True}

    app.include_router(router)
    return app


def question(size: int) -> bytes:
    """A valid body with an exact size in bytes."""
    empty = len(json.dumps({"question": ""}))
    return json.dumps({"question": "a" * (size - empty)}).encode()


def length(value: int) -> tuple[bytes, bytes]:
    return (b"content-length", str(value).encode())


def code(body: bytes) -> object:
    return json.loads(body).get("code")


def test_importing_the_application_does_not_load_deepeval() -> None:
    script = "import sys, rag_system.api.app; print('deepeval' in sys.modules)"
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", script], capture_output=True, text=True, check=True
    )

    assert result.stdout.strip() == "False"


def test_framework_telemetry_cannot_be_enabled_from_the_environment(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It would export exception messages, which can hold a question."""
    monkeypatch.setenv("FASTAPI_OTEL_AUTO_CONFIGURE", "true")

    config = create_app(load_settings())._telemetry

    enabled = {name for name, value in config.items() if value}
    assert enabled == set()


# Request ID


def test_each_response_has_a_new_request_id(app: FastAPI) -> None:
    client = TestClient(app)
    headers = {"X-Request-ID": MARKER}

    responses = [client.get("/test/items/a", headers=headers) for _ in range(2)]

    ids = [response.headers["x-request-id"] for response in responses]
    assert ids[0] != ids[1]
    assert [str(UUID(value)) for value in ids] == ids
    assert {response.headers["cache-control"] for response in responses} == {"no-store"}


def test_concurrent_requests_do_not_mix_their_ids(app: FastAPI) -> None:
    barrier = asyncio.Barrier(8)

    @app.get("/test/wait/{name}")
    async def wait(request: Request, name: str) -> dict[str, str]:
        await barrier.wait()
        await asyncio.to_thread(get_logger("rag_system.test").info, "test.thread", component=name)
        await barrier.wait()
        return {"name": name, "id": request_context(request).request_id}

    async def main() -> list[tuple[int, dict[str, str], bytes, int]]:
        paths = [f"/test/wait/{index}" for index in range(8)]
        return await asyncio.gather(*(call(app, path, method="GET") for path in paths))

    with captured_logs() as stream:
        answers = asyncio.run(main())

    expected = {}
    for _, headers, body, _ in answers:
        answer = json.loads(body)
        assert answer["id"] == headers["x-request-id"]
        expected[answer["name"]] = answer["id"]
    assert len(set(expected.values())) == 8
    threads = events(stream, "test.thread")
    assert {line["fields"]["component"]: line["correlation_id"] for line in threads} == expected
    requests = events(stream, "api.request")
    assert {line["correlation_id"] for line in requests} == set(expected.values())


def test_a_synchronous_route_logs_the_request_id(app: FastAPI) -> None:
    with captured_logs() as stream:
        response = TestClient(app).post("/test/body", json={"question": "a"})

    [line] = events(stream, "test.worker")
    assert line["correlation_id"] == response.headers["x-request-id"]


# Body


@pytest.mark.parametrize("path", ["/test/body", "/test/no-body"])
@pytest.mark.parametrize("declared", [True, False])
def test_a_body_at_the_limit_is_accepted(app: FastAPI, path: str, declared: bool) -> None:
    body = question(LIMIT)
    headers = [*JSON, length(LIMIT)] if declared else JSON

    status, *_ = asyncio.run(call(app, path, headers=headers, chunks=[body[:500], body[500:]]))

    assert status == 200


@pytest.mark.parametrize("path", ["/test/body", "/test/no-body"])
@pytest.mark.parametrize(
    ("headers", "expected_read"),
    [
        ([length(LIMIT + 1)], 0),
        ([(b"content-length", b"9" * 5000)], 0),
        ([length(10)], 3),
        ([(b"content-length", b"-1")], 3),
        ([], 3),
    ],
    ids=["true", "huge", "false", "invalid", "absent"],
)
def test_a_larger_body_is_rejected_without_reading_it_all(
    app: FastAPI, path: str, headers: list[tuple[bytes, bytes]], expected_read: int
) -> None:
    chunks = [b"a" * 512] * 10

    status, _, body, read = asyncio.run(call(app, path, headers=[*JSON, *headers], chunks=chunks))

    assert (status, code(body)) == (413, "body_too_large")
    assert read == expected_read


@pytest.mark.parametrize(
    "value", [b"application/json", b"Application/JSON; charset=utf-8", b"application/json ;a=b"]
)
def test_json_content_types_are_accepted(app: FastAPI, value: bytes) -> None:
    headers = [(b"content-type", value)]

    status, *_ = asyncio.run(call(app, "/test/body", headers=headers, chunks=[question(50)]))

    assert status == 200


@pytest.mark.parametrize(
    "headers",
    [
        [],
        [(b"content-type", b"text/plain")],
        [(b"content-type", b"application/problem+json")],
        [(b"content-type", b"application/json"), (b"content-type", b"text/plain")],
    ],
    ids=["missing", "text", "suffix", "repeated"],
)
def test_other_content_types_are_rejected(app: FastAPI, headers: list[tuple[bytes, bytes]]) -> None:
    status, _, body, _ = asyncio.run(
        call(app, "/test/body", headers=headers, chunks=[question(50)])
    )

    assert (status, code(body)) == (415, "unsupported_media_type")


def test_a_client_that_disconnects_is_not_an_internal_error(app: FastAPI) -> None:
    with captured_logs() as stream:
        asyncio.run(call(app, "/test/body", chunks=[]))

    assert events(stream, "api.error") == []


# Access hook


def test_versioned_routes_are_closed_until_a_guard_authenticates(app: FastAPI) -> None:
    called = []

    @app.post("/v1/test")
    def protected(body: Body) -> None:
        called.append(body)

    # Invalid, oversized, and with a wrong type: the access check comes first.
    status, headers, body, read = asyncio.run(
        call(app, "/v1/test", headers=[length(10**6)], chunks=[b"{"] * 3)
    )

    assert (status, code(body), read) == (401, "unauthorized", 0)
    assert headers["www-authenticate"] == "Bearer"
    assert called == []


def test_the_guard_runs_after_routing_and_before_the_body(app: FastAPI) -> None:
    async def guard(request: Request) -> None:
        context = request_context(request)
        context.role, context.key_id = Role.VIEWER, "0a1b2c3d"
        raise ApiError("forbidden")

    app.state.guard = guard
    with captured_logs() as stream:
        denied = asyncio.run(call(app, "/test/body", chunks=[b"{"]))
        unknown = asyncio.run(call(app, "/test/other", chunks=[b"{"]))
        method = asyncio.run(call(app, "/test/body", method="GET"))

    assert [denied[0], unknown[0], method[0]] == [403, 404, 405]
    assert denied[3] == 0
    fields = [line["fields"] for line in events(stream, "api.request")]
    assert [(item["role"], item["key_id"]) for item in fields] == [
        ("viewer", "0a1b2c3d"),
        (None, None),
        (None, None),
    ]


# Request log


@pytest.mark.parametrize(
    ("method", "path", "expected"),
    [
        ("GET", f"/test/items/{MARKER}", ("/test/items/{item}", "GET", 200)),
        ("GET", "/test/items/fail", ("/test/items/{item}", "GET", 500)),
        ("DELETE", f"/test/items/{MARKER}", ("/test/items/{item}", "DELETE", 405)),
        ("GET", f"/{MARKER}", ("<unmatched>", "GET", 404)),
        (MARKER, f"/{MARKER}", ("<unmatched>", "<other>", 404)),
        (MARKER, "/test/items/a", ("/test/items/{item}", "<other>", 405)),
        ("GET", "/openapi.json", ("/openapi.json", "GET", 200)),
    ],
)
def test_each_request_logs_one_event(
    app: FastAPI, method: str, path: str, expected: tuple[str, str, int]
) -> None:
    with captured_logs() as stream:
        status, headers, _, _ = asyncio.run(call(app, path, method=method))

    [line] = events(stream, "api.request")
    fields = line["fields"]
    assert (fields["route"], fields["method"], fields["status_code"]) == expected
    assert status == expected[2]
    assert fields["duration_ms"] >= 0
    assert set(fields) == {"route", "method", "status_code", "duration_ms", "role", "key_id"}
    assert line["correlation_id"] == headers["x-request-id"]


def test_the_marker_is_in_no_log_line_or_error(app: FastAPI) -> None:
    client = TestClient(app, headers={"Authorization": f"Bearer {MARKER}", "X-Other": MARKER})
    with captured_logs() as stream:
        responses = [
            client.post("/test/body", json={"question": MARKER}),
            client.post("/test/body", json={"question": [MARKER]}),
            client.post("/test/body", json={MARKER: MARKER}),
            client.get(f"/test/items/{MARKER}", params={"limit": MARKER}),
            client.get(f"/test/items/{MARKER}", params={MARKER: MARKER}),
            client.get("/test/items/fail"),
            client.get(f"/{MARKER}", params={MARKER: MARKER}),
            client.request(MARKER, f"/{MARKER}"),
            client.request(MARKER, "/test/body"),
        ]

    statuses = [response.status_code for response in responses]
    assert statuses == [200, 422, 422, 422, 422, 500, 404, 404, 405]
    for response in responses:
        assert MARKER not in response.text
        assert MARKER not in str(response.headers)
    assert MARKER not in stream.getvalue()
    assert len(events(stream, "api.request")) == len(responses)


def test_an_error_after_the_start_of_the_response_is_contained(app: FastAPI) -> None:
    def broken() -> Iterator[bytes]:
        yield b"a"
        raise RuntimeError(MARKER)

    @app.get("/test/stream")
    def stream_route() -> StreamingResponse:
        return StreamingResponse(broken())

    with captured_logs() as stream:
        status, _, body, _ = asyncio.run(call(app, "/test/stream", method="GET"))

    assert (status, body) == (200, b"a")
    assert len(events(stream, "api.error")) == 1
    assert MARKER not in stream.getvalue()


def test_a_request_cancelled_by_the_shutdown_gets_a_problem(app: FastAPI) -> None:
    """Uvicorn cancels the requests that are still running when the grace ends."""
    sent: list[dict[str, Any]] = []

    async def scenario() -> None:
        started = asyncio.Event()

        @app.get("/test/blocked")
        async def blocked() -> None:
            started.set()
            await asyncio.Event().wait()

        async def receive() -> dict[str, Any]:
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message: MutableMapping[str, Any]) -> None:
            sent.append(dict(message))

        scope = {
            "type": "http",
            "method": "GET",
            "path": "/test/blocked",
            "query_string": b"",
            "headers": [],
        }
        task = asyncio.create_task(app(scope, receive, send))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    with captured_logs() as stream:
        asyncio.run(scenario())

    start, body = sent
    headers = dict(start["headers"])
    problem = json.loads(body["body"])
    assert start["status"] == problem["status"] == 500
    assert headers[b"content-type"] == b"application/problem+json"
    assert headers[b"cache-control"] == b"no-store"
    assert headers[b"x-request-id"].decode() == problem["request_id"]
    assert problem["code"] == "internal_error"
    [event] = events(stream, "api.request")
    assert event["fields"]["status_code"] == 500
