# Specification: `04-hybrid-retrieval`

- **Change ID:** `04-hybrid-retrieval`
- **Tier:** `Tier 3` (High-Risk Surfaces: `src/rag_system/domain/ports.py`, `src/rag_system/retrieval/dense.py`, `src/rag_system/retrieval/hybrid.py`, `src/rag_system/retrieval/qdrant_store.py`, `src/rag_system/observability/**`; domains: `RBAC`, `PII and compensation data`, shared configuration schemas)
- **Surfaces:** `src/rag_system/config.py`, `configs/settings.yaml`, `src/rag_system/domain/**`, `src/rag_system/ingestion/pipeline.py`, `src/rag_system/retrieval/**`, `src/rag_system/generation/prompts.py`, `src/rag_system/generation/service.py`, `src/rag_system/evaluation/retrieval_runner.py`, `src/rag_system/observability/telemetry.py`, `src/rag_system/cli/main.py`, `tests/**`, `docs/adr/0004-hybrid-retrieval-multi-model-and-reranker.md`, `README.md`
- **Product Brief:** `docs/product-brief.md`; `docs/ARCHITECTURE.md` (sections 3, 4, 7, 8, 9, 10, and 12, Phase 4)
- **Status:** `Approved`
- **Approved By:** `Federico de la Vega`
- **Approval Date:** `2026-12-29`
- **Review Gate:** `auto`
- **Baseline Commit:** `e614d90f2682ce4c836c639136f94e37a9eb944d`
- **Created:** `2026-12-28`

---

## 1. Objective

Phase 3 delivered dense-only retrieval with `intfloat/multilingual-e5-small`. On `calibration`, `Recall@5` is `0.8750`, but `recall_gap` between Spanish (`0.9333`) and English (`0.8167`) is `0.1167` — exceeding the `<= 0.10` target — and exact-term or multi-document queries do not leverage Qdrant's server-side BM25 sparse vectors. There is also no way to index and compare a second embedding model (`bge-m3`) or test an optional reranker.

**Outcome:** The retrieval pipeline supports bilingual ES→EN BM25 query expansion (`$0` offline glossary), single-RPC hybrid search in Qdrant (Dense + BM25 + explicit RRF `k=60`) with the single `role_filter(role)` applied to every branch and dense cosine similarity preserved for the evidence gate, a multi-model ONNX registry (`e5-small` and quantized `bge-m3`) with `rag reindex --embedder <model> [--recreate]` and 1 collection per model, and an optional decoupled ONNX cross-encoder reranker (`mmarco-minilm`, disabled by default) with single-worker timeout and graceful degradation to RRF (`degraded=True`). `rag eval-retrieval` compares `e5-small` dense, `e5-small` hybrid, `bge-m3` hybrid, and reranker experiments offline (`$0` LLM cost) with latency reporting (`p50`/`p95`) and `0` RBAC leaks.

Retries, circuit breakers, response caching, rate limiting, and DeepEval judging remain out of scope for Phases 5–6.

## 2. Assumptions & Preconditions

All were checked on 2026-12-28 against `main` (`e614d90`) and local Qdrant `1.20.4` (`qdrant-client 1.21.0`) on an Intel Core i3-10110U (2 physical cores / 4 logical threads, x86-64 AVX2) with 14 GB RAM and 60 GB free disk.

- `A1` **(Phase 3 baseline):** `rag eval-retrieval --split all --k 5` with `e5-small` dense-only measured:
  - `calibration` (`cases=16`, `answer_cases=12`, `rbac_leaks=0`): `Recall@5=0.8750` (`en=0.8167`, `es=0.9333`, `recall_gap=0.1167`), `Precision@5=0.5833`, `HitRate@5=1.0000`, `MRR=0.9028`, `nDCG@5=0.8467`.
  - `report` (`cases=32`, `answer_cases=22`, `rbac_leaks=0`): `Recall@5=0.9545` (`en=0.9545`, `es=0.9545`, `recall_gap=0.0000`), `Precision@5=0.5727`, `HitRate@5=1.0000`, `MRR=0.9432`, `nDCG@5=0.9319`.
- `A2` **(Qdrant RRF & minimum version):** Configurable RRF `k` (`RrfQuery(rrf=Rrf(k=...))`) was introduced in Qdrant `1.16.0`. Verified on local Qdrant `1.20.4` (`qdrant-client 1.21.0`) that `query_points(..., prefetch=[Prefetch(dense), Prefetch(sparse)], query=RrfQuery(rrf=Rrf(k=60)), query_filter=flt, with_payload=True, with_vectors=[DENSE_VECTOR])` succeeds in a single RPC and returns both the RRF score (`~0.033`) and the stored float32 L2-normalized dense vector (`dot(q, d) = 0.87532`).
- `A3` **(Calibration raw BM25/RRF probe):** Without ES→EN expansion on `calibration`, raw BM25 achieved `Recall@5=0.9083` (`en=0.9333`, `es=0.8833`, `gap=0.0500`, `MRR=0.9583`, `nDCG@5=0.8993`) and raw RRF (`k=60`, `prefetch=20`) achieved `Recall@5=0.8750` (`en=0.9000`, `es=0.8500`, `gap=0.0500`, `MRR=0.9028`, `nDCG@5=0.8486`). The `report` split was not inspected during spec authoring.
- `A4` **(Locally verified Hugging Face ONNX files, graphs, & reranker CPU latency):** All three models were downloaded into `.models/<revision>/`, SHA-256 verified, and loaded on `CPUExecutionProvider` on 2026-12-28:
  - `e5-small`: `intfloat/multilingual-e5-small` @ `614241f622f53c4eeff9890bdc4f31cfecc418b3` (`465 MiB` total: `onnx/model.onnx` `449 MiB`, `onnx/tokenizer.json` `17 MiB`; `384` dim, `512` max tokens, mean pooling, `passage: `/`query: ` prefixes; inputs `input_ids`, `attention_mask`, `token_type_ids`; output `last_hidden_state` `[B, S, 384]`).
  - `bge-m3`: `Xenova/bge-m3` @ `4de13258303883538bd53b696b452bf8099f0858` (`onnx/model_int8.onnx` -> local `model.onnx`, 568.5 MB, `sha256:a206e10e995aa2a833924bcd725ba5dd6c3425cd34bac3cf2b5677cd2a1c51d6`; `tokenizer.json`, 17.1 MB, `sha256:6710678b12670bc442b99edc952c4d996ae309a7020c1fa0096dd245c2faf790`; `1024` dim, `8192` max tokens, XLM-RoBERTa `pad_token_id=1`, CLS pooling, no prefixes; inputs `input_ids` `int64 [B, S]`, `attention_mask` `int64 [B, S]`; output `last_hidden_state` `float32 [B, S, 1024]`).
  - `mmarco-minilm`: `cross-encoder/mmarco-mMiniLMv2-L12-H384-v1` @ `1427fd652930e4ba29e8149678df786c240d8825` (`onnx/model_quint8_avx2.onnx` -> local `model.onnx`, 118.6 MB, `sha256:6c2513767fb63d008a4377bef7a7a3555433d9436342bb53e35a3a72ffc52d4b`; `tokenizer.json`, 17.1 MB, `sha256:62c24cdc13d4c9952d63718d6c9fa4c287974249e16b7ade6d5a85e7bbb75626`; `512` max tokens, XLM-RoBERTa `pad_token_id=1`; inputs `input_ids` `int64 [B, S]`, `attention_mask` `int64 [B, S]`; output `logits` `float32 [B, 1]`). CPU latency probe with `tokenizers.Truncation(max_length=512, strategy="only_second")` on 15 pairs of `max_len=261` tokens measured `2165.9 ms` and `2215.5 ms` (~2.2 s) on the 2-core / 4-thread CPU.
- `A5` **(Dependencies):** Zero new runtime or development dependencies are added (`docs/adr/0004-hybrid-retrieval-multi-model-and-reranker.md`).

## 3. Acceptance Criteria (Deterministic & Falsifiable)

### `S1`: Configuration Schema Extensions

- **`S1.1`:**
  - **Given:** these new settings in `configs/settings.yaml`, each overridable via `RAG_<SECTION>__<KEY>` (and nested `RAG_RETRIEVAL__RERANKER__<KEY>`):

    | Key | Default Value | Rule |
    | :--- | :--- | :--- |
    | `embedding.model` | `bge-m3` *(amended 2026-12-29 from `e5-small` via human `S9.2` exception)* | One of `e5-small`, `bge-m3` |
    | `retrieval.mode` | `hybrid` | One of `dense`, `hybrid` |
    | `retrieval.min_score` | `0.80` | Finite float from `0.0` to `1.0` (dense evidence threshold for `e5-small`) |
    | `retrieval.bge_m3_min_score` | `0.50` | Finite float from `0.0` to `1.0` (dense evidence threshold for `bge-m3`, verified on `calibration` in `S9.2`) |
    | `retrieval.rrf_k` | `60` | Integer from `1` to `1000` (booleans rejected) |
    | `retrieval.prefetch_limit` | `20` | Integer from `1` to `200` (booleans rejected); no cross-field cap against `top_k` (`HybridRetriever` raises effective prefetch to at least `candidate_limit`, keeping `RAG_RETRIEVAL__TOP_K=1..50` valid) |
    | `retrieval.reranker.enabled` | `false` | Boolean accepting YAML `true`/`false` and case-insensitive strings `"true"`/`"false"` (for env overrides `RAG_RETRIEVAL__RERANKER__ENABLED=true|false`); integers (`0`/`1`) and all other strings rejected |
    | `retrieval.reranker.model` | `mmarco-minilm` | One of `mmarco-minilm` |
    | `retrieval.reranker.candidates` | `15` | Integer from `1` to `100` (booleans rejected); cross-field rules `>= retrieval.top_k` and `<= retrieval.prefetch_limit` enforced **only when `retrieval.reranker.enabled` is `true`** |
    | `retrieval.reranker.timeout_seconds` | `2.0` | Finite float `> 0` |
    | `retrieval.reranker.min_score` | `0.50` | Finite float from `0.0` to `1.0` |

  - **When:** `load_settings()` runs with missing keys, invalid enum values, booleans for ints, integers or `"yes"` for `reranker.enabled`, non-finite floats, `retrieval.mode == "dense"` with `retrieval.reranker.enabled == True`, or (when `reranker.enabled == True`) `reranker.candidates < top_k` or `reranker.candidates > prefetch_limit`; AND when `RAG_RETRIEVAL__TOP_K=30` runs with `reranker.enabled == False`, and when `RAG_RETRIEVAL__RERANKER__ENABLED=true` / `false` runs via environment variables.
  - **Then:** invalid combinations raise `SettingsError` naming the offending key(s) and origin(s), never the rejected value (cross-field errors name both keys with origins). `RAG_RETRIEVAL__TOP_K=30` with `reranker.enabled == False` succeeds; `RAG_RETRIEVAL__RERANKER__ENABLED=true` and `false` parse to `True` and `False`. `RetrievalSettings.dense_min_score(model_key)` returns `min_score` for `"e5-small"` and `bge_m3_min_score` for `"bge-m3"`.

### `S2`: Domain Models, Errors, and Protocols (`domain/`)

- **`S2.1`:**
  - **Given:** `src/rag_system/domain/models.py`, `ports.py`, and `errors.py`.
  - **When:** inspected and imported.
  - **Then:** `domain/` imports only Python stdlib. It defines/updates:
    - Error: `RerankerError(Exception)`.
    - `ScoredChunk(chunk: Chunk, score: float, dense_score: float | None = None)`.
    - `RetrievalMode = Literal["dense", "hybrid"]`.
    - `RetrievalResult(hits: tuple[ScoredChunk, ...], evidence_score: float, language: Literal["es", "en"], mode: RetrievalMode, degraded: bool = False, reranked: bool = False)`.
    - `AnswerResult` adds `degraded: bool = False`.
    - `Reranker` protocol with `model: str`, `load() -> None`, and `rerank(query: str, chunks: Sequence[Chunk], *, top_k: int, timeout_seconds: float) -> Sequence[ScoredChunk]`.
    - `Embedder` protocol adds `dimension: int` and `collection_slug: str` (added in `T3b` alongside `dense.py`).
    - `VectorStore` protocol adds `recreate() -> None` and `search_hybrid(dense_query: Vector, sparse_query: str, role: Role, limit: int, *, rrf_k: int, prefetch_limit: int) -> Sequence[ScoredChunk]` (added in `T5a` alongside `qdrant_store.py`).

### `S3`: Multi-Model ONNX Registry & Local Encoders

- **`S3.1` (`model_files.py` registry & downloads):**
  - **Given:** pinned `ModelSpec` registry in `src/rag_system/retrieval/model_files.py` for keys `e5-small`, `bge-m3`, and `mmarco-minilm` (exact repos, revisions, remote paths, local filenames `model.onnx`/`tokenizer.json`, and SHA-256 digests from `A4`), preserving module-level aliases `REVISION`, `MODEL`, and `FILES` for `e5-small` backward compatibility.
  - **When:** `model_directory(cache_dir, model_key)`, `are_installed(cache_dir, model_key)`, and `download_models(cache_dir, model_key)` run.
  - **Then:**
    - `model_key` defaults to `"e5-small"` so existing callers keep Phase 2/3 layout (`cache_dir / spec.revision`).
    - Each model downloads atomically to a temp directory, verifies every SHA-256 digest, and renames into `cache_dir / spec.revision`.
    - Unknown `model_key` raises `ValueError`.
    - Any missing/damaged file or download failure raises `ModelFilesError` whose message names the exact recovery command `rag download-models --model <key>` and leaves no partial directory installed.
- **`S3.2` (`dense.py` multi-model ONNX adapter):**
  - **Given:** `create_encoder(cache_dir, model_key)` returning `(Tokenizer, Embedder)` for `"e5-small"` and `"bge-m3"` (keeping `E5Tokenizer` and `E5Embedder` importable for backward compatibility).
  - **When:** encoding passages and queries with mock ONNX sessions and real tokenizers.
  - **Then:**
    - `e5-small`: `dimension=384`, `collection_slug="multilingual_e5_small_384"`, `max_input_tokens=512`, prefixes `"passage: "` / `"query: "`, attention-masked mean pooling + L2 normalization.
    - `bge-m3`: `dimension=1024`, `collection_slug="bge_m3_1024"`, `max_input_tokens=8192`, no prefixes (`""`), CLS pooling (`hidden[:, 0, :]`) + L2 normalization, passes `token_type_ids` only when `"token_type_ids"` is in the ONNX session's input names (matching `A4`).
    - Both adapters read output `"last_hidden_state"`, validate shape `(batch, seq_len, dimension)`, reject inputs exceeding `max_input_tokens` with `ValueError` (never truncating), disable ONNX Runtime telemetry (`ORT_DISABLE_TELEMETRY=1`) before import, and return `[]` on `embed_passages([])` without calling the ONNX session.

### `S4`: Bilingual Query Processor (`query_processor.py`)

- **`S4.1`:**
  - **Given:** `detect_language(text)` and `process_query(text) -> ProcessedQuery` in `src/rag_system/retrieval/query_processor.py` (with `detect_language` re-exported from `generation/prompts.py`) and the frozen ES→EN domain glossary below:
    - **Matching algorithm:** lowercase `text`, strip combining diacritics (NFKD), extract alphanumeric tokens via `[a-z0-9]+`. Scan left-to-right with index `i`: if any phrase matches starting at `i`, select the **longest matching phrase**, append its English terms (deduplicating while preserving first-seen order), and **consume** all tokens of that phrase (`i += len(phrase)`). Otherwise look up `tokens[i]` in the unigram table, append its English terms (deduplicating in first-seen order), and advance `i += 1`.
    - **Phrases:** `fecha de inicio -> ("start", "date")`, `tarifa mensual -> ("monthly", "fee")`, `pago mensual -> ("monthly", "payment")`, `cantidad de empleados -> ("headcount", "employees")`, `numero de contrato -> ("contract", "number")`, `oferta publica -> ("ipo", "public")`, `simbolo bursatil -> ("ticker", "stock")`, `companias de seguros -> ("insurance", "companies")`, `renovacion automatica -> ("automatic", "renewal")`, `plan basico -> ("basic", "tier")`.
    - **Unigrams:** `salario`/`salarios` -> `("salary", "compensation")`, `sueldo` -> `("salary", "compensation")`, `tarifa`/`tarifas` -> `("pricing", "fee")`, `precio`/`precios` -> `("price", "pricing")`, `cuesta`/`costo` -> `("price", "cost")`, `contrato`/`contratos` -> `("contract", "contracts")`, `renovacion` -> `("renewal",)`, `vigente`/`vigentes`/`activo`/`activos` -> `("active", "renewal")`, `reestructuro`/`reestructuracion` -> `("restructure", "restructuring")`, `empleado`/`empleados` -> `("employee", "headcount")`, `resumen` -> `("overview", "summary")`, `empresa`/`compania` -> `("company",)`, `producto`/`productos` -> `("product",)`, `soporte` -> `("support",)`, `evaluacion`/`desempeno` -> `("performance", "review")`, `ubicacion` -> `("location",)`, `historia` -> `("history",)`, `cultura` -> `("culture",)`, `carrera`/`carreras` -> `("careers",)`, `cliente`/`clientes` -> `("client", "customer")`, `mensual` -> `("monthly",)`, `anual` -> `("annual",)`, `fecha` -> `("date",)`, `inicio` -> `("start",)`, `vencimiento`/`duracion` -> `("term", "duration")`.
  - **When:** called on English queries, accented and unaccented Spanish queries, and all 48 cases of `evals/dataset.jsonl`.
  - **Then:**
    - `ProcessedQuery(original, language, dense_query, sparse_query, expanded_terms)` sets `repr=False` on `original`, `dense_query`, `sparse_query`, AND `expanded_terms` (tested with a sentinel).
    - `detect_language` matches all 48 dataset labels and English negative tests (`Los Angeles`, `son`).
    - For `language == "en"`: `dense_query == original`, `sparse_query == original`, `expanded_terms == ()`.
    - For `language == "es"`: `dense_query == original`, `sparse_query` is `original` if `expanded_terms` is empty else `f"{original} {' '.join(expanded_terms)}"`, matching these exact worked calibration examples:
      - `"¿Cuáles son las tarifas de Markellm para las compañías de seguros?"` -> `("pricing", "fee", "insurance", "companies")`.
      - `"¿Cuál es el número de contrato y la tarifa mensual del contrato de Lifellm con Evergreen Life Insurance?"` -> `("contract", "number", "monthly", "fee", "contracts")`.
      - `"¿Cuándo se reestructuró Insurellm y cómo cambió su cantidad de empleados desde su pico de 2020?"` -> `("restructure", "restructuring", "headcount", "employees")`.
    - Purely offline (`$0` cost, zero network calls).

### `S5`: Qdrant Hybrid Search, Single RBAC Filter, and Safe Recreate

- **`S5.1` (Model-aware collections and safe recreate inside `ingest`):**
  - **Given:** `QdrantStore(client, settings, *, dimension=384, collection_slug="multilingual_e5_small_384")` and `ingest(..., recreate: bool = False)` in `src/rag_system/ingestion/pipeline.py`.
  - **When:** instantiated for `e5-small` vs `bge-m3`, and when `ingest(..., recreate=True)` runs on an already-current corpus (happy path), under `CorpusError`, under `ModelFilesError`, or after interruption post-deletion.
  - **Then:**
    - `store.collection == f"{settings.collection_prefix}_{collection_slug}"` (e.g. `insurellm_multilingual_e5_small_384`, `insurellm_bge_m3_1024`).
    - `prepare()` creates and validates dense `(dimension, COSINE)`, sparse `Modifier.IDF`, and `KEYWORD` payload indexes (`access_level`, `doc_id`). `recreate()` deletes `self.collection` if it exists and calls `prepare()`.
    - Inside `ingest(..., recreate=True)`:
      1. Corpus validation (`_split_corpus`) and unconditional `embedder.load()` MUST succeed **before** `store.recreate()` is called. Any `CorpusError` or `ModelFilesError` performs **zero** deletions on the existing collection.
      2. After `store.recreate()`, stored state is treated as empty (`stored = {}`, never skipping unchanged documents), and every document is embedded and inserted.
      3. On success (even on an unchanged, previously indexed corpus), `store.point_ids()` equals the full expected chunk-ID set for every document, and `IngestionReport` reports `added == len(corpus)`, `updated == 0`, `removed == 0`, `unchanged == 0`, and `embedded == chunks`.
      4. If interrupted after `store.recreate()`, a subsequent incremental `ingest(..., recreate=False)` repairs and completes the index.
- **`S5.2` (Single-RPC hybrid search with RBAC on every branch & dense cosine score):**
  - **Given:** `QdrantStore.search_hybrid(dense_query, sparse_query, role, limit, *, rrf_k, prefetch_limit)`.
  - **When:** called with unit or non-unit `dense_query`, zero-norm `dense_query`, invalid `limit < 1`, `rrf_k < 1`, `prefetch_limit < limit`, non-`Role`, missing collection (`404`), or server query rejection (`400`/`422`).
  - **Then:**
    - Validates `dense_query` has positive finite L2 norm (zero or non-finite norm raises `ValueError`).
    - Calls `role_filter(role)` once and passes that exact filter to **both** `Prefetch(using="dense", filter=readable, limit=prefetch_limit)` and `Prefetch(using="sparse", filter=readable, limit=prefetch_limit)`, AND as outer `query_filter=readable`.
    - Uses `query=models.RrfQuery(rrf=models.Rrf(k=rrf_k))` (explicit `k`, never default `2`), `limit=limit`, `with_payload=True`, `with_vectors=[DENSE_VECTOR]`.
    - For each returned point, validates the returned dense vector exists, has length `== len(dense_query)`, has all finite floats, and has positive L2 norm (else `VectorStoreError`); computes true float64 cosine similarity `dot(dense_query, vec) / (norm(dense_query) * norm(vec))` clamped to `[-1.0, 1.0]` (matching direct cosine similarity within `abs_tol=1e-5` even for non-unit queries), and returns `ScoredChunk(chunk=..., score=point.score, dense_score=dense_score)`.
    - Missing collection (`404`) raises `VectorStoreError` suggesting `rag ingest` / `rag reindex`; server `400`/`422` raises sanitized `VectorStoreError("Qdrant: HTTP <status>; run `docker compose logs qdrant`")`; invalid arguments raise `ValueError`/`TypeError`.
    - Zero unauthorized chunks are returned for `viewer`, `sales`, or `hr` in both dense and sparse branches.

### `S6`: Decoupled Cross-Encoder Reranker (`reranker.py`)

- **`S6.1` (`OnnxCrossEncoderReranker`):**
  - **Given:** `OnnxCrossEncoderReranker(cache_dir, model_key="mmarco-minilm")` in `src/rag_system/retrieval/reranker.py`.
  - **When:** `load()` and `rerank(query, chunks, *, top_k, timeout_seconds)` run with mock or real ONNX sessions.
  - **Then:**
    - Empty `chunks` returns `[]`; `top_k < 1` or `timeout_seconds <= 0` raises `ValueError`.
    - Uses `encode_special_tokens=True` so text such as `</s>` is encoded as plain text (tested with a `</s>` sentinel).
    - Checks before pair truncation that the encoded query alone leaves room for at least 1 passage token (`len(query_ids) + 4 < 512`, accounting for `<s> q </s> </s> p </s>`); if not, raises `RerankerError("query exceeds reranker token budget")`. Otherwise truncates `(query, chunk.indexed_text)` with `tokenizers.Truncation(max_length=512, strategy="only_second")`.
    - Reads output `"logits"`, validates shape `(batch, 1)` and finiteness, applies `1 / (1 + exp(-logit))` sigmoid normalization into `(0.0, 1.0)`, sorts descending (stable tie-break by original RRF order), and returns top `top_k` `ScoredChunk` objects.
    - Runs inference on a single persistent **daemon** worker thread (`daemon=True`, never `ThreadPoolExecutor`) with at most one inference in flight:
      - If a call exceeds `timeout_seconds`, raises `RerankerError("reranker timed out")` immediately.
      - If a subsequent `rerank()` arrives while the daemon worker is still busy from a prior timeout, it raises `RerankerError("reranker worker busy")` immediately without queuing or spawning extra threads.
      - Process exit is not blocked by a timed-out daemon worker (tested).
    - Wraps ALL tokenizer, ONNX runtime, and output-shape errors in `RerankerError` without quoting `query` or `chunk.text`.

### `S7`: Hybrid Retriever Orchestration, `answer_question`, & Telemetry

- **`S7.1` (`HybridRetriever` & graceful degradation):**
  - **Given:** `HybridRetriever(embedder, store, *, mode, rrf_k, prefetch_limit, reranker=None, reranker_candidates=15, reranker_timeout_seconds=2.0, force_degraded=False)` in `src/rag_system/retrieval/hybrid.py`.
  - **When:** `retrieve(question, role, *, top_k)` runs in `dense`, `hybrid`, and `hybrid + reranker` modes.
  - **Then:**
    - Rejects `mode == "dense"` with `reranker is not None` in `__init__` via `ValueError`.
    - Runs `process_query(question)` and embeds `processed.dense_query` via `embedder.embed_query`.
    - In `mode == "dense"`: calls `store.search(dense_vector, role, top_k)` and sets `evidence_score = max(h.score for h in hits)` (`0.0` if empty), `degraded=False`, `reranked=False`.
    - In `mode == "hybrid"`: computes effective `candidate_limit = max(top_k, reranker_candidates)` if `reranker is not None` else `top_k` and `eff_prefetch = max(prefetch_limit, candidate_limit)`; calls `store.search_hybrid(dense_vector, processed.sparse_query, role, candidate_limit, rrf_k=rrf_k, prefetch_limit=eff_prefetch)`.
    - Without reranker: `evidence_score = max(h.dense_score for h in hits)` (`0.0` if empty; never RRF score), `degraded=force_degraded`, `reranked=False`.
    - With reranker: calls `reranker.rerank(question, [h.chunk for h in hits], top_k=top_k, timeout_seconds=reranker_timeout_seconds)`. On success, returns reranked top-`k` with `reranked=True`, `degraded=False`, `evidence_score = max(h.score for h in reranked_hits)`.
    - **Graceful degradation:** if `reranker.rerank` raises `RerankerError` or `ModelFilesError`, logs `retrieval.reranker_degraded` (WARNING, safe fields only), returns the top-`k` RRF hits with `degraded=True`, `reranked=False`, and `evidence_score = max(h.dense_score for h in rrf_top_k)`.
- **`S7.2` (`answer_question` exact signature & threshold selection):**
  - **Given:** `answer_question(question: str, role: Role, *, embedder: Embedder | None = None, store: VectorStore | None = None, retriever: HybridRetriever | None = None, llm: LLMClient, top_k: int, min_score: float, reranker_min_score: float = 0.50, budget_spent_usd: float, budget_limit_usd: float, as_of_date: date | None = None) -> AnswerResult` in `src/rag_system/generation/service.py`.
  - **When:** called with `retriever` OR `(embedder, store)` OR invalid combination (both or neither).
  - **Then:**
    - Passing both `retriever` and `embedder`/`store`, or passing neither, raises `ValueError`.
    - With `retriever`: selects `reranker_min_score` when `retrieval.reranked` is `True`, and `min_score` when `retrieval.reranked` is `False` (including dense, hybrid without reranker, and degraded fallback); propagates `degraded=retrieval.degraded` to `AnswerResult.degraded` and logs.
    - With `(embedder, store)` (Phase 3 compatibility): runs dense search using `min_score` and `degraded=False`.
- **`S7.3` (Telemetry privacy):**
  - **Given:** `ALLOWED_FIELDS` in `src/rag_system/observability/telemetry.py`.
  - **When:** `retrieval.reranker_degraded`, `reindex.completed`, `eval_retrieval.completed`, `ask.completed`, and `ask.abstained` log events.
  - **Then:** only safe non-content fields are added (`mode`, `degraded`, `reranked`, `embedder`, `collection`, `expanded_term_count`, `p50_ms`, `p95_ms`). Query text, expanded-term text, chunk text, and API keys remain redacted even at `RAG_LOG_LEVEL=DEBUG`.

### `S8`: CLI Commands (`doctor`, `download-models`, `ingest`, `reindex`, `eval-retrieval`, `ask`)

- **`S8.1` (`rag doctor` & `rag download-models`):**
  - **Given:** `MINIMUM_QDRANT = (1, 16, 0)` in `src/rag_system/cli/main.py` and `rag download-models [--model e5-small|bge-m3|mmarco-minilm|all]`.
  - **When:** `rag doctor` runs against Qdrant `1.15.3` vs `1.16.0`, and `rag download-models` runs with no flags, a specific `--model`, or `--model all`.
  - **Then:**
    - `rag doctor` rejects Qdrant `< 1.16.0` (exit `1`) and accepts `>= 1.16.0`.
    - Default `rag download-models` (no flag) downloads `settings.embedding.model`, plus `settings.retrieval.reranker.model` if `settings.retrieval.reranker.enabled` is `True`.
    - `--model all` downloads `("e5-small", "bge-m3", "mmarco-minilm")` in order; each installs atomically; if a later model fails, earlier installed models stay intact and the command exits `1` naming the failed model. Invalid `--model` exits `2`.
- **`S8.2` (`rag reindex` & `rag ingest`):**
  - **Given:** `rag reindex [--embedder e5-small|bge-m3] [--recreate]`.
  - **When:** invoked.
  - **Then:**
    - Passing `--recreate` is explicit user authorization for rebuilding that model's collection.
    - Resolves `embedder_key = embedder or settings.embedding.model`, builds `(tokenizer, embedder)` and `QdrantStore(client, settings.qdrant, dimension=embedder.dimension, collection_slug=embedder.collection_slug)`, and calls `ingest(..., recreate=recreate)` so corpus validation and `embedder.load()` complete BEFORE any deletion (`S5.1`).
    - Prints counts, contract coverage, `collection=...`, `embedding_model=...`, and `index_version=...`.
    - On `KeyboardInterrupt` or unexpected `Exception`, `rag reindex` prints a recovery message naming `rag reindex --embedder <key>` (without `--recreate`), never `rag ingest`.
    - `rag ingest` respects `settings.embedding.model` (default `bge-m3` per `S1.1`). Invalid `--embedder` exits `2`; `CorpusError`/`ModelFilesError`/`VectorStoreError` exits `1` (with zero deletions on corpus/model failure).
- **`S8.3` (`rag eval-retrieval` multi-mode, latency, & reranker load):**
  - **Given:** `rag eval-retrieval [--dataset ...] [--split all|calibration|report] [--k 5] [--mode dense|hybrid] [--embedder e5-small|bge-m3] [--rerank/--no-rerank] [--json]`.
  - **When:** invoked (`$0` LLM calls; does not require `ANTHROPIC_API_KEY`).
  - **Then:**
    - Defaults to `settings.retrieval.mode`, `settings.embedding.model`, and `settings.retrieval.reranker.enabled`.
    - Rejects `--mode dense --rerank` (or effective `dense` + `rerank=True`) with exit `2`.
    - Supports every valid `--k` from `1` to `50` in all modes by using `eff_candidates = max(settings.retrieval.reranker.candidates, k)` and `eff_prefetch = max(settings.retrieval.prefetch_limit, eff_candidates if rerank else k)`.
    - When reranking is enabled, calls `reranker.load()` eagerly before timing; load failure exits `1` (never silently reports RRF as reranker).
    - Measures per-query latency strictly over `retriever.retrieve(...)` (excluding model loading and dataset I/O), computing `p50_ms`, `p95_ms` via linear interpolation (`pos = (p / 100) * (n - 1)` on sorted samples, matching `numpy.percentile(..., method="linear")`), `mean_ms`, and `degraded_count`.
    - Prints `mode=... embedder=... rerank=...` header and per-split metrics (plus `WARNING degraded_count=<n>` if `degraded_count > 0`), or one JSON object with `--json`.
    - Exits `0` if `rbac_leaks == 0` and `chunks_checked > 0`, `1` if `rbac_leaks > 0`, `chunks_checked == 0`, or runtime error, and `2` on invalid args/config/dataset.
- **`S8.4` (`rag ask`):**
  - **Given:** `rag ask "<question>" [--role ...] [--as-of ...] [--json]`.
  - **When:** invoked.
  - **Then:**
    - Preserves Phase 3 startup order (1: CLI args, 2: config, 3: pricing + model, 4: `ANTHROPIC_API_KEY`, 5: cost ledger, 6: embedding model load + query token limit check, 6b: if `settings.retrieval.reranker.enabled`, eager `reranker.load()` — on `ModelFilesError`/`RerankerError`, log `retrieval.reranker_degraded` and proceed with `reranker=None, force_degraded=True`, 7: `HybridRetriever` + `answer_question` using `settings.retrieval.dense_min_score(settings.embedding.model)` and `settings.retrieval.reranker.min_score`).
    - `--json` includes `"degraded": bool`; text summary appends `degraded=true` when `result.degraded` is `True`.

### `S9`: Offline Verification, Objective Model Selection, and Documentation

- **`S9.1` (Automated checks — `$0` cost, offline):**
  - **Given:** `make lint`, `make fmt`, `make test`, `make test-diff`, `make scan`, and `make e2e`.
  - **When:** they run.
  - **Then:** all pass with `$0` paid API calls and no external network calls during unit tests. `test_eval_retrieval_calibration_matches_a3_baseline` indexes via `rag reindex --embedder e5-small` and runs `--mode dense --embedder e5-small --no-rerank`; `test_real_model.py` pins `RAG_EMBEDDING__MODEL=e5-small`.
- **`S9.2` (Real-model offline benchmarks, objective selection rules, & evidence gate verification):**
  - **Given:** local Qdrant `1.20.4`, downloaded `e5-small`, `bge-m3`, and `mmarco-minilm`, and `rag reindex --embedder bge-m3` + `rag eval-retrieval --k 5` (`$0` LLM cost).
  - **When:** all 4 configurations are evaluated on `calibration` first:
    1. `e5-small` dense (Phase 3 baseline)
    2. `e5-small` hybrid (BM25 + RRF `k=60` + frozen `S4.1` ES→EN glossary)
    3. `bge-m3` hybrid
    4. Best hybrid + `mmarco-minilm` reranker (at default `timeout_seconds=2.0`; if `degraded_count > 0`, also run a second clearly labeled quality-only run with `RAG_RETRIEVAL__RERANKER__TIMEOUT_SECONDS=15.0` so `nDCG@5`/`MRR` are still measured with `degraded_count == 0`)
  - **Then:**
    - **Calibration-only selection rules (frozen BEFORE running `report`):**
      - **Hybrid gate (`e5-small`):** must achieve `rbac_leaks == 0`, `Recall@5 >= 0.8750`, `recall_gap <= 0.10`, and `nDCG@5 >= 0.8467` on `calibration`. If `e5-small` hybrid misses this gate, revert `retrieval.mode` to `dense`, record exact measured numbers in `handoff.md`, and stop for a human decision (never silently edit the frozen `S4.1` glossary without spec/human approval).
      - **Evidence gate separation probe:** measure and record top-1 scores on `calibration` (12 answerable, 4 in-domain abstain, 3 off-topic) for `bge-m3` dense AND `mmarco-minilm` reranker sigmoid. A candidate component can become default ONLY IF its configured threshold (`bge_m3_min_score` or `reranker.min_score`) achieves `off_topic_max < threshold <= answerable_min` (passing all 12 answerable cases and rejecting all 3 off-topic queries). If `0.50` fails that separation, report exact min/max ranges to the human and require human approval before adjusting any threshold or enabling that component by default.
      - **Model selection (`bge-m3` vs `e5-small`):** switch default `embedding.model` to `bge-m3` ONLY IF `bge-m3` hybrid achieves `rbac_leaks == 0`, `Recall@5 >= e5_hybrid.Recall@5`, `recall_gap <= 0.10`, `nDCG@5 >= e5_hybrid.nDCG@5 + 0.02`, `p95_ms <= 500.0` ms, AND passes the evidence gate separation check above. Otherwise keep `e5-small`.
      - **Reranker selection (`mmarco-minilm`):** enable `retrieval.reranker.enabled: true` ONLY IF at the default `2.0 s` timeout it achieves `degraded_count == 0`, `rbac_leaks == 0`, `Recall@5 >= base_hybrid.Recall@5`, (`nDCG@5 >= base_hybrid.nDCG@5 + 0.02` OR `MRR >= base_hybrid.MRR + 0.02`), `p95_ms <= 1500.0` ms, AND passes the evidence gate separation check above. Otherwise keep `false` (any row with `degraded_count > 0` is labeled invalid for enablement; the `15.0 s` run is labeled quality-only).
    - **Single `report` run & human-authorized `bge-m3` exception (2026-12-29):** after freezing defaults on `calibration`, run `--split report` once across the configurations and record exact tables in `handoff.md` and `README.md`. Never tune the glossary or thresholds on `report`. If any gate (`rbac_leaks == 0`, `Recall@5 >= 0.85`, `recall_gap <= 0.10`, or no regression) misses on `report`, record exact measured numbers and report to the human without lowering thresholds. **Approved exception (Federico de la Vega, 2026-12-29):** on `calibration`, `bge-m3` missed both `S9.2` upgrade rules against `e5-small` hybrid (`Recall@5` `0.8833 < 0.9000` and `nDCG@5` `0.8595 < 0.8924`), so `e5-small` hybrid stayed default for the `report` run; on `report`, `e5-small` hybrid missed `recall_gap <= 0.10` (`0.1364`) and the `-0.02` regression tolerance (`Recall@5=0.9318`, `nDCG@5=0.9110`), while `bge-m3` hybrid achieved `Recall@5=1.0000`, `recall_gap=0.0000`, `MRR=0.9773`, `nDCG@5=0.9628`, `p95=202.9 ms`, `rbac_leaks=0`. After reviewing both tables without tuning on `report`, the human explicitly authorized switching default `embedding.model` to `bge-m3` (`retrieval.mode=hybrid`, `reranker.enabled=false`). Note: `mmarco-minilm` was measured on the `e5-small` hybrid base only.
    - **`model`-marked integration assertions (committed in `T11b` after `T11a` confirms calibration):** `tests/integration/test_hybrid_retrieval_e2e.py` asserts in an isolated collection that the selected default configuration achieves `rbac_leaks == 0`, `Recall@5 >= 0.85`, `recall_gap <= 0.10`, and that its evidence gate passes all 12 answerable calibration cases and rejects all 3 off-topic queries.
- **`S9.3` (Documentation):**
  - **Given:** `README.md` and `docs/adr/0004-hybrid-retrieval-multi-model-and-reranker.md`.
  - **When:** Phase 4 completes.
  - **Then:** `README.md` documents `rag reindex`, `rag download-models --model`, `rag eval-retrieval --mode/--embedder/--rerank`, Qdrant `>= 1.16.0`, hybrid settings, and the measured comparison table (`e5-small` dense vs hybrid vs `bge-m3` vs reranker).

## 4. Non-Functional Requirements

| Axis | Target / Justification |
| :--- | :--- |
| **Performance** | Added unit tests complete in `<= 5 s`; `rag eval-retrieval --split all --k 5 --mode hybrid --embedder e5-small` completes in `<= 30 s` on CPU (2 cores / 4 threads); ES→EN query processing takes `< 1 ms` per query; reranker enforces `timeout_seconds` (`2.0 s` default) via a single daemon worker. |
| **Security** | Single `role_filter(role)` applied to both `Prefetch` branches and outer `query_filter` (`S5.2`); `0` RBAC leaks verified across every mode/model/split (`S9.2`); all ONNX files pinned by Hugging Face commit revision and SHA-256 (`S3.1`); `trust_env=False` preserved on Qdrant client. |
| **Privacy/PII** | `repr=False` on all `ProcessedQuery` text/term fields (`S4.1`); zero query, expanded-term text, chunk text, or API keys in stderr logs even at `DEBUG` (`S7.3`); `ORT_DISABLE_TELEMETRY=1` preserved (`S3.2`). |
| **Cost** | `$0.00` Anthropic API cost across all of Phase 4 (purely offline retrieval, reindexing, and deterministic IR evaluation). |
| **Compatibility** | Python `3.12`, zero new dependencies (`A5`), Qdrant `>= 1.16.0` (`A2`), existing `e5-small` collection (`insurellm_multilingual_e5_small_384`), `.models/<revision>/` cache layout, `RAG_RETRIEVAL__TOP_K=1..50`, `--k 1..50`, `RAG_RETRIEVAL__MIN_SCORE`, `make` verbs, and `rag ask` CLI contracts remain backward compatible. |

## 5. Risks, Edge Cases & Failure Modes

- **R1, RRF score vs evidence gate:** RRF scores (`~1/(k+rank)`) are rank-based and cannot be compared to `min_score`. Mitigated by `S5.2` + `S7.1`: `search_hybrid` returns true cosine `dense_score` (via `with_vectors=[DENSE_VECTOR]`) in the same RPC, and the evidence gate uses `dense_min_score(model)` (or `reranker.min_score` when non-degraded reranking is active).
- **R2, Spanish glossary precision vs recall:** Mitigated by the frozen domain glossary (`S4.1`) and calibration-only evaluation before running `report` (`S9.2`).
- **R3, `bge-m3` and reranker CPU latency / memory:** `bge-m3` INT8 (`568.5 MB`, `1024` dim) vs `e5-small` (`465 MiB`, `384` dim) and `mmarco-minilm` QUINT8 (`118.6 MB`, ~2.2 s for 15 pairs in `A4`) are measured with `p50_ms`/`p95_ms` on the 2-core / 4-thread CPU; neither becomes default unless it meets the objective `S9.2` gain, latency, and evidence-gate separation criteria.
- **R4, `model_quint8_avx2.onnx` CPU ISA:** Targets x86-64 AVX2 (verified on host). Non-AVX2 hosts stay unaffected with reranking disabled by default, and degrade gracefully to RRF via `RerankerError` if enabled.
- **R5, reranker thread timeout:** Single daemon worker (`S6.1`) returns immediately on timeout and rejects overlapping calls as busy while the in-flight ONNX call finishes, without blocking process exit or spawning unbounded threads.
- **R6, failed recreate & rollback:** `ingest(..., recreate=True)` validates corpus and loads the model unconditionally before deleting (`S5.1`). If interrupted after deletion, re-running `rag reindex --embedder <same>` (without `--recreate`) repairs the collection. Reverting Phase 4 commits restores Phase 3 cleanly; `insurellm_bge_m3_1024` is isolated from `insurellm_multilingual_e5_small_384`.

## 6. Boundaries & Out of Scope

- **In Scope:** settings extensions, domain models/errors/`Reranker` port, multi-model ONNX registry (`e5-small`, `bge-m3`, `mmarco-minilm`), bilingual offline `query_processor.py`, `QdrantStore.search_hybrid` + `recreate`, `ingest(..., recreate=False)`, `OnnxCrossEncoderReranker`, `HybridRetriever` with graceful degradation, `answer_question` integration, telemetry allowlist, CLI `doctor`/`download-models`/`ingest`/`reindex`/`eval-retrieval`/`ask` updates, offline real-model benchmark comparison, `ADR-0004`, and `README.md`.
- **Out of Scope:**
  - `voyage-4` remote embeddings adapter (deferred until post-Phase 4/6 evaluation).
  - LLM-based query translation, HyDE, or query rewriting.
  - Retries, circuit breakers, response caching, rate limiting, and calibrated abstention threshold sweeps (Phase 5).
  - DeepEval judging, non-RAG baseline, and SQLite trace persistence (Phase 6).
  - FastAPI REST endpoints and server-side authentication (Phase 7).
  - Any modification to `knowledge-base/` or `evals/dataset.jsonl`.
