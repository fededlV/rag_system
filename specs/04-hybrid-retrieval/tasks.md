# Implementation Tasks: `04-hybrid-retrieval`

- **Spec Reference:** `specs/04-hybrid-retrieval/spec.md` (`Status` must be `Approved` before execution)
- **Delivery Strategy:** Bottom-up TDD (`Red -> Green -> Refactor`), reviewable vertical slices (`<= 400` authored changed lines per commit). Tasks run sequentially in order; every commit passes `make lint && make fmt && make test && make test-diff`.

---

## Task Breakdown

### `T1`: Configuration schema extensions
- **Covers Spec IDs:** `S1.1`
- **Dependencies:** `None`
- **Route:** `worker`
- **Risk Tier:** `high (shared configuration schema)`
- **Target Modules / Files:** `src/rag_system/config.py`, `configs/settings.yaml`, `tests/unit/conftest.py`, `tests/unit/test_config.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for every new settings rule in `S1.1` (`embedding.model`, `retrieval.mode`, `retrieval.bge_m3_min_score`, `retrieval.rrf_k`, `retrieval.prefetch_limit`, `retrieval.reranker.*`), boolean rejection on ints, `RAG_RETRIEVAL__RERANKER__ENABLED=true` and `false` env overrides, integer/`"yes"` rejection on `reranker.enabled`, non-finite float rejection, `dense` + `reranker.enabled=true` rejection, `RAG_RETRIEVAL__TOP_K=30` succeeding when `reranker.enabled=false`, and cross-field rules when `reranker.enabled=true` naming both keys and origins.
  - [ ] GREEN: `load_settings()` and `RetrievalSettings.dense_min_score()` pass all unit tests; `tests/unit/conftest.py` includes all new defaults.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T2`: Domain models, `RerankerError`, and `Reranker` protocol
- **Covers Spec IDs:** `S2.1`
- **Dependencies:** `T1`
- **Route:** `worker`
- **Risk Tier:** `high (domain/ports.py)`
- **Target Modules / Files:** `src/rag_system/domain/models.py`, `src/rag_system/domain/ports.py`, `src/rag_system/domain/errors.py`, `src/rag_system/domain/__init__.py`, `tests/fakes.py`, `tests/unit/test_ports.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for `RerankerError`, `ScoredChunk.dense_score`, `RetrievalMode`, `RetrievalResult`, `AnswerResult.degraded`, `Reranker` protocol compliance (`FakeReranker`), and zero third-party imports in `domain/`. (Existing `Embedder` and `VectorStore` protocols are extended in `T3b` and `T5a` alongside their concrete adapters so `mypy --strict` passes on every commit.)
  - [ ] GREEN: domain types, `Reranker` protocol, and `FakeReranker` pass all tests and `mypy --strict`.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T3a`: Multi-model ONNX registry and downloader (`model_files.py`)
- **Covers Spec IDs:** `S3.1`
- **Dependencies:** `T2`
- **Route:** `worker`
- **Risk Tier:** `medium`
- **Target Modules / Files:** `src/rag_system/retrieval/model_files.py`, `tests/unit/test_model_files.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for pinned `ModelSpec` registry (`e5-small`, `bge-m3`, `mmarco-minilm`), preserved backward-compatible aliases (`REVISION`, `MODEL`, `FILES`), unknown model `ValueError`, atomic download/hash verification per model, `e5-small` default backward compatibility, and `ModelFilesError` messages naming `rag download-models --model <key>`.
  - [ ] GREEN: `model_files.py` passes all unit tests (`<= 400` authored lines).
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T3b`: Multi-model dense encoder (`dense.py`) and `Embedder` protocol extension
- **Covers Spec IDs:** `S2.1`, `S3.2`
- **Dependencies:** `T3a`
- **Route:** `worker`
- **Risk Tier:** `high (retrieval/dense.py, domain/ports.py)`
- **Target Modules / Files:** `src/rag_system/domain/ports.py`, `src/rag_system/retrieval/dense.py`, `tests/fakes.py`, `tests/unit/test_ports.py`, `tests/unit/test_dense.py`, `tests/unit/test_ingest_command.py`, `tests/integration/test_ingest_command.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for `Embedder.dimension` and `Embedder.collection_slug` on `E5Embedder`, `OnnxEmbedder`, and `FakeEmbedder`; `create_encoder(cache_dir, model_key)` for `e5-small` (384, mean pooling, prefixes) and `bge-m3` (1024, CLS pooling, no prefixes, no `token_type_ids`); `--model <key>` recovery hint in `ModelFilesError` (updating `tests/unit/test_ingest_command.py` and `tests/integration/test_ingest_command.py`); output shape validation; and `embed_passages([]) == []`.
  - [ ] GREEN: `dense.py`, `Embedder` protocol, fakes, and ingest command tests pass all tests and `mypy --strict` (`<= 400` authored lines).
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T4`: Bilingual offline query processor (`query_processor.py`)
- **Covers Spec IDs:** `S4.1`
- **Dependencies:** `T2`
- **Route:** `worker`
- **Risk Tier:** `medium`
- **Target Modules / Files:** `src/rag_system/retrieval/query_processor.py`, `src/rag_system/generation/prompts.py`, `tests/unit/test_query_processor.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for `ProcessedQuery` `repr=False` redaction on `original`, `dense_query`, `sparse_query`, AND `expanded_terms`; `detect_language` on all 48 dataset cases + negative English cases; English passthrough (`expanded_terms == ()`); exact longest-phrase-consuming algorithm and the 3 worked calibration examples in `S4.1`; and `prompts.detect_language` re-export.
  - [ ] GREEN: `query_processor.py` passes all unit tests offline in `< 1 ms` per query.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T5a`: Qdrant multi-model collections, `recreate()`, single-RPC hybrid search, and `VectorStore` protocol
- **Covers Spec IDs:** `S2.1`, `S5.1`, `S5.2`
- **Dependencies:** `T3b`
- **Route:** `worker`
- **Risk Tier:** `high (retrieval/qdrant_store.py, domain/ports.py, RBAC)`
- **Target Modules / Files:** `src/rag_system/domain/ports.py`, `src/rag_system/retrieval/qdrant_store.py`, `tests/fakes.py`, `tests/unit/test_ports.py`, `tests/unit/test_qdrant_store.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for `VectorStore.recreate` and `VectorStore.search_hybrid` on `QdrantStore` and `MemoryStore`, model-specific collection names (`multilingual_e5_small_384`, `bge_m3_1024`), single `role_filter(role)` on both `Prefetch` branches AND outer `query_filter`, explicit `RrfQuery(rrf=Rrf(k=rrf_k))`, `with_vectors=[DENSE_VECTOR]`, true normalized cosine `dense_score` (tested with non-unit query and zero-norm rejection), missing/invalid dense vector rejection, 404/400/422 sanitized translation, and invalid argument checks.
  - [ ] GREEN: `QdrantStore`, `VectorStore` protocol, and `MemoryStore` pass all tests and `mypy --strict` (`<= 400` authored lines).
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T5b`: Safe `recreate` inside `ingest()` pipeline
- **Covers Spec IDs:** `S5.1`
- **Dependencies:** `T5a`
- **Route:** `worker`
- **Risk Tier:** `high (ingestion/pipeline.py)`
- **Target Modules / Files:** `src/rag_system/ingestion/pipeline.py`, `tests/unit/test_ingestion_pipeline.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for `ingest(..., recreate=True)` validating corpus and calling `embedder.load()` unconditionally BEFORE `store.recreate()`, asserting zero deletions on `CorpusError` or `ModelFilesError`, running `ingest()` followed by `ingest(recreate=True)` on an unchanged corpus and asserting `store.point_ids()` equals the full expected ID set with `added == len(corpus)`, `unchanged == 0`, `embedded == chunks`, and verifying incremental repair after an interrupted recreate.
  - [ ] GREEN: `ingest(..., recreate=False)` passes all unit tests.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T6`: Decoupled ONNX cross-encoder reranker (`reranker.py`)
- **Covers Spec IDs:** `S6.1`
- **Dependencies:** `T3a`
- **Route:** `worker`
- **Risk Tier:** `medium`
- **Target Modules / Files:** `src/rag_system/retrieval/reranker.py`, `tests/unit/test_reranker.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for `OnnxCrossEncoderReranker` with `encode_special_tokens=True` (`</s>` sentinel), over-long query raising `RerankerError`, `tokenizers.Truncation(max_length=512, strategy="only_second")`, `logits` shape validation, sigmoid normalization `(0.0, 1.0)`, stable descending sort, single daemon worker timeout raising `RerankerError`, immediate busy rejection on overlapping call, prompt process exit, and sanitized errors (no query/chunk sentinel).
  - [ ] GREEN: `reranker.py` passes all unit tests with mock ONNX session.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T7`: `HybridRetriever` orchestration, graceful degradation, and telemetry allowlist
- **Covers Spec IDs:** `S7.1`, `S7.3`
- **Dependencies:** `T4`, `T5a`, `T6`
- **Route:** `worker`
- **Risk Tier:** `high (retrieval/hybrid.py, observability/**, RBAC, PII)`
- **Target Modules / Files:** `src/rag_system/retrieval/hybrid.py`, `src/rag_system/observability/telemetry.py`, `tests/unit/test_hybrid.py`, `tests/unit/test_telemetry.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for `dense`, `hybrid`, and `hybrid + reranker` paths, rejecting `mode="dense"` with `reranker is not None`, effective `prefetch_limit`/`candidates` scaling for `top_k > 20`, dense `evidence_score` (never RRF score) in hybrid and degraded modes, reranker sigmoid `evidence_score` when active, graceful fallback to RRF (`degraded=True`, `reranked=False`, `retrieval.reranker_degraded` warning) on `RerankerError`/`ModelFilesError`, `force_degraded=True`, and telemetry redaction of query/chunk/expanded-term text.
  - [ ] GREEN: `HybridRetriever` and telemetry allowlist pass all unit tests.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T8`: `answer_question` integration with `HybridRetriever` and `degraded` flag
- **Covers Spec IDs:** `S7.2`
- **Dependencies:** `T7`
- **Route:** `worker`
- **Risk Tier:** `high (RBAC, PII)`
- **Target Modules / Files:** `src/rag_system/generation/service.py`, `tests/unit/test_generation_service.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for exact `answer_question` signature, rejecting both or neither of `retriever` and `(embedder, store)` with `ValueError`, selecting `reranker_min_score` when `reranked=True` vs `min_score` when `reranked=False` (including degraded fallback), propagating `degraded=True` to `AnswerResult` and logs, and preserving backward compatibility for `(embedder, store)` callers.
  - [ ] GREEN: `answer_question` passes all unit tests.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T9`: Retrieval evaluation runner (`retrieval_runner.py`) with modes, reranker, and latency stats
- **Covers Spec IDs:** `S8.3`
- **Dependencies:** `T7`
- **Route:** `worker`
- **Risk Tier:** `high (RBAC)`
- **Target Modules / Files:** `src/rag_system/evaluation/retrieval_runner.py`, `tests/unit/test_retrieval_runner.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for `evaluate_retrieval_pipeline` (and backward-compatible `evaluate_dense_retrieval`) running `HybridRetriever`, computing linear-interpolated `p50_ms`, `p95_ms`, `mean_ms` strictly over `retriever.retrieve()`, counting `degraded_count`, and checking `rbac_leaks` across every case in every mode.
  - [ ] GREEN: `retrieval_runner.py` passes all unit tests.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T10a`: CLI `doctor` (`>= 1.16.0`), `download-models`, `ingest`, and `reindex`
- **Covers Spec IDs:** `S8.1`, `S8.2`
- **Dependencies:** `T5b`
- **Route:** `worker`
- **Risk Tier:** `high (RBAC, ingestion)`
- **Target Modules / Files:** `src/rag_system/cli/main.py`, `tests/unit/test_doctor.py`, `tests/unit/test_ingest_command.py`, `tests/unit/test_reindex_command.py`, `tests/integration/test_ingest_command.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for `MINIMUM_QDRANT = (1, 16, 0)` (rejecting `1.15.3`, accepting `1.16.0`), `rag download-models [--model ...]` (default includes reranker when enabled; `--model all` partial failure behavior), `rag reindex [--embedder] [--recreate]` passing `recreate` into `ingest()` and printing `rag reindex --embedder <key>` recovery messages on interrupt/failure, and updated `ingest` tests. Keep `_create_encoder(cache_dir, model_key="e5-small")` with 1-arg calls in `ask`/`eval-retrieval` until `T10b` so existing tests stay green.
  - [ ] GREEN: all CLI unit tests pass (`<= 400` authored lines).
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T10b`: CLI `eval-retrieval` and `ask` updates + existing test alignment
- **Covers Spec IDs:** `S8.3`, `S8.4`, `S9.1`
- **Dependencies:** `T8`, `T9`, `T10a`
- **Route:** `worker`
- **Risk Tier:** `high (RBAC, PII)`
- **Target Modules / Files:** `src/rag_system/cli/main.py`, `tests/unit/test_eval_retrieval_command.py`, `tests/unit/test_ask_command.py`, `tests/unit/test_ask_failures.py`, `tests/integration/test_ask_e2e.py`, `tests/integration/test_eval_retrieval_e2e.py`, `tests/integration/test_real_model.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for `rag eval-retrieval [--mode] [--embedder] [--rerank/--no-rerank]` (`--k 21`, `--k 50`, `--mode dense --rerank` exit `2`, reranker load failure exit `1`, latency & `degraded_count` output), `rag ask` using `HybridRetriever` with eager reranker load degradation (`degraded=true`, exit `0`), model-specific `dense_min_score`, pinned Phase 3 dense baseline test (`rag reindex --embedder e5-small` + `--mode dense --embedder e5-small --no-rerank`), and pinned `RAG_EMBEDDING__MODEL=e5-small` in `test_real_model.py`.
  - [ ] GREEN: all unit and `make e2e` integration tests pass (`<= 400` authored lines).
- **Verification Command:** `make lint && make fmt && make test && make test-diff && make e2e`
- **Status:** `[ ] pending`

### `T11a`: Real-model offline benchmarks (`calibration` -> freeze -> `report`) and docs
- **Covers Spec IDs:** `S9.2`, `S9.3`
- **Dependencies:** `T10b`
- **Route:** `worker`
- **Risk Tier:** `high (shared configuration schema, real-model verification)`
- **Target Modules / Files:** `configs/settings.yaml`, `README.md`, `specs/04-hybrid-retrieval/handoff.md`, `docs/adr/0004-hybrid-retrieval-multi-model-and-reranker.md`
- **Acceptance Criteria:**
  - [ ] Run `rag reindex --embedder bge-m3`, evaluate all 4 configurations on `calibration` first (`$0` LLM cost, including a `TIMEOUT_SECONDS=15.0` quality-only reranker run if `2.0 s` degrades), and measure top-1 `calibration` scores (12 answerable, 4 in-domain abstain, 3 off-topic) for `bge-m3` dense and `mmarco-minilm` reranker sigmoid.
  - [ ] Apply the `S9.2` selection rules strictly on `calibration`: if `e5-small` hybrid misses its gate, revert `retrieval.mode` to `dense`, record numbers, and stop for human decision; update `configs/settings.yaml` only if a candidate meets every `S9.2` criterion (including evidence-gate separation).
  - [ ] Freeze defaults, run `--split report` once across configurations, record exact tables in `handoff.md` and `README.md`, and mark `ADR-0004` `Accepted`.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T11b`: Hybrid, reindex, and evidence-gate integration tests (Qdrant + `model`-marked)
- **Covers Spec IDs:** `S9.1`, `S9.2`
- **Dependencies:** `T11a`
- **Route:** `worker`
- **Risk Tier:** `high (RBAC, real-model verification)`
- **Target Modules / Files:** `tests/integration/test_hybrid_retrieval_e2e.py`
- **Acceptance Criteria:**
  - [ ] Add integration tests verifying real Qdrant single-RPC hybrid RBAC filtering (dense + sparse + outer filter) and `rag reindex --recreate`, plus `model`-marked tests asserting in an isolated collection that the selected default configuration achieves `rbac_leaks == 0`, `Recall@5 >= 0.85`, `recall_gap <= 0.10`, and that its evidence gate passes all 12 answerable `calibration` cases and rejects all 3 off-topic queries.
  - [ ] Run full verification: `make lint && make fmt && make test && make test-diff && make scan && make e2e && uv run --no-sync pytest -m model`.
- **Verification Command:** `make lint && make fmt && make test && make test-diff && make scan && make e2e`
- **Status:** `[ ] pending`

---

## Quality & Verification Gates

- Every slice passes `make lint && make fmt && make test && make test-diff` before commit (`<= 400` authored changed lines per commit).
- Full phase passes `make scan`, `make e2e`, and `uv run --no-sync pytest -m model` (`$0` Anthropic API spend).
- Cross-vendor adversarial verification (`--reviewer claude`) runs after `T11b` on the full diff and parent-executed evidence before closing the spec.
