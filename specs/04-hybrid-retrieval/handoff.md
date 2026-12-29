# Handoff Log: `04-hybrid-retrieval`

- **Spec:** `specs/04-hybrid-retrieval/spec.md`
- **Tasks:** `specs/04-hybrid-retrieval/tasks.md`
- **Current Phase:** `Complete`
- **Author Agent:** `antigravity`
- **Created:** `2026-12-28`

---

## 1. Handoff Status

- **Spec Status:** `Approved`
- **Completed Tasks:** `T1`, `T2`, `T3a`, `T3b`, `T4`, `T5a`, `T5b`, `T6`, `T7`, `T8`, `T9`, `T10a`, `T10b`, `T10c`, `T11a`, `T11b`
- **Pending Tasks:** `None`

---

## 2. Spec-Challenge & Review Notes

- Tier 3 requires a cross-vendor Spec-Challenge (`--reviewer claude`) before human approval.
- **Parent evidence, run by the author (2026-12-28):**
  - Branch `feat/04-hybrid-retrieval` starts at `main` (`e614d90`), which contains merged Phase 3 (PR #9).
  - User confirmed two design decisions before drafting:
    1. Deterministic offline domain glossary + normalization for ES→EN BM25 query expansion (`$0` cost, `< 1 ms`, reproducible in CI and evals).
    2. Quantized INT8/QUINT8 ONNX variants for `bge-m3` (`Xenova/bge-m3` `onnx/model_int8.onnx`, 568.5 MB) and lightweight multilingual reranker (`cross-encoder/mmarco-mMiniLMv2-L12-H384-v1` `onnx/model_quint8_avx2.onnx`, 118.6 MB) on host Intel Core i3-10110U (2 physical cores / 4 logical threads, AVX2, 14 GB RAM, 60 GB free disk).
  - Verified Qdrant `1.16.0` introduced configurable RRF `k` (`RrfQuery`), and verified on live local Qdrant `1.20.4` (`qdrant-client 1.21.0`) that `query_points(..., prefetch=[dense, sparse], query=RrfQuery(rrf=Rrf(k=60)), query_filter=flt, with_vectors=[DENSE_VECTOR])` returns both RRF score (`~0.033`) and stored float32 L2-normalized dense vector (`dot(q, d) = 0.87532`) in one RPC.
  - Downloaded and SHA-256 verified both `bge-m3` and `mmarco-minilm` locally in `.models/<revision>/` and inspected their ONNX graphs on `CPUExecutionProvider`:
    - `e5-small`: `465 MiB` on disk (`449 MiB model.onnx + 17 MiB tokenizer.json`).
    - `bge-m3`: inputs `[('input_ids', int64, [B, S]), ('attention_mask', int64, [B, S])]`, output `[('last_hidden_state', float32, [B, S, 1024])]`.
    - `mmarco-minilm`: inputs `[('input_ids', int64, [B, S]), ('attention_mask', int64, [B, S])]`, output `[('logits', float32, [B, 1])]`.
  - Calibration-only probe (`16` cases, `12` answer cases; `report` split not inspected):
    - `dense` (`e5-small`): `Recall@5=0.8750` (`en=0.8167`, `es=0.9333`, `gap=0.1167`), `MRR=0.9028`, `nDCG@5=0.8467`.
    - `bm25_raw` (no ES→EN expansion): `Recall@5=0.9083` (`en=0.9333`, `es=0.8833`, `gap=0.0500`), `MRR=0.9583`, `nDCG@5=0.8993`.
    - `rrf60_raw` (no ES→EN expansion): `Recall@5=0.8750` (`en=0.9000`, `es=0.8500`, `gap=0.0500`), `MRR=0.9028`, `nDCG@5=0.8486`.
- **Round 1 (claude): `NOT_READY` (3 Blocking, 8 Important, 4 Minor) — all 15 findings accepted and fixed:**
  - Fixed Blocking 1: moved `recreate` inside `ingest(..., recreate=False)` so corpus validation and `embedder.load()` succeed before `store.recreate()` (zero deletions on failure; incremental recovery after interruption; added `pipeline.py` to `Surfaces` and `T5b`).
  - Fixed Blocking 2: added model-specific dense threshold (`retrieval.bge_m3_min_score` + `RetrievalSettings.dense_min_score(model_key)`) with `bge-m3` calibration distribution probe and `$0` gate test in `S9.2`.
  - Fixed Blocking 3: enforced `reranker.candidates` cross-field rules only when `reranker.enabled=true` (`RAG_RETRIEVAL__TOP_K=16` passes when disabled); scaled effective `prefetch_limit`/`candidates` in `HybridRetriever` and `eval-retrieval` so `--k 1..50` works in every mode.
  - Fixed all 8 Important & 4 Minor findings: added objective calibration-only selection rules and freeze-before-report discipline (`S9.2`); defined eager `reranker.load()` before timing (`ask` degrades to RRF, `eval-retrieval --rerank` exits `1`); specified single persistent daemon worker with at-most-one in-flight inference and immediate busy rejection (`S6.1`); moved `Embedder`/`VectorStore` protocol additions to `T3b`/`T5a` for per-commit `mypy --strict`; listed all impacted CLI/integration tests in `T10a`/`T10b` and pinned Phase 3 dense baseline test; bumped `MINIMUM_QDRANT = (1, 16, 0)` and specified 400/422 error translation; required `encode_special_tokens=True` and over-long query `RerankerError` in reranker; wrote exact `answer_question` signature and rejected `dense` + rerank in both config and CLI; verified both ONNX graphs locally and fixed CPU (`2 cores / 4 threads`) and `e5-small` (`465 MiB`) facts; froze full ES→EN glossary in `S4.1`, linear-interpolation percentiles in `S8.3`, clamped float64 `dense_score` (`1e-5` tol) in `S5.2`, `--model <key>` hints and `--model all` partial failure in `S3.1`/`S8.1`, and split `T3`/`T5`/`T10`/`T11` for `<= 400`-line commits.
- **Round 2 (claude): `NOT_READY` (1 Blocking, 6 Important, 5 Minor) — all 12 findings accepted and fixed:**
  - Fixed Blocking 1: added explicit `ingest(recreate=True)` postcondition in `S5.1`/`T5b` (unconditional `embedder.load()`, treat stored state as empty after `store.recreate()`, embed and store every document so `store.point_ids()` matches the full expected set with `added == len(corpus)`, `unchanged == 0`, `embedded == chunks`, tested on an unchanged already-indexed corpus).
  - Fixed all 6 Important & 5 Minor findings: accepted case-insensitive `"true"`/`"false"` strings for `RAG_RETRIEVAL__RERANKER__ENABLED` (rejecting ints/other strings); specified exact longest-phrase-consuming glossary algorithm and 3 worked calibration examples in `S4.1`; added `e5-small` hybrid calibration-miss fallback (revert `retrieval.mode` to `dense` and stop for human decision) and reordered `T11a` (benchmarks + docs + conditional `configs/settings.yaml`) before `T11b` (`model`-marked assertions); required `rag reindex --embedder e5-small` in the pinned Phase 3 baseline test and `RAG_EMBEDDING__MODEL=e5-small` in `test_real_model.py`; required evidence-gate separation (`off_topic_max < threshold <= answerable_min`) for both `bge-m3` and `mmarco-minilm` before either can become default; probed real `mmarco-minilm` CPU latency (`2165.9 ms` / `2215.5 ms` for 15 pairs of `max_len=261` tokens, recorded in `A4`) and added a labeled `TIMEOUT_SECONDS=15.0` quality-only fallback run in `S9.2`; preserved `REVISION`/`MODEL`/`FILES` aliases in `model_files.py`, moved `test_ingest_command.py` (unit+integration) to `T3b`, and kept 1-arg `_create_encoder` calls in `ask`/`eval-retrieval` until `T10b`; divided `dense_score` by `(norm(q) * norm(v))` (rejecting zero norm, tested on non-unit query); dropped `prefetch_limit >= top_k` config cross-field rule so `RAG_RETRIEVAL__TOP_K=1..50` remains backward compatible; added `repr=False` on `ProcessedQuery.expanded_terms`; required `rag reindex` failure/interrupt messages to name `rag reindex --embedder <key>` without `--recreate`.
- **Round 3 (claude, 2026-12-28): `READY`, cross-vendor, 0 Blocking, on the current text.** 5 Important and 5 Minor findings. `spec.md` was not edited again so the `READY` receipt stays valid; the builder will apply all 10 clarifications during Build:
  - `S9.2` (`T11a`/`T11b`): measure the evidence-gate separation probe using `RetrievalResult.evidence_score` returned by `HybridRetriever.retrieve` for the exact candidate configuration (including `e5-small` hybrid before freezing defaults).
  - `S9.2` (`T11a`/`T11b`): use the exact 3 literal off-topic queries from Phase 3 `A2` (`¿Cómo se prepara una tortilla de papas?`, `What is the capital of Mars?`, `How to fix a bicycle chain?`) with role `admin` (widest candidate set -> highest possible off-topic score).
  - `S9.2` (`T11a`): apply the model selection rule (`e5-small` vs `bge-m3`) first, define `base_hybrid` as the hybrid configuration of the resulting default `embedding.model`, and run configuration 4 (`mmarco-minilm` reranker) on that `base_hybrid` model only.
  - `S9.2` (`T11a`/`T11b`): define `report` regression explicitly against `A1` (`Recall@5=0.9545`, `nDCG@5=0.9319`, tolerance `0.02`, so `Recall@5 >= 0.9345` and `nDCG@5 >= 0.9119`, plus `recall_gap <= 0.10` and `rbac_leaks == 0`); pin `T11b` `model`-marked assertions strictly to `--split calibration`.
  - `S6.1` (`T6`): `reranker.py` reuses `create_session` from `dense.py` (or sets `os.environ["ORT_DISABLE_TELEMETRY"] = "1"` before importing `onnxruntime`), and `test_native_telemetry_is_off` is parametrized to also import `rag_system.retrieval.reranker` alone.
  - `S7.2` (`T8`): the `retriever` path in `answer_question` abstains whenever `not retrieval.hits or retrieval.evidence_score < threshold` (tested with `threshold=0.0`), and rejects partial `(embedder, None)` or `(None, store)` with `ValueError` (requiring exactly `retriever` OR the complete `(embedder, store)` pair).
  - `T5a`: include the `e2e`-marked real-Qdrant hybrid RBAC test (`viewer`, `sales`, `hr`) in `T5a` and verify with `make e2e`.
  - `T10b`: split into `T10b` (`eval-retrieval` + tests) and `T10c` (`ask` + tests) to keep each commit `<= 400` authored lines.
  - `T5b` / `S5.2` / `S8.3` / `ADR-0004`: add `T5b` tests to the existing `tests/unit/test_pipeline.py` (not a new file); update missing-collection / zero-chunk hints in `QdrantStore.search` and `rag eval-retrieval` to name `rag reindex --embedder <key>`; fix the remaining "4-core laptop" wording in `ADR-0004` to "2-core / 4-thread laptop" before marking it `Accepted`.
- **Approval (2026-12-29):** Human approved `04-hybrid-retrieval` (`$0` LLM cost).
- **Build evidence (`antigravity`, 2026-12-29, `$0.00` Anthropic API cost):**
  - Completed `T1`, `T2`, `T3a`, `T3b`, `T4`, `T5a`, `T5b`, `T6`, `T7`, `T8`, `T9`, `T10a`, `T10b`, `T10c` (all commits `<= 385` lines, `ruff`, `mypy --strict`, and `make e2e` 30/30 green).
  - Indexed `insurellm_bge_m3_1024` via `rag reindex --embedder bge-m3`: `76` docs / `463` chunks (`index_version=d4faf65e7152f5217ae8647a14f9277464dac948ba930e9dfc4ab7d33b13ed9b`, ~11m30s on 2-core / 4-thread CPU).
  - **Calibration split (`cases=16`, `answer_cases=12`, `rbac_leaks=0` across all configs):**

    | Config | Recall@5 | EN | ES | `recall_gap` | Prec@5 | Hit@5 | MRR | nDCG@5 | p50 ms | p95 ms | degraded |
    |---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
    | `e5-small` dense (Phase 3) | `0.8750` | `0.8167` | `0.9333` | `0.1167` | `0.5833` | `1.0000` | `0.9028` | `0.8467` | `25.08` | `34.59` | `0` |
    | `e5-small` hybrid (frozen glossary) | `0.9000` | `0.9000` | `0.9000` | `0.0000` | `0.6167` | `1.0000` | `0.9583` | `0.8724` | `34.30` | `43.91` | `0` |
    | `bge-m3` hybrid | `0.8833` | `0.8667` | `0.9000` | `0.0333` | `0.6000` | `1.0000` | `0.9167` | `0.8595` | `138.53` | `183.80` | `0` |
    | `e5-small` hybrid + `mmarco-minilm` (2.0s, **invalid**) | `0.9000` | `0.9000` | `0.9000` | `0.0000` | `0.6000` | `1.0000` | `0.9167` | `0.8620` | `85.49` | `630.54` | `16` |
    | `e5-small` hybrid + `mmarco-minilm` (15.0s, quality-only) | `0.9167` | `0.9333` | `0.9000` | `0.0333` | `0.4500` | `1.0000` | `0.9028` | `0.8651` | `4729.02` | `6209.58` | `0` |

  - **Evidence-gate separation probe (`HybridRetriever.retrieve`, `calibration` + 3 literal off-topic queries as `admin`):**
    - `e5-small` hybrid (`threshold=0.80`): `answerable=[0.8497, 0.9287]`, `abstain=[0.8410, 0.8684]`, `off_topic_admin=[0.7407, 0.7914]` (`PASS`).
    - `bge-m3` hybrid (`threshold=0.50`): `answerable=[0.6897, 0.7543]`, `abstain=[0.5952, 0.6386]`, `off_topic_admin=[0.3299, 0.3759]` (`PASS`).
    - `mmarco-minilm` reranker (`threshold=0.50`, 15s): `answerable=[0.9825, 1.0000]`, `abstain=[0.0418, 0.9888]`, `off_topic_admin=[0.0019, 0.0116]` (`PASS`).
  - **Held-out `report` split (single run after freezing defaults on `calibration`, `cases=32`, `answer_cases=22`, `rbac_leaks=0` across all configs):**

    | Config | Recall@5 | EN | ES | `recall_gap` | Prec@5 | Hit@5 | MRR | nDCG@5 | p50 ms | p95 ms | degraded |
    |---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
    | `e5-small` dense (Phase 3) | `0.9545` | `0.9545` | `0.9545` | `0.0000` | `0.5727` | `1.0000` | `0.9432` | `0.9319` | `22.61` | `32.10` | `0` |
    | `e5-small` hybrid | `0.9318` | `1.0000` | `0.8636` | `0.1364` | `0.6273` | `0.9545` | `0.9318` | `0.9110` | `35.91` | `58.94` | `0` |
    | `bge-m3` hybrid | `1.0000` | `1.0000` | `1.0000` | `0.0000` | `0.6000` | `1.0000` | `0.9773` | `0.9628` | `145.40` | `202.89` | `0` |
    | `e5-small` hybrid + `mmarco-minilm` (15.0s, quality-only) | `1.0000` | `1.0000` | `1.0000` | `0.0000` | `0.4455` | `1.0000` | `1.0000` | `0.9927` | `4296.30` | `5394.51` | `0` |

  - **Gate stop & human decision (`S9.2`, 2026-12-29):** On `calibration`, `bge-m3` hybrid missed both pre-registered `S9.2` upgrade rules against `e5-small` hybrid (`Recall@5` `0.8833 < 0.9000`, `nDCG@5` `0.8595 < 0.8924`), so `e5-small` hybrid remained the frozen default for the `report` run (and `mmarco-minilm` was measured on the `e5-small` hybrid base only). On `report`, `e5-small` hybrid missed `recall_gap <= 0.10` (`0.1364`) and the `-0.02` regression tolerance (`Recall@5=0.9318 < 0.9345`, `nDCG@5=0.9110 < 0.9119`), whereas `bge-m3` hybrid achieved `Recall@5=1.0000`, `recall_gap=0.0000`, `MRR=0.9773`, `nDCG@5=0.9628`, `p95=202.9 ms`, `0` RBAC leaks. After reviewing both honest tables without tuning on `report`, the human explicitly authorized overriding default `embedding.model` in `configs/settings.yaml` to `bge-m3` (`retrieval.mode: hybrid`, `retrieval.reranker.enabled: false`), recorded as an explicit exception in `spec.md` (`S1.1`/`S9.2`), `README.md`, and `ADR-0004`.
- **Audit round 1 (claude): `FAIL` (5 Blocking, 5 NonBlocking) — all 10 findings fixed:**
  - Fixed Blocking 1 & 5: amended `spec.md` (`S1.1`, `S9.2`), `handoff.md`, `README.md`, and `ADR-0004` to honestly disclose both `bge-m3` calibration misses vs `e5-small` hybrid, the `report`-informed human override, that `mmarco-minilm` was measured on `e5-small` hybrid only, and added the full Phase 4 settings + `RAG_*` table to `README.md`.
  - Fixed Blocking 2: isolated `test_default_bge_m3_hybrid_calibration_gates_and_evidence_separation` with `client` + `qdrant_settings` (`rag reindex --embedder bge-m3` under unique prefix + teardown delete).
  - Fixed Blocking 3: changed `</s>` assertion in `test_reranker.py` to `assert 2 not in c1_ids`, added 512-token `only_second` truncation test preserving query tokens, and added 25 back-to-back calls test.
  - Fixed Blocking 4: validated full `hidden.shape != (*shape, self.dimension)` (including `seq_len`) in `dense.py` with tests for both `e5-small` (mean) and `bge-m3` (CLS) pooling.
  - Fixed all 5 NonBlocking findings: cleared `_SingleWorker._busy` under `_lock` before `reply.put`; used exact `S6.1` error literals `"reranker timed out"` and `"reranker worker busy"`; asserted `retrieval.reranker_degraded` `WARNING` log + redaction in both `test_hybrid.py` and `test_ask_command.py`; added `bge-m3` `dense_min_score` (`0.70` pass / `0.45` abstain) CLI test in `test_ask_command.py`; added missing-key tests for all new Phase 4 keys in `test_config.py`.
  - **Final verification (`T11b` + Audit Round 2 re-run, 2026-12-29, `$0.00` LLM cost):**
    - `make lint`: `ruff check` + `mypy --strict` (96 files) -> PASS.
    - `make fmt`: 96 files formatted -> PASS.
    - `make test-diff`: 810 unit+contract tests passed, diff coverage >= 90% -> PASS.
    - `make scan`: `gitleaks` (history + staged), `ruff` security rules, `pip-audit` -> PASS.
    - `make e2e`: 31/31 integration tests passed against local Qdrant `1.20.4` (53.33 s) -> PASS.
    - `uv run --no-sync pytest -m model -v`: 8/8 real-model tests passed (1392.62 s / 23m 12s), including Phase 3 dense baseline (`e5-small`), isolated hybrid `e5-small` calibration gates, isolated default `bge-m3` hybrid reindex + calibration + evidence-gate separation, and real ONNX `seq_len` validation in `dense.py` -> PASS.
- **Audit round 2 (claude): `FAIL` (1 Blocking, 4 NonBlocking; 17/18 criteria met) — all 5 findings fixed:**
  - Fixed Blocking 1: re-ran full `make lint && make fmt && make test-diff && make scan && make e2e && uv run --no-sync pytest -m model -v` on the final commit (810 unit+contract, 31 e2e, 8/8 model in 1392.62 s including isolated `bge-m3` reindex and `dense.py` `seq_len` check) and recorded exact counts/durations above.
  - Fixed all 4 NonBlocking findings: added CLI unit tests for `--embedder` routing, `mode=... embedder=... rerank=...` header, `WARNING degraded_count=...`, and successful `--rerank --json` in `test_eval_retrieval_command.py`; added the invalid `2.0 s` reranker calibration row (`degraded=16/16`) and `rag reindex --embedder e5-small` prerequisite to `README.md`; updated `rag ask` docstring, `spec.md` `S8.2` default, and `docs/ARCHITECTURE.md` line 457 with link to `ADR-0004`.
- **Audit round 3 (claude, 2026-12-29): `PASS`, cross-vendor, 18/18 criteria met.** Four NonBlocking items noted for follow-up in future phases (no RBAC bypass, no secret/content leak, safe recreate validated, isolated real-model tests verified).

---

## 3. Delegation Sessions

| Task | Agent | Model | Session ID | Worktree | Updated |
| :--- | :--- | :--- | :--- | :--- | :--- |
| challenge-r2 | claude | opus | 89bfa28f-f8f4-4ac3-8ed7-8269ee644756 | - | 2026-12-28 |
| challenge-r3 | claude | opus | f56b8f1f-5332-49f1-a927-787bb8724228 | - | 2026-12-28 |
| audit-r1 | claude | opus | 5124924c-61cb-455d-a1f0-a0be76d4e112 | - | 2026-12-29 |
| audit-r2 | claude | opus | 52324f31-b3a6-47ba-a0de-fc08c78b4f91 | - | 2026-12-29 |
| audit-r3 | claude | opus | 8cdd3993-642c-493b-a113-842a116889ea | - | 2026-12-29 |

---

## 4. Prompt Versions

| Task | Prompt ID@Version | Builder Model | Verifier Model | RDD Receipt | Findings |
| :--- | :--- | :--- | :--- | :--- | :--- |
| challenge-r2 | architect/spec-challenge@v4 | - | opus | - | NOT_READY |
| challenge-r3 | architect/spec-challenge@v4 | - | opus | - | READY |
| audit-r1 | reviewer/adversarial-diff-review@v6 | - | opus | - | FAIL |
| audit-r2 | reviewer/adversarial-diff-review@v6 | - | opus | - | FAIL |
| audit-r3 | reviewer/adversarial-diff-review@v6 | - | opus | - | PASS |
