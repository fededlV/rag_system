"""End-to-end resilience, cache isolation, and model-backed abstention calibration tests (S8.2)."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from rag_system.cli import main as cli_main
from rag_system.config import QdrantSettings, load_settings
from rag_system.domain.models import Role
from rag_system.evaluation.abstention import evaluate_abstention
from rag_system.evaluation.dataset import load_dataset
from rag_system.retrieval import dense, qdrant_store
from rag_system.retrieval.hybrid import HybridRetriever
from rag_system.retrieval.qdrant_store import QdrantStore
from tests.fakes import FakeEmbedder, FakeTokenizer, make_chunk

pytestmark = pytest.mark.e2e
RUNNER = CliRunner()
ROOT = Path(__file__).resolve().parents[2]
OFF_TOPIC_ADMIN_QUERIES = (
    "¿Cómo se prepara una tortilla de papas?",
    "What is the capital of Mars?",
    "How to fix a bicycle chain?",
)


def _start_flaky_anthropic(fail_statuses: list[int]) -> tuple[HTTPServer, list[dict[str, Any]]]:
    received: list[dict[str, Any]] = []
    remaining = list(fail_statuses)

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            received.append(body)
            if remaining:
                code = remaining.pop(0)
                self.send_response(code)
                if code == 429:
                    self.send_header("Retry-After", "0")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            sr = body["messages"][0]["content"][0]
            first_block = sr["content"][0]["text"]
            reply = {
                "stop_reason": "end_turn",
                "content": [
                    {
                        "type": "text",
                        "text": "Verified answer after retry.",
                        "citations": [
                            {
                                "type": "search_result_location",
                                "source": sr["source"],
                                "title": sr["title"],
                                "cited_text": first_block,
                                "search_result_index": 0,
                                "start_block_index": 0,
                                "end_block_index": 1,
                            }
                        ],
                    }
                ],
                "usage": {"input_tokens": 120, "output_tokens": 20},
            }
            raw = json.dumps(reply).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *_args: object) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, received


def test_resilience_e2e_retry_recovery_cache_isolation_and_hr_exclusion(
    store: QdrantStore,
    qdrant_settings: QdrantSettings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store.prepare()
    emb = FakeEmbedder()
    tok = FakeTokenizer()
    pub_chunk = make_chunk(
        "products/Carllm.md", text="Basic tier: $1,000/mo", access_level="public"
    )
    hr_chunk = make_chunk(
        "employees/alex.md", text="Salary: $120,000", access_level="hr_confidential"
    )
    store.add(
        [pub_chunk, hr_chunk],
        emb.embed_passages([pub_chunk.indexed_text, hr_chunk.indexed_text]),
    )

    server, received = _start_flaky_anthropic([429, 503])
    try:
        port = server.server_address[1]
        cache_path = tmp_path / "cache.sqlite3"
        monkeypatch.setenv("RAG_QDRANT__COLLECTION_PREFIX", qdrant_settings.collection_prefix)
        monkeypatch.setenv("RAG_EMBEDDING__MODEL", "e5-small")
        monkeypatch.setenv("RAG_GENERATION__API_BASE_URL", f"http://127.0.0.1:{port}")
        monkeypatch.setenv("RAG_RETRIEVAL__MIN_SCORE", "0.0")
        monkeypatch.setenv("RAG_RESILIENCE__RETRY__BASE_DELAY_SECONDS", "0.01")
        monkeypatch.setenv("RAG_RESILIENCE__RETRY__MAX_DELAY_SECONDS", "0.05")
        monkeypatch.setenv("RAG_RESILIENCE__CACHE__PATH", str(cache_path))
        monkeypatch.setattr(cli_main, "_create_encoder", lambda _c, _m="e5-small": (tok, emb))

        # 1. Public query recovers after 429 + 503 retries (3 HTTP requests) and populates cache.
        r1 = RUNNER.invoke(
            cli_main.app, ["ask", "What is Carllm price?", "--role", "viewer", "--json"]
        )
        assert r1.exit_code == 0, r1.output
        d1 = json.loads(r1.stdout)
        assert d1["abstained"] is False and d1["cached"] is False
        assert len(received) == 3

        # 2. Same query + same role hits SQLite cache -> 0 new HTTP requests.
        r2 = RUNNER.invoke(
            cli_main.app, ["ask", "What is Carllm price?", "--role", "viewer", "--json"]
        )
        assert r2.exit_code == 0, r2.output
        assert json.loads(r2.stdout)["cached"] is True
        assert len(received) == 3

        # 3. Same query + different role (sales) misses viewer's cache -> 1 new HTTP request.
        r3 = RUNNER.invoke(
            cli_main.app, ["ask", "What is Carllm price?", "--role", "sales", "--json"]
        )
        assert r3.exit_code == 0, r3.output
        assert json.loads(r3.stdout)["cached"] is False
        assert len(received) == 4

        # 4. HR query with hr_confidential chunk is NEVER cached -> 2 calls = 2 HTTP requests.
        r_hr1 = RUNNER.invoke(
            cli_main.app, ["ask", "What is Alex salary?", "--role", "hr", "--json"]
        )
        r_hr2 = RUNNER.invoke(
            cli_main.app, ["ask", "What is Alex salary?", "--role", "hr", "--json"]
        )
        assert r_hr1.exit_code == 0 and r_hr2.exit_code == 0
        assert json.loads(r_hr1.stdout)["cached"] is False
        assert json.loads(r_hr2.stdout)["cached"] is False
        assert len(received) == 6
        assert b"120,000" not in cache_path.read_bytes()

        # 5. Corrupt cache file fails open with degraded=True.
        cache_path.write_bytes(b"corrupt")
        r_deg = RUNNER.invoke(
            cli_main.app, ["ask", "What is Carllm price?", "--role", "viewer", "--json"]
        )
        assert r_deg.exit_code == 0, r_deg.output
        assert json.loads(r_deg.stdout)["degraded"] is True
    finally:
        server.shutdown()
        server.server_close()


def test_resilience_e2e_circuit_breaker_open_and_half_open_recovery(tmp_path: Path) -> None:
    from rag_system.domain.errors import CircuitOpenError, GenerationError
    from rag_system.generation.anthropic_client import AnthropicClient
    from rag_system.resilience.cost_guard import CostGuard
    from rag_system.resilience.policies import CircuitBreaker
    from rag_system.resilience.pricing import load_pricing

    server, received = _start_flaky_anthropic([503, 503])
    try:
        port = server.server_address[1]
        now = [0.0]
        cb = CircuitBreaker(
            component="anthropic",
            failure_threshold=2,
            recovery_timeout_seconds=10.0,
            half_open_max_calls=1,
            clock=lambda: now[0],
        )
        guard = CostGuard(
            pricing=load_pricing(ROOT / "configs/pricing.yaml"),
            ledger_path=tmp_path / "ledger.jsonl",
            max_budget_usd=5.0,
            max_cost_per_query_usd=0.05,
        )
        client = AnthropicClient(
            api_key="sk-ant-test",
            model="claude-haiku-5-5",
            api_base_url=f"http://127.0.0.1:{port}",
            api_version="2023-06-01",
            timeout_seconds=5.0,
            max_output_tokens=256,
            cost_guard=guard,
            circuit_breaker=cb,
        )
        chunk = make_chunk("products/Carllm.md", text="Basic tier: $1,000/mo")

        for _ in range(2):
            with pytest.raises(GenerationError, match="503"):
                client.generate("Price?", [chunk])
        assert len(received) == 2

        with pytest.raises(CircuitOpenError):
            client.generate("Price?", [chunk])
        assert len(received) == 2

        now[0] += 10.0
        resp = client.generate("Price?", [chunk])
        assert resp.text == "Verified answer after retry."
        assert len(received) == 3
        state: str = cb.state
        assert state == "closed"
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.model
def test_bge_m3_calibration_abstention_gate_and_off_topic_admin_rejections() -> None:
    settings = load_settings()
    assert settings.embedding.model == "bge-m3"
    threshold = settings.retrieval.dense_min_score("bge-m3")
    assert threshold == pytest.approx(0.66)

    cases = load_dataset(ROOT / "evals/dataset.jsonl")
    _tok, emb = dense.create_encoder(settings.embedding.cache_dir, "bge-m3")
    emb.load()
    client = qdrant_store.create_client(settings.qdrant)
    try:
        store = QdrantStore(
            client,
            settings.qdrant,
            dimension=emb.dimension,
            collection_slug=emb.collection_slug,
        )
        retriever = HybridRetriever(
            emb,
            store,
            mode=settings.retrieval.mode,
            rrf_k=settings.retrieval.rrf_k,
            prefetch_limit=settings.retrieval.prefetch_limit,
        )
        [cal] = evaluate_abstention(
            cases,
            retriever=retriever,
            top_k=settings.retrieval.top_k,
            threshold=threshold,
            split="calibration",
        )
        assert cal.rbac_leaks == 0
        assert cal.abstention_accuracy == pytest.approx(1.0)
        assert cal.false_abstentions == 0
        assert cal.overall_gate_accuracy == pytest.approx(1.0)

        # All 3 literal off-topic queries as admin must be rejected by the 0.66 gate.
        for query in OFF_TOPIC_ADMIN_QUERIES:
            res = retriever.retrieve(query, Role.ADMIN, top_k=settings.retrieval.top_k)
            assert res.evidence_score < threshold, f"{query}: {res.evidence_score} >= {threshold}"
    finally:
        client.close()
