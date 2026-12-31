"""End-to-end tests for `rag ask` against real Qdrant and a local fake Anthropic server (S9.1)."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from rag_system.cli import main as cli_main
from rag_system.config import QdrantSettings
from rag_system.retrieval.qdrant_store import QdrantStore
from tests.fakes import FakeEmbedder, FakeTokenizer, make_chunk

pytestmark = pytest.mark.e2e
RUNNER = CliRunner()


def _start_fake_anthropic() -> tuple[HTTPServer, list[dict[str, Any]]]:
    received: list[dict[str, Any]] = []

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            received.append(body)
            sr = body["messages"][0]["content"][0]
            first_block = sr["content"][0]["text"]
            reply = {
                "stop_reason": "end_turn",
                "content": [
                    {
                        "type": "text",
                        "text": "Verified answer.",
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
                "usage": {"input_tokens": 200, "output_tokens": 25},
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


def test_ask_e2e_rbac_citations_and_budget_cap(
    store: QdrantStore,
    qdrant_settings: QdrantSettings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store.prepare()
    emb = FakeEmbedder()
    tok = FakeTokenizer()
    hr_chunk = make_chunk(
        "employees/alex.md", text="Salary: $120,000", access_level="hr_confidential"
    )
    store.add([hr_chunk], emb.embed_passages([hr_chunk.indexed_text]))

    server, received = _start_fake_anthropic()
    try:
        port = server.server_address[1]
        ledger = tmp_path / "ledger.jsonl"
        monkeypatch.setenv("RAG_QDRANT__COLLECTION_PREFIX", qdrant_settings.collection_prefix)
        monkeypatch.setenv("RAG_EMBEDDING__MODEL", "e5-small")
        monkeypatch.setenv("RAG_GENERATION__API_BASE_URL", f"http://127.0.0.1:{port}")
        monkeypatch.setenv("RAG_BUDGET__LEDGER_PATH", str(ledger))
        monkeypatch.setenv("RAG_RETRIEVAL__MIN_SCORE", "0.0")
        monkeypatch.setattr(
            cli_main, "_create_encoder", lambda _c, _model_key="e5-small": (tok, emb)
        )

        # Viewer cannot see hr_confidential -> abstains with 0 Anthropic calls.
        res_viewer = RUNNER.invoke(cli_main.app, ["ask", "What is Alex salary?", "--json"])
        assert res_viewer.exit_code == 0, res_viewer.output
        assert json.loads(res_viewer.stdout)["abstained"] is True
        assert received == []

        # HR sees hr_confidential -> grounded answer + 1 verified citation + ledger entry.
        res_hr = RUNNER.invoke(
            cli_main.app, ["ask", "What is Alex salary?", "--role", "hr", "--json"]
        )
        assert res_hr.exit_code == 0, res_hr.output
        data = json.loads(res_hr.stdout)
        assert data["abstained"] is False
        assert data["citations"][0]["doc_id"] == "employees/alex.md"
        assert len(received) == 1
        assert ledger.exists()

        # Hard budget cap blocks before calling Anthropic.
        monkeypatch.setenv("RAG_BUDGET__MAX_BUDGET_USD", "0.00001")
        monkeypatch.setenv("RAG_BUDGET__MAX_COST_PER_QUERY_USD", "0.00001")
        # No cap can be higher than the budget.
        monkeypatch.setenv("RAG_EVALUATION__MAX_COST_PER_CALL_USD", "0.00001")
        monkeypatch.setenv("RAG_EVALUATION__MAX_RUN_COST_USD", "0.00001")
        res_cap = RUNNER.invoke(cli_main.app, ["ask", "What is Alex salary?", "--role", "hr"])
        assert res_cap.exit_code == 1
        assert len(received) == 1
    finally:
        server.shutdown()
        server.server_close()
