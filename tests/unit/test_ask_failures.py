"""CLI command `rag ask` ordered checks, token limit, and 4-sentinel privacy matrix (S7.2, S8.2)."""

import json
import shutil
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from typer.testing import CliRunner

from rag_system.cli import main as cli_main
from rag_system.domain.errors import BudgetExceededError, GenerationError, VectorStoreError
from rag_system.domain.models import GenerationResponse, RawCitation, TokenUsage
from rag_system.retrieval import qdrant_store
from rag_system.retrieval.model_files import ModelFilesError
from tests.fakes import FakeEmbedder, FakeLLMClient, FakeTokenizer, MemoryStore, make_chunk

ROOT = Path(__file__).resolve().parents[2]
RUNNER = CliRunner()
pytestmark = pytest.mark.usefixtures("workdir")

Q_SENTINEL = "q-sentinel-1111"
C_SENTINEL = "hr-salary-sentinel-2222"
A_SENTINEL = "ans-sentinel-3333"
K_SENTINEL = "sk-ant-sentinel-4444"


class _DummyClient:
    def close(self) -> None:
        return


def _base_setup(workdir: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[MemoryStore, FakeEmbedder]:
    shutil.copy(ROOT / "configs/pricing.yaml", workdir / "configs/pricing.yaml")
    monkeypatch.setenv("ANTHROPIC_API_KEY", K_SENTINEL)
    store = MemoryStore()
    store.prepare()
    emb = FakeEmbedder()
    tok = FakeTokenizer()
    chunk = make_chunk(
        "employees/alex.md", text=f"Salary: {C_SENTINEL}", access_level="hr_confidential"
    )
    store.add([chunk], emb.embed_passages([chunk.indexed_text]))
    store.scores[chunk.chunk_id] = 0.92
    monkeypatch.setattr(
        cli_main, "_create_encoder", lambda _cache_dir, _model_key="e5-small": (tok, emb)
    )
    monkeypatch.setattr(qdrant_store, "create_client", lambda _cfg: _DummyClient())
    monkeypatch.setattr(cli_main, "QdrantStore", lambda _client, _cfg, **_kw: store)
    return store, emb


def test_step_1_to_5_ordered_startup_checks(workdir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    shutil.copy(ROOT / "configs/pricing.yaml", workdir / "configs/pricing.yaml")

    # Step 1: blank question, bad role, bad as-of -> exit 2.
    assert RUNNER.invoke(cli_main.app, ["ask", "   "]).exit_code == 2
    assert RUNNER.invoke(cli_main.app, ["ask", "Hi?", "--role", "boss"]).exit_code == 2
    assert RUNNER.invoke(cli_main.app, ["ask", "Hi?", "--as-of", "2026-13-40"]).exit_code == 2

    # Step 2: invalid configuration -> exit 2.
    monkeypatch.setenv("RAG_LOG_LEVEL", "INVALID")
    assert RUNNER.invoke(cli_main.app, ["ask", "Hi?"]).exit_code == 2
    monkeypatch.delenv("RAG_LOG_LEVEL")

    # Step 3: invalid pricing file or missing configured model -> exit 2.
    bad_pricing = workdir / "bad_pricing.yaml"
    bad_pricing.write_text("models: {}\n", encoding="utf-8")
    monkeypatch.setenv("RAG_BUDGET__PRICING_FILE", str(bad_pricing))
    res_bad_pricing = RUNNER.invoke(cli_main.app, ["ask", "Hi?"])
    assert res_bad_pricing.exit_code == 2
    assert "Pricing:" in res_bad_pricing.stderr
    monkeypatch.delenv("RAG_BUDGET__PRICING_FILE")

    monkeypatch.setenv("RAG_GENERATION__MODEL", "claude-missing-9-9")
    res_missing = RUNNER.invoke(cli_main.app, ["ask", "Hi?"])
    assert res_missing.exit_code == 2
    assert "generation.model" in res_missing.stderr
    assert "pricing.yaml" in res_missing.stderr
    monkeypatch.delenv("RAG_GENERATION__MODEL")

    # Step 4: missing API key -> exit 1 before model load or Qdrant.
    encoder_called = False

    def fail_if_called(_cache_dir: Path) -> tuple[FakeTokenizer, FakeEmbedder]:
        nonlocal encoder_called
        encoder_called = True
        raise AssertionError("should not load model when API key is missing")

    monkeypatch.setattr(cli_main, "_create_encoder", fail_if_called)
    res_key = RUNNER.invoke(cli_main.app, ["ask", "Hi?"])
    assert res_key.exit_code == 1
    assert "ANTHROPIC_API_KEY" in res_key.stderr
    assert not encoder_called

    # Step 5: corrupt ledger -> exit 1 before model load or Qdrant.
    monkeypatch.setenv("ANTHROPIC_API_KEY", K_SENTINEL)
    ledger = workdir / ".rag/cost_ledger.jsonl"
    ledger.parent.mkdir(parents=True)
    ledger.write_text("{bad json\n", encoding="utf-8")
    res_ledger = RUNNER.invoke(cli_main.app, ["ask", "Hi?"])
    assert res_ledger.exit_code == 1
    assert "line 1" in res_ledger.stderr
    assert not encoder_called


def test_step_6_loads_model_and_enforces_512_vs_513_token_boundary(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _store, _emb = _base_setup(workdir, monkeypatch)

    # Tokenizer succeeds, but embedder.load() fails (missing model.onnx) -> exit 1.
    class _MissingOnnx(FakeEmbedder):
        def load(self) -> None:
            raise ModelFilesError("model.onnx: missing or damaged; run `rag download-models`")

    monkeypatch.setattr(
        cli_main,
        "_create_encoder",
        lambda _c, _m="e5-small": (FakeTokenizer(), _MissingOnnx()),
    )
    res_onnx = RUNNER.invoke(cli_main.app, ["ask", "Hi?"])
    assert res_onnx.exit_code == 1
    assert "model.onnx" in res_onnx.stderr

    # 512 tokens passes (FakeTokenizer adds 4 tokens for prefix + specials -> 508 words = 512).
    store, emb = _base_setup(workdir, monkeypatch)
    monkeypatch.setenv("RAG_SECURITY__MAX_QUERY_CHARS", "20000")
    monkeypatch.setattr(cli_main, "_create_llm_client", lambda **_kw: FakeLLMClient())
    q_512 = " ".join(["word"] * 508)
    res_512 = RUNNER.invoke(cli_main.app, ["ask", q_512, "--role", "hr"])
    assert res_512.exit_code == 0, res_512.output

    # 513 tokens fails with exit 2 before any Qdrant search, without quoting the question.
    store.search_roles.clear()
    q_513 = f"{Q_SENTINEL} " + " ".join(["word"] * 508)
    res_513 = RUNNER.invoke(cli_main.app, ["ask", q_513, "--role", "hr"])
    assert res_513.exit_code == 2
    assert "512" in res_513.stderr
    assert Q_SENTINEL not in res_513.stderr
    assert store.search_roles == []


@pytest.mark.parametrize(
    ("error", "expected_text"),
    [
        (VectorStoreError("qdrant down"), "qdrant down"),
        (BudgetExceededError("budget reached"), "budget reached"),
        (GenerationError("HTTP 529"), "HTTP 529"),
        (KeyboardInterrupt(), "interrupted"),
        (RuntimeError(f"boom {C_SENTINEL}"), "RuntimeError"),
    ],
)
def test_step_7_runtime_errors_and_interrupt_exit_1_without_leaking_sentinels(
    workdir: Path, monkeypatch: pytest.MonkeyPatch, error: BaseException, expected_text: str
) -> None:
    _base_setup(workdir, monkeypatch)
    monkeypatch.setenv("RAG_LOG_LEVEL", "DEBUG")

    def raise_err(*_a: object, **_kw: object) -> object:
        raise error

    monkeypatch.setattr(cli_main, "answer_question", raise_err)
    res = RUNNER.invoke(cli_main.app, ["ask", f"Question {Q_SENTINEL}?", "--role", "hr"])

    assert res.exit_code == 1
    assert expected_text in res.stderr
    assert "Traceback" not in res.stderr
    for sentinel in (Q_SENTINEL, C_SENTINEL, A_SENTINEL, K_SENTINEL):
        assert sentinel not in res.stderr
        assert sentinel not in res.stdout


def test_four_sentinel_privacy_matrix_at_debug_on_success_and_abstention(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _emb = _base_setup(workdir, monkeypatch)
    monkeypatch.setenv("RAG_LOG_LEVEL", "DEBUG")

    resp = GenerationResponse(
        text=f"Answer {A_SENTINEL}",
        raw_citations=(RawCitation(0, "employees/alex.md", "t", f"Salary: {C_SENTINEL}", 0, 1),),
        usage=TokenUsage(input_tokens=100, output_tokens=20),
        stop_reason="end_turn",
        model="claude-haiku-5-5",
        cost_usd=0.00002,
        budget_spent_usd=0.00002,
    )
    monkeypatch.setattr(cli_main, "_create_llm_client", lambda **_kw: FakeLLMClient(response=resp))

    # Grounded success with HR role.
    res_ok = RUNNER.invoke(cli_main.app, ["ask", f"What is {Q_SENTINEL}?", "--role", "hr"])
    assert res_ok.exit_code == 0, res_ok.output
    assert K_SENTINEL not in res_ok.stdout
    for sentinel in (Q_SENTINEL, C_SENTINEL, A_SENTINEL, K_SENTINEL):
        assert sentinel not in res_ok.stderr

    # Pre-LLM abstention with viewer role.
    store.search_roles.clear()
    res_abs = RUNNER.invoke(cli_main.app, ["ask", f"What is {Q_SENTINEL}?", "--role", "viewer"])
    assert res_abs.exit_code == 0, res_abs.output
    assert K_SENTINEL not in res_abs.stdout
    for sentinel in (Q_SENTINEL, C_SENTINEL, A_SENTINEL, K_SENTINEL):
        assert sentinel not in res_abs.stderr


@pytest.mark.parametrize("stage", ["create", "load", "count"])
@pytest.mark.parametrize("exc", [KeyboardInterrupt(), RuntimeError(f"boom {C_SENTINEL}")])
def test_step_6_interrupt_and_unexpected_errors_exit_1_redacted(
    workdir: Path, monkeypatch: pytest.MonkeyPatch, stage: str, exc: BaseException
) -> None:
    _base_setup(workdir, monkeypatch)

    class _BadTok(FakeTokenizer):
        def count_query_input(self, text: str) -> int:
            if stage == "count":
                raise exc
            return super().count_query_input(text)

    class _BadEmb(FakeEmbedder):
        def load(self) -> None:
            if stage == "load":
                raise exc

    def make_enc(
        _cache_dir: Path, _model_key: str = "e5-small"
    ) -> tuple[FakeTokenizer, FakeEmbedder]:
        if stage == "create":
            raise exc
        return _BadTok(), _BadEmb()

    monkeypatch.setattr(cli_main, "_create_encoder", make_enc)
    res = RUNNER.invoke(cli_main.app, ["ask", f"Question {Q_SENTINEL}?"])
    assert res.exit_code == 1
    assert "Traceback" not in res.stderr
    assert C_SENTINEL not in res.stderr
    assert ("interrupted" if isinstance(exc, KeyboardInterrupt) else "RuntimeError") in res.stderr


def test_real_anthropic_client_privacy_at_debug_checks_stderr_and_ledger(
    workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _base_setup(workdir, monkeypatch)
    monkeypatch.setenv("RAG_LOG_LEVEL", "DEBUG")
    status_box = [200]

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            self.rfile.read(length)
            if status_box[0] != 200:
                body = f"{Q_SENTINEL} {C_SENTINEL} {K_SENTINEL}".encode()
                self.send_response(status_box[0])
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            reply = {
                "stop_reason": "end_turn",
                "content": [
                    {
                        "type": "text",
                        "text": f"Answer {A_SENTINEL}",
                        "citations": [
                            {
                                "type": "search_result_location",
                                "source": "employees/alex.md",
                                "title": "employees/alex.md | Terms > Duration",
                                "cited_text": f"Salary: {C_SENTINEL}",
                                "search_result_index": 0,
                                "start_block_index": 0,
                                "end_block_index": 1,
                            }
                        ],
                    }
                ],
                "usage": {"input_tokens": 120, "output_tokens": 25},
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
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        monkeypatch.setenv("RAG_GENERATION__API_BASE_URL", f"http://127.0.0.1:{port}")
        res_ok = RUNNER.invoke(cli_main.app, ["ask", f"What is {Q_SENTINEL}?", "--role", "hr"])
        assert res_ok.exit_code == 0, res_ok.output
        ledger_text = (workdir / ".rag/cost_ledger.jsonl").read_text(encoding="utf-8")
        for sentinel in (Q_SENTINEL, C_SENTINEL, A_SENTINEL, K_SENTINEL):
            assert sentinel not in res_ok.stderr
            assert sentinel not in ledger_text
        assert K_SENTINEL not in res_ok.stdout

        status_box[0] = 500
        res_err = RUNNER.invoke(cli_main.app, ["ask", f"What is {Q_SENTINEL}?", "--role", "hr"])
        assert res_err.exit_code == 1
        for sentinel in (Q_SENTINEL, C_SENTINEL, A_SENTINEL, K_SENTINEL):
            assert sentinel not in res_err.stderr
            assert sentinel not in res_err.stdout
    finally:
        server.shutdown()
        server.server_close()
