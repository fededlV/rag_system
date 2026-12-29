# Handoff Log: `05-generation-resilience`

- **Spec:** `specs/05-generation-resilience/spec.md`
- **Tasks:** `specs/05-generation-resilience/tasks.md`
- **Current Phase:** `Complete`
- **Author Agent:** `antigravity`
- **Created:** `2026-12-29`

---

## 1. Handoff Status

- **Spec Status:** `Approved`
- **Completed Tasks:** `T1`, `T2`, `T3`, `T4a`, `T4b`, `T5`, `T6a`, `T6b`, `T7`, `T8`, `T9a`, `T9b`, `T9c`, `T10`
- **Pending Tasks:** `None`

---

## 2. Spec-Challenge & Review Notes

- Tier 3 requires a cross-vendor Spec-Challenge (`--reviewer claude`) before human approval.
- **Parent evidence, run by the author (2026-12-29):**
  - Branch `feat/05-generation-resilience` starts at `main` (`142ef16`), which contains merged Phase 4 (PR #10).
  - User confirmed two design decisions before drafting:
    1. Local SQLite response cache (`.rag/response_cache.sqlite3`, mode `0o600`, TTL + LRU) that **never persists responses backed by `hr_confidential` chunks** (and never stores raw query text).
    2. Retry only clearly unbilled transient errors (`HTTP 429`, `500`, `503`, `529`, `ConnectError`, `ConnectTimeout`); **do not retry** ambiguous gateway/post-send faults (`502`, `504`, `ReadTimeout`, `WriteTimeout`, `ReadError`, `RemoteProtocolError`), which record `estimated: true` per `ADR-0003` to protect the `$5.00` cap.
  - Phase 4 `calibration` score separation for `bge-m3` hybrid (`specs/04-hybrid-retrieval/handoff.md`, `16` cases + `3` off-topic `admin` queries; `report` split not inspected):
    - `answerable`: `[0.6897, 0.7543]`
    - `abstain`: `[0.5952, 0.6386]`
    - `off_topic_admin`: `[0.3299, 0.3759]`
    - Selected `retrieval.bge_m3_min_score = 0.66` (midpoint `0.66415`).
- **Round 1 (claude): `NOT_READY` (1 Blocking, 10 Important, 5 Minor) — all 16 findings accepted and fixed:**
  - Fixed Blocking 1: enforced exactly one `allow_request()` per attempt, added `CircuitBreaker.release()` to free half-open probe slots on neutral/local outcomes without mutating state/failure_count, added exhaustive outcome classification table in `S4.3`, and added half-open tests for `BudgetExceededError`, `400`, `401`, and `KeyboardInterrupt`.
  - Fixed all 10 Important & 5 Minor findings: expanded `build_cache_key` to all 17 dimensions (adding `prompt_sha256`, `rrf_k`, `prefetch_limit`, `reranker_candidates`, `reranker_min_score`) and defined exact NFC normalization without case folding; made `SqliteResponseCache` lazy-opening with atomic `0o600` creation, permission tightening, `busy_timeout_seconds`, global expired-row purge on `set()`, and corrupt-row self-healing (`cache.corrupt_entry`); restricted cache writes to verified answers and pre-LLM gate abstentions only (never caching post-LLM abstentions); defined `sanitize_query(...) -> str` and `validate_query(...) -> str` returning cleaned text used downstream in both `rag ask` and `answer_question`; tightened retryable set to `429`/`500`/`503`/`529`/`ConnectError`/`ConnectTimeout` and treated `502`/`504` as ambiguous (`estimated: true`, no retry); pre-registered `false_abstentions <= 2` (`<= 10%`) on `report` with explicit T10 stop-gate keeping `ADR-0005` `Proposed` on miss; bound the `3/3` off-topic check to the `model`-marked integration test and added `pytest -m model` to `T10` verification; specified `rag ask` startup order so cache lookup runs via `store.point_ids()` BEFORE `embedder.load()` (asserted in unit test) and replaced the unverified `< 50 ms` claim with structural skip criteria; added `tests/integration/conftest.py` (`RAG_RESILIENCE__CACHE__PATH`) and `make e2e` to `T9c`; split `T4` (`T4a`/`T4b`), `T6` (`T6a`/`T6b`), and `T9b` (`T9b`/`T9c`) to stay `<= 400` lines per commit; computed `budget_warning` from post-call spend; renamed cache index hash to `index_state_hash`; moved `LLMClient.prompt_version` to `T5` as single source of truth; added `docs/ARCHITECTURE.md` section 9 Spanish retry update to `Surfaces` and `T10`.
- **Round 2 (claude, 2026-12-29): `READY`, cross-vendor, 0 Blocking, on the current text.** 6 Important and 6 Minor findings. `spec.md` was not edited again so the `READY` receipt stays valid; the builder will apply all 12 clarifications during Build:
  - `S7.4` (`T9c`): use `dense.get_encoder_config(embedder_key)` for `dimension` and `collection_slug` when opening `QdrantStore` before `embedder.load()`, and `model_files.get_spec(embedder_key).model_id` for the `embedder_model` cache-key field.
  - `T1` / `T9c`: update `tests/integration/test_ask_e2e.py` to set `RAG_EMBEDDING__MODEL=e5-small` (matching its e5-shaped fake embedder and collection), and run `make e2e` in `T1` as well as `T9c`.
  - `S4.3` (`T5`): cover default fallback rows in `AnthropicClient` under `try/finally` so the breaker always receives one terminal call even if the estimated ledger write raises: any other transport/post-send exception (e.g. `PoolTimeout`, `WriteError`, `CloseError`, `DecodingError`, `RecursionError` while parsing) -> no retry, `estimated=True`, `record_failure()`; any other `5xx` (e.g. `520`, `522`, `524`) -> no retry, `estimated=True`, `record_failure()`; any other non-200 status (e.g. `302`, `408`, `409`, `413`) -> no retry, no ledger entry, `release()`.
  - `S4.3` (`T5`): clarify that with `retry_policy=None` and `circuit_breaker=None` only single-attempt count and absence of a breaker are preserved — the ledger column of the table (`502`/`504` -> `estimated=True`) always applies; add a `502`/`504` unit test with default constructor args.
  - `S6.3` / `S7.4` (`T8`/`T9c`): share one helper for cache-hit `AnswerResult` construction (`retrieval_ms=0.0`) and `ask.cache_hit` logging; pass `cache_degraded: bool = False` (or `cache=None, force_degraded=True` on CLI cache failure) into `answer_question` so a failed CLI lookup neither repeats the 5s busy timeout nor caches the result.
  - `S5.1` / `S5.2` (`T6a`): enumerate concrete static rule IDs covering 4 ES/EN families (`instruction_override`, `system_prompt_exfiltration`, `role_reassignment`, `delimiter_tag_injection`), test at least 2 held-out paraphrases per rule and language plus benign near-misses, and record the `scan_chunks_for_injection` hit count across `knowledge-base/` in `handoff.md`.
  - `S4.2` (`T4a`): track a monotonic state generation token in `CircuitBreaker` (or clamp `_half_open_in_flight` at `0` and ignore stale transitions from earlier generations) so late results from concurrent calls cannot corrupt a newer state; test stale success/failure/release.
  - `T9c`: set `RAG_SECURITY__MAX_QUERY_CHARS=20000` in `test_step_6_loads_model_and_enforces_512_vs_513_token_boundary` so the 512/513 token boundary test stays intact, and document the `2000`-char default limit in `README.md`.
  - `S7.4` (`T9c`): preserve `cost_guard.check_writable()` in step 5 (or on the cache-miss path before `embedder.load()`).
  - `S6.1` (`T3`/`T7`): include a cache schema/format version constant (`CACHE_SCHEMA_VERSION`) in `build_cache_key` and pin `build_user_content` output in a golden unit test so layout changes cannot silently serve stale cached answers.
  - `S7.1` / `S7.2` (`T9a`/`T9b`): return `None` (`null` in JSON) for `abstention_accuracy` / `false_abstention_rate` when a split denominator is `0` (avoiding `ZeroDivisionError`), apply `--threshold` to override the active evidence gate threshold (both dense and reranker when reranker is enabled), and reuse `retrieval_runner.py`'s exact `rbac_leaks` definition (access-level violations + gold docs leaked on `rbac_denied` cases).
  - `tasks.md`: pre-authorize splitting `T5` (`T5a` protocol/prompt_version, `T5b` retry/breaker), `T9b` (`eval-abstention` vs `budget`), and `T9c` (`rag ask` reorder/cache vs output/errors) if any slice approaches 400 authored lines.
- **Approval (2026-12-29):** Human approved `05-generation-resilience` (`$0` LLM cost).
- **Build evidence (`antigravity`, 2026-12-29, `$0.00` Anthropic API cost):**
  - Completed `T1`–`T10` in reviewable TDD vertical slices applying all 12 Round 2 clarifications (`dense.get_encoder_config` + `model_files.get_spec`, `RAG_EMBEDDING__MODEL=e5-small` in `test_ask_e2e.py`, exhaustive `try/finally` breaker table, `502`/`504` `estimated=True` on default constructor, shared `build_cached_answer_result` + `cache_degraded`, 4 enumerated ES/EN injection rule families with `0` hits across all 76 `knowledge-base/` docs and `0` false positives across all 48 `evals/dataset.jsonl` cases, generation-aware `CircuitBreaker`, `RAG_SECURITY__MAX_QUERY_CHARS=20000` in 512-token boundary test, `check_writable()` preserved in step 5, `CACHE_SCHEMA_VERSION` + golden `build_user_content` test, zero-denominator `None` in abstention evaluator).
  - **Offline evidence-gate calibration & single `report` run (`bge-m3` hybrid, `threshold=0.66`, `$0` LLM cost):**
    - `rag eval-abstention --split calibration`:
      `[calibration] cases=16 chunks_checked=80 rbac_leaks=0 degraded_count=0 | abstention_accuracy=1.0000 (4/4) false_abstentions=0/12 false_abstention_rate=0.0000 overall_gate_accuracy=1.0000 | answerable_scores=[0.6897, 0.7543] abstain_scores=[0.5952, 0.6386]`
    - `uv run --no-sync pytest -m model tests/integration/test_resilience_e2e.py -v`: `1 passed, 1 deselected in 7.04 s` (verifying `16/16` calibration gate + `3/3` off-topic `admin` rejections, `rbac_leaks=0`).
    - `rag eval-abstention --split report` (single run after freezing `0.66`):
      `[report] cases=32 chunks_checked=160 rbac_leaks=0 degraded_count=0 | abstention_accuracy=1.0000 (10/10) false_abstentions=2/22 false_abstention_rate=0.0909 overall_gate_accuracy=0.9375 | answerable_scores=[0.6087, 0.7713] abstain_scores=[0.3601, 0.6227]`. All pre-registered targets met (`10/10 >= 0.90`, `2/22 <= 0.10`, `rbac_leaks=0`) -> `ADR-0005` marked `Accepted`.
- **Audit round 1 (claude): `FAIL` (2 Blocking, 6 NonBlocking; 16/20 criteria met) — all 8 findings fixed:**
  - Fixed Blocking 1 (`S6.2`): validated `UUID(_require_str(item["chunk_id"]))` in `cache.py:_deserialize`, caught `RecursionError` in `SqliteResponseCache.get`, closed SQLite connection on schema-creation failure in `_connect`, and added unit tests for non-string `chunk_id`, missing field, and wrong field type.
  - Fixed Blocking 2 (`S6.3`, `S7.1`, `S7.2`): added `set_error` (`sqlite3.OperationalError` + `OSError`) fail-open tests on both answer and pre-LLM abstention paths, malicious-chunk injection scan + `ask.cache_hit` log assertions in `test_generation_service.py`, leaky-store RBAC leak detection test in `test_abstention.py`, and CLI RBAC leak / runtime error / invalid dataset exit-code tests in `test_eval_abstention_command.py`.
  - Fixed all 6 NonBlocking findings: added parametrized `500`/`529`/`ConnectError` retry + `resilience.retry` log + mid-retry budget exhaustion tests in `test_anthropic_client_errors.py`; added unwritable cache dir + malformed cache row CLI tests in `test_ask_command.py`; added `CircuitBreaker` open/half-open/closed recovery E2E test in `test_resilience_e2e.py`; added numeric `RateLimitError.retry_after` attribute; updated `README.md` status banner + zero-API-key command list + unlisted-`5xx` documentation across `README.md`/`docs/ARCHITECTURE.md`/`ADR-0005`; fixed `1/1` model test count and captured exact `rag eval-abstention` output in `handoff.md`.
- **Audit round 2 (claude): `FAIL` (2 Blocking, 6 NonBlocking; 18/20 criteria met, 0 functional defects) — all 8 findings fixed:**
  - Fixed Blocking 1 (`S6.2`): added `test_sqlite_cache_get_deletes_expired_row_without_intervening_set` exercising `cache.get()` expiry deletion directly at `clock() == expires_at` with no intervening `set()`, verified via direct SQLite `COUNT(*) == 0`.
  - Fixed Blocking 2 (`S7.3`): added `test_budget_command_exits_2_on_invalid_pricing_or_config` covering `RAG_BUDGET__PRICING_FILE` and `RAG_LOG_LEVEL=INVALID` exit `2` paths.
  - Fixed all 6 NonBlocking findings: added spy-breaker parametrized test across `502`/`ReadTimeout`/`malformed_200`/`LocalProtocolError`/`ProxyError`/`pre_ledger_err`/`post_ledger_err` in `test_anthropic_client_errors.py`; added `degraded_count` and `reranker_min_score` tests in `test_abstention.py`; updated `docs/ARCHITECTURE.md` line 164 cache-key description (Spanish, linking `ADR-0005`); noted Phase 7 API wiring for `security.rate_limit.*` in `README.md`; committed all fixes BEFORE running final `make scan` + `tests/unit` timing + full verification.
- **Audit round 3 (claude, 2026-12-29): `PASS`, cross-vendor, 20/20 criteria met.** Final post-commit verification on `5cdee4e`: `make lint` (`ruff` + `mypy --strict`, 108 files), `make fmt`, `make test-diff` (`942` unit+contract, `97%` diff coverage), `pytest tests/unit` (`852` passed in `19.84 s`), `make scan` (`gitleaks` 191 commits + `ruff` security + `pip-audit`), `make e2e` (`33/33`), and `pytest -m model tests/integration/test_resilience_e2e.py` (`1/1` in `7.45 s`). Four NonBlocking follow-ups noted for future phases (`tests/unit` 19.84 s vs 10 s target, possessive determiners in `instruction_override`, extra direct tests for `busy_timeout_seconds`/pre-send `KeyboardInterrupt`/cache-hit `budget_warning`, and `GLOSSARY.md` entries).

---

## 3. Delegation Sessions

| Task | Agent | Model | Session ID | Worktree | Updated |
| :--- | :--- | :--- | :--- | :--- | :--- |
| challenge-r2 | claude | opus | cf2db10c-bde4-4bc9-a277-560d291757b9 | - | 2026-12-29 |
| audit-r1 | claude | opus | ea7dd89f-0ebf-435a-ac4d-639f1c83afb6 | - | 2026-12-29 |
| audit-r2 | claude | opus | 229a01ed-16d4-4a8c-afe5-ab17020d44f7 | - | 2026-12-29 |
| audit-r3 | claude | opus | 75f53efb-7cd8-4108-b67e-1948c6c0ea97 | - | 2026-12-29 |

---

## 4. Prompt Versions

| Task | Prompt ID@Version | Builder Model | Verifier Model | RDD Receipt | Findings |
| :--- | :--- | :--- | :--- | :--- | :--- |
| challenge-r2 | architect/spec-challenge@v4 | - | opus | - | READY |
| audit-r1 | reviewer/adversarial-diff-review@v6 | - | opus | - | FAIL |
| audit-r2 | reviewer/adversarial-diff-review@v6 | - | opus | - | FAIL |
| audit-r3 | reviewer/adversarial-diff-review@v6 | - | opus | - | PASS |
