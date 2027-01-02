"""The API over a real process, real Qdrant, and the real corpus, with a fake Messages API.

Covers S9.3.
"""

from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from rag_system.cli import main as cli_main
from rag_system.domain.models import Role
from tests.integration.conftest import ROOT, ApiService

pytestmark = pytest.mark.e2e

QUERY = "/v1/query"
QUESTION = "What does Carllm cost?"


def ask(client: httpx.Client, question: str) -> dict[str, Any]:
    response = client.post(QUERY, json={"question": question})
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def squeeze(text: str) -> str:
    return "".join(text.split())


def test_a_client_asks_and_an_operator_sees_it_until_the_key_is_revoked(
    service: ApiService,
) -> None:
    key = service.create_key(Role.VIEWER)
    viewer, admin = service.client(key), service.client(service.create_key(Role.ADMIN))
    assert service.client().get("/ready").json()["ready"] is True

    answer = ask(viewer, QUESTION)

    assert (answer["abstained"], answer["cached"], answer["degraded"]) == (False, False, False)
    assert (answer["role"], answer["language"]) == ("viewer", "en")
    assert answer["citations"]
    for citation in answer["citations"]:
        document = (ROOT / "knowledge-base" / citation["doc_id"]).read_text(encoding="utf-8")
        assert squeeze(citation["cited_text"]) in squeeze(document)
    metrics = admin.get("/v1/metrics").json()
    for stage in ("retrieval", "generation"):
        assert 0 < metrics[f"{stage}_p50_ms"] <= metrics[f"{stage}_p95_ms"]
    assert metrics["budget"]["call_count"] == 1
    assert metrics["budget"]["reserved_call_count"] == 0
    [trace] = admin.get("/v1/traces").json()["items"]
    assert (trace["role"], trace["error_type"]) == ("viewer", None)
    assert trace["cost_usd"] == pytest.approx(answer["cost_usd"])
    assert trace["citation_count"] == len(answer["citations"])

    revoked = CliRunner().invoke(cli_main.app, ["api-key", "revoke", key.split("_")[1]])
    assert revoked.exit_code == 0, revoked.stderr
    assert viewer.post(QUERY, json={"question": QUESTION}).status_code == 401
