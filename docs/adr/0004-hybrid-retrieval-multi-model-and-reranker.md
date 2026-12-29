# ADR-0004: Hybrid Retrieval (BM25 + RRF), Offline ES→EN Query Expansion, Multi-Model ONNX Registry, and Optional Cross-Encoder Reranker

- **Status:** Accepted
- **Date:** 2026-12-28
- **Related Spec:** `specs/04-hybrid-retrieval/spec.md`

## Context

Phase 3 established the first dense-only retrieval baseline with `intfloat/multilingual-e5-small` (`384` dim): on `calibration`, `Recall@5=0.8750` (`en=0.8167`, `es=0.9333`, `recall_gap=0.1167`, `MRR=0.9028`, `nDCG@5=0.8467`), with `0` RBAC leaks. The `recall_gap` of `0.1167` exceeds the provisional `<= 0.10` target, and exact-term or multi-document queries miss lexical matches that Qdrant's already-indexed server-side BM25 sparse vectors can surface.

Phase 4 must add hybrid retrieval (Dense + BM25 + explicit RRF), bilingual ES→EN BM25 query expansion, multi-model Qdrant collections with `rag reindex`, an offline `e5-small` vs `bge-m3` comparison, and an optional decoupled reranker that stays disabled by default unless it proves measurable gains at acceptable CPU latency on a 2-core / 4-thread / 14 GB RAM machine without a GPU.

## Decision

1. **Deterministic offline ES→EN query expansion (`retrieval/query_processor.py`):** Keep query expansion 100% offline using a curated bilingual Insurellm domain glossary and accent/punctuation normalization (`$0` LLM cost, `< 1 ms` latency, reproducible in CI and `rag eval-retrieval`). Dense search receives the original query (multilingual embeddings bridge ES→EN directly); BM25 receives the original query plus deduplicated English glossary expansions when `language == "es"`.
2. **Server-side RRF with explicit `k=60` and single RBAC filter (`retrieval/qdrant_store.py`, `retrieval/hybrid.py`):** Execute hybrid search in a single Qdrant `query_points` RPC using two `Prefetch` branches (`dense` and `sparse`) fused by `models.RrfQuery(rrf=models.Rrf(k=60))`. Apply the single `role_filter(role)` to both prefetch branches and to the outer query filter. Request `with_vectors=[DENSE_VECTOR]` in the same RPC to compute exact cosine similarity (`dense_score`) for every returned hit so the evidence gate never compares against rank-based RRF scores.
3. **Multi-model ONNX registry without PyTorch (`retrieval/model_files.py`, `retrieval/dense.py`):** Extend the pure `onnxruntime` + `tokenizers` runtime from ADR-0002 to support pinned model specifications by key:
   - `e5-small` (`intfloat/multilingual-e5-small`, 384 dim, mean pooling, `passage: `/`query: ` prefixes, collection suffix `multilingual_e5_small_384`),
   - `bge-m3` (`Xenova/bge-m3` quantized `onnx/model_int8.onnx`, ~568.5 MB, 1024 dim, CLS pooling, no prefixes, collection suffix `bge_m3_1024`).
   Each model owns its own Qdrant collection (`<prefix>_<collection_slug>`), managed explicitly via `rag reindex --embedder <key> [--recreate]`. Following the Phase 4 offline benchmarks, `bge-m3` became the default `embedding.model` via explicit human override after reviewing the held-out `report` split: on `calibration`, `bge-m3` missed the pre-registered `S9.2` upgrade margin over `e5-small` hybrid (`Recall@5` `0.8833 < 0.9000`, `nDCG@5` `0.8595 < 0.8924`), but on `report`, `e5-small` hybrid missed `recall_gap <= 0.10` (`0.1364`) while `bge-m3` hybrid achieved `Recall@5=1.0000`, `recall_gap=0.0000`, `MRR=0.9773`, `nDCG@5=0.9628` at `p95=202.9 ms` (`0` RBAC leaks).
4. **Optional decoupled ONNX cross-encoder reranker (`retrieval/reranker.py`):** Define a `Reranker` protocol in `domain/ports.py` and implement a local ONNX adapter for `cross-encoder/mmarco-mMiniLMv2-L12-H384-v1` (`onnx/model_quint8_avx2.onnx`, ~118.6 MB, sigmoid score in `(0, 1)`). Keep `retrieval.reranker.enabled: false` by default. When enabled, execute reranking under an explicit timeout (`2.0 s`); on timeout or error, log `retrieval.reranker_degraded` and fall back to RRF ranking with `degraded=True` and the dense `evidence_score`.

## Alternatives Considered

1. **LLM-based ES→EN query translation (Haiku 5.5):** Higher linguistic flexibility, but adds network latency and API cost on every Spanish query and breaks `$0` offline reproducibility for `rag eval-retrieval`. Rejected for Phase 4.
2. **Separate dense and sparse RPCs fused in Python:** Avoids Qdrant's Query API, but doubles network round-trips and risks reading inconsistent snapshots across calls. Rejected in favor of Qdrant's native `Prefetch` + `RrfQuery`.
3. **Unquantized FP32 `bge-m3` (~2.27 GB) and `bge-reranker-v2-m3` (~2.27 GB):** Prohibitively heavy in RAM and CPU latency on a 2-core / 4-thread laptop without GPU. INT8/QUINT8 ONNX variants reduce disk/memory footprint by ~4x while keeping zero new Python dependencies.
4. **Enabling the reranker by default:** Violates `docs/ARCHITECTURE.md` section 3 ("activado solo si demuestra mejora medible"). Keeping it opt-in with graceful degradation ensures safe defaults.

## Consequences

- **Positive:** Zero new Python dependencies (`pip-audit` surface unchanged); `$0` offline retrieval evaluations; single-RPC hybrid search with exact dense cosine evidence scores and strict RBAC pre-filtering on every branch; side-by-side model comparison without overwriting existing collections.
- **Negative / Risks:** The offline glossary only covers domain terms and common Spanish question words, not arbitrary synonyms (mitigated because dense multilingual embeddings still handle open-vocabulary semantics). Quantized INT8/QUINT8 ONNX weights can differ slightly from FP32 reference scores, and `model_quint8_avx2.onnx` targets x86-64 AVX2 CPUs (runs via `CPUExecutionProvider` on AVX2 hosts). Reranking runs in a single persistent daemon worker thread (`at most one` in-flight inference); on timeout, the caller returns immediately and overlapping calls fail fast as busy while the in-flight ONNX call finishes without blocking process exit. Qdrant `>= 1.16.0` is now required for configurable RRF `k`.
