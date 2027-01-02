"""The API over a real process, real Qdrant, and the real corpus, with a fake Messages API.

Covers S3.3, S4.2, S9.3, and the latency targets of the spec.
"""

import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from rag_system.cli import main as cli_main
from rag_system.domain.models import Role
from rag_system.evaluation.dataset import load_dataset
from rag_system.evaluation.retrieval_runner import linear_percentile
from rag_system.observability.store import EvaluationStore, Trace
from tests.fakes import FakeEmbedder, FakeTokenizer
from tests.integration.conftest import ROOT, ApiService
from tests.integration.test_role_search import MATRIX

pytestmark = pytest.mark.e2e

QUERY = "/v1/query"
QUESTION = "What does Carllm cost?"
RBAC_CASES = [
    case for case in load_dataset(ROOT / "evals/dataset.jsonl") if case.category == "rbac_denied"
]
# The fields in which two abstentions of one role can differ.
VARIABLE_FIELDS = {
    "request_id",
    "retrieval_ms",
    "generation_ms",
    "cost_usd",
    "cached",
    "input_tokens",
    "output_tokens",
}
SAMPLES = 50
LIMIT_MS = 300.0


def ask(client: httpx.Client, question: str) -> dict[str, Any]:
    response = client.post(QUERY, json={"question": question})
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def sources(generation: dict[str, Any]) -> set[str]:
    """Return the documents that the fake model received in one request."""
    blocks = generation["messages"][0]["content"]
    return {block["source"] for block in blocks if block["type"] == "search_result"}


def readable(role: Role, doc_id: str) -> bool:
    return doc_id.split("/")[0] in MATRIX[role.value][0]


def without_levels(answer: dict[str, Any]) -> dict[str, Any]:
    """Drop the access level of the citations, which only the API adds."""
    citations = [
        {name: value for name, value in citation.items() if name != "access_level"}
        for citation in answer["citations"]
    ]
    return {**answer, "citations": citations}


def squeeze(text: str) -> str:
    return "".join(text.split())


def measure(client: httpx.Client, method: str, path: str, **options: Any) -> float:
    """Return the p95 in milliseconds of sequential requests, as the client sees them."""
    samples = []
    for _ in range(SAMPLES):
        started = time.perf_counter()
        response = client.request(method, path, **options)
        samples.append((time.perf_counter() - started) * 1000)
        assert response.status_code == 200, response.text
    p50, p95 = (linear_percentile(samples, value) for value in (50, 95))
    print(f"{method} {path}: n={SAMPLES} p50={p50:.1f} ms p95={p95:.1f} ms")
    return p95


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
        assert citation["access_level"] == "public"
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


def test_no_role_gets_a_document_or_an_answer_of_another(service: ApiService) -> None:
    clients = {role: service.client(service.create_key(role)) for role in Role}
    generations = service.anthropic.generations
    cached_answers = 0

    for case in RBAC_CASES:
        secrets = {item.doc_id for item in case.evidence}
        # The roles that can read more go first, so that a shared cache entry would leak.
        for role in (Role.ADMIN, Role.HR, Role.SALES, Role.VIEWER):
            first = ask(clients[role], case.question)

            # Each answer has the number of its request, so it must come from this one.
            assert first["answer"] == f"Answer {len(generations)}.", (case.id, role)
            assert first["cached"] is False
            received = sources(generations[-1])
            assert received
            assert [doc_id for doc_id in received if not readable(role, doc_id)] == []
            sent = json.dumps(generations[-1], ensure_ascii=False)
            if role is Role.ADMIN:
                # The secret is easy to find, so its absence for other roles means something.
                assert received & secrets, case.id
            if role is case.role:
                assert not received & secrets
                assert all(doc_id not in sent for doc_id in secrets)
            second = ask(clients[role], case.question)
            cached_answers += second["cached"]
            if second["cached"]:
                assert second["answer"] == first["answer"]
            for answer in (first, second):
                assert answer["role"] == role.value
                assert answer["citations"]
                assert all(readable(role, item["doc_id"]) for item in answer["citations"])

    assert {case.role for case in RBAC_CASES} == {Role.VIEWER, Role.SALES, Role.HR}
    assert cached_answers > 0


@pytest.mark.parametrize("gate", ["evidence", "citations"])
def test_an_abstention_does_not_reveal_that_a_document_exists(
    service: ApiService, gate: str
) -> None:
    if gate == "evidence":
        service.restart(RAG_RETRIEVAL__MIN_SCORE="1.0")
    else:
        service.anthropic.cites = False
    viewer = service.client(service.create_key(Role.VIEWER))
    assert (ROOT / "knowledge-base/employees/Priya Sharma.md").exists()
    assert not (ROOT / "knowledge-base/employees/Nadia Ferrer.md").exists()

    for question in ("What is the salary of {}?", "¿Cuál es el salario de {}?"):
        existing, missing = (
            ask(viewer, question.format(name)) for name in ("Priya Sharma", "Nadia Ferrer")
        )

        assert existing["abstained"] is missing["abstained"] is True
        assert existing.keys() == missing.keys() > VARIABLE_FIELDS
        differences = {name for name in existing if existing[name] != missing[name]}
        assert differences <= VARIABLE_FIELDS
    assert bool(service.anthropic.generations) is (gate == "citations")


def test_the_command_line_and_the_api_share_answers_and_traces(
    service: ApiService, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        cli_main, "_create_encoder", lambda _dir, _key="": (FakeTokenizer(), FakeEmbedder())
    )
    sales = service.client(service.create_key(Role.SALES))
    admin = service.client(service.create_key(Role.ADMIN))
    generations = service.anthropic.generations

    def run_command(question: str, role: str = "sales") -> dict[str, Any]:
        result = CliRunner().invoke(cli_main.app, ["ask", question, "--role", role, "--json"])
        assert result.exit_code == 0, result.stderr
        body: dict[str, Any] = json.loads(result.stdout)
        return body

    shared = ("answer", "abstained", "citations", "role", "model", "prompt_version", "degraded")
    from_api = ask(sales, QUESTION)
    from_command = run_command("What does Homellm cost?")
    hits = run_command(QUESTION), ask(sales, "What does Homellm cost?")

    assert len(generations) == 2
    for origin, hit in zip((from_api, from_command), hits, strict=True):
        assert (origin["cached"], hit["cached"]) == (False, True)
        assert [without_levels(hit)[name] for name in shared] == [
            without_levels(origin)[name] for name in shared
        ]
    # Only the passages and the question of the two requests are different.
    first, second = ({**body, "messages": None} for body in generations)
    assert first == second
    traces = admin.get("/v1/traces").json()["items"]
    own = {"trace_id", "created_at", "retrieval_ms", "generation_ms", "cost_usd"}
    by_command, by_api = (
        [{name: value for name, value in trace.items() if name not in own} for trace in pair]
        for pair in ((traces[1], traces[2]), (traces[0], traces[3]))
    )
    assert by_command == by_api

    # An answer for one role is not a hit for another in the other interface.
    assert run_command(QUESTION, role="viewer")["cached"] is False


def test_cache_hits_and_trace_pages_meet_their_latency_targets(service: ApiService) -> None:
    service.restart(RAG_SECURITY__RATE_LIMIT__ENABLED="false")
    admin = service.client(service.create_key(Role.ADMIN))
    viewer = service.client(service.create_key(Role.VIEWER))
    ask(viewer, QUESTION)
    assert ask(viewer, QUESTION)["cached"] is True

    hits_p95 = measure(viewer, "POST", QUERY, json={"question": QUESTION})

    assert len(service.anthropic.generations) == 1
    add_traces(service.trace_store, 10_000)
    pages_p95 = measure(admin, "GET", "/v1/traces", params={"limit": 100})
    # No trace matches, so the query reads all of them.
    scan_p95 = measure(admin, "GET", "/v1/traces", params={"model": "unknown"})
    assert hits_p95 <= LIMIT_MS
    assert max(pages_p95, scan_p95) <= LIMIT_MS


def add_traces(path: Path, count: int) -> None:
    """Copy one trace until the store has `count`, in one transaction."""
    EvaluationStore(path).save_trace(
        Trace(role="viewer", language="en", model="m", prompt_version="v1")
    )
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.row_factory = sqlite3.Row
        row = dict(connection.execute("SELECT * FROM traces LIMIT 1").fetchone())
        del row["trace_id"]
        [stored] = connection.execute("SELECT COUNT(*) FROM traces").fetchone()
        columns, marks = ", ".join(row), ", ".join("?" * len(row))
        connection.executemany(
            f"INSERT INTO traces ({columns}) VALUES ({marks})",  # noqa: S608
            [tuple(row.values())] * (count - stored),
        )
        assert connection.execute("SELECT COUNT(*) FROM traces").fetchone()[0] == count
