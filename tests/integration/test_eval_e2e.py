"""`rag eval`, resume, and `rag eval-report` with real Qdrant and a fake API (S5.2, S8.1)."""

import json
import shutil
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from qdrant_client import QdrantClient
from typer.testing import CliRunner, Result

from rag_system.cli import main as cli_main
from rag_system.config import QdrantSettings
from rag_system.evaluation.dataset import parse_case
from tests.fake_anthropic import FakeAnthropic
from tests.fakes import FakeEmbedder, FakeTokenizer

pytestmark = pytest.mark.e2e

ROOT = Path(__file__).resolve().parents[2]
API_KEY = "sk-ant-marker-0193"  # secret-scan: allow-fixture
MARKERS = (
    "question-marker-1207",
    "expected-marker-3341",
    "chunk-marker-7765",
    "document-marker-4418",
    "answer-marker-5521",
    "judge-marker-8830",
    API_KEY,
)
DOCUMENTS = {
    "company/about.md": "# About\n\nThe company sells chunk-marker-7765 insurance.\n",
    "contracts/acme.md": "# Contract with Acme for Carllm\n\nCosts chunk-marker-7765 dollars.\n",
    "employees/document-marker-4418.md": "# Person\n\nEarns chunk-marker-7765 dollars.\n",
}


def make_case(case_id: str, role: str, doc_id: str | None, **changes: Any) -> dict[str, Any]:
    data = {
        "id": case_id,
        "pair_id": case_id,
        "language": "en",
        "question": "How much is question-marker-1207?",
        "role": role,
        "category": "single_doc" if doc_id else "no_answer",
        "split": "calibration",
        "expected_behavior": "answer" if doc_id else "abstain",
        "expected_answer": "It is expected-marker-3341." if doc_id else None,
        "evidence": [{"doc_id": doc_id, "quote": "chunk-marker-7765"}] if doc_id else [],
        "as_of_date": None,
        "note": None if doc_id else "Not in the corpus.",
        **changes,
    }
    parse_case(data)
    return data


CASES = (
    make_case("company", "viewer", "company/about.md", language="es"),
    make_case("salary", "hr", "employees/document-marker-4418.md"),
    make_case("contract", "admin", "contracts/acme.md"),
    make_case("unknown", "admin", None),
)


@pytest.fixture
def api() -> Iterator[tuple[FakeAnthropic, str]]:
    fake = FakeAnthropic()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            content = self.rfile.read(int(self.headers["Content-Length"]))
            status, body = fake.respond(self.path, content)
            raw = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *_args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield fake, f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def rag(logs: list[str], *arguments: str) -> Result:
    result = CliRunner().invoke(cli_main.app, list(arguments))
    logs.append(result.stderr)
    return result


def test_both_systems_resume_and_report_without_confidential_text(
    api: tuple[FakeAnthropic, str],
    client: QdrantClient,
    qdrant_settings: QdrantSettings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake, url = api
    embedder = FakeEmbedder()
    monkeypatch.chdir(tmp_path)
    shutil.copytree(ROOT / "configs", "configs")
    for name, text in DOCUMENTS.items():
        path = Path("knowledge-base", name)
        path.parent.mkdir(parents=True)
        path.write_text(text, encoding="utf-8")
    Path("evals").mkdir()
    Path("evals/dataset.jsonl").write_text(
        "".join(json.dumps(case) + "\n" for case in CASES), encoding="utf-8"
    )
    for name, value in {
        "ANTHROPIC_API_KEY": API_KEY,
        "RAG_LOG_LEVEL": "DEBUG",
        "RAG_QDRANT__COLLECTION_PREFIX": qdrant_settings.collection_prefix,
        "RAG_EMBEDDING__MODEL": "e5-small",
        "RAG_GENERATION__API_BASE_URL": url,
        "RAG_RETRIEVAL__MIN_SCORE": "0.0",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(
        cli_main, "_create_encoder", lambda _dir, _key="e5-small": (FakeTokenizer(), embedder)
    )
    logs: list[str] = []
    assert rag(logs, "ingest").exit_code == 0

    # The plan sends nothing.
    assert rag(logs, "eval", "--system", "rag").exit_code == 2
    assert fake.paths == []

    # RAG: one generation fails, and the resume repeats only that case.
    fake.statuses = [502]
    first = rag(logs, "eval", "--system", "rag", "--confirm-paid", "--json")
    assert first.exit_code == 1, first.output
    summary = json.loads(first.stdout)
    assert (summary["status"], summary["generation_errors"]) == ("completed_with_errors", 1)
    assert len(fake.generations) == 4
    rag_run = summary["run_id"]
    second = rag(logs, "eval", "--resume", rag_run, "--confirm-paid", "--json")
    assert second.exit_code == 0, second.stderr
    assert json.loads(second.stdout)["status"] == "completed"
    assert len(fake.generations) == 5
    # Three answer cases with six calls.
    assert len(fake.judgements) == 18

    # Baseline: each role sends only its documents.
    fake.generations.clear()
    third = rag(logs, "eval", "--system", "baseline", "--confirm-paid", "--json")
    assert third.exit_code == 0, third.stderr
    baseline_run = json.loads(third.stdout)["run_id"]
    sources = [
        [block["source"] for block in body["messages"][0]["content"][:-1]]
        for body in fake.generations
    ]
    company, contract, employee = DOCUMENTS
    assert sources == [[company], [company, employee], *[[company, contract, employee]] * 2]

    report = rag(logs, "eval-report", "--rag", rag_run, "--baseline", baseline_run)
    assert report.exit_code == 0, report.stderr
    content = json.loads(Path("evals/reports", f"{rag_run}.json").read_text(encoding="utf-8"))
    assert content["metrics"]["rag"]["unauthorized_count"] == 0
    assert content["metrics"]["rag"]["valid_citations"]["value"] == 1.0

    # A trace of the same confidential question.
    asked = rag(logs, "ask", CASES[1]["question"], "--role", "hr", "--no-cache")
    assert asked.exit_code == 0, asked.stderr
    assert "requests=1" in rag(logs, "stats").stdout

    # The markers did reach the API, so their absence below means something.
    sent = json.dumps([*fake.generations, *fake.judgements])
    assert all(marker in sent for marker in MARKERS if marker not in ("judge-marker-8830", API_KEY))
    files = [
        path
        for folder in (tmp_path, Path("evals/reports"))
        for path in folder.glob("*")
        if path.is_file()
    ]
    names = {path.name for path in files}
    assert {"eval.sqlite3", "cost_ledger.jsonl", f"{rag_run}.json", f"{rag_run}.md"} <= names
    for marker in MARKERS:
        for path in files:
            assert marker.encode() not in path.read_bytes(), (marker, path.name)
        assert marker not in "\n".join(logs), marker
