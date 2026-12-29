# ADR-0005: Resilience Policies, Role-Partitioned SQLite Cache (`hr_confidential` Excluded), Input Guardrails, and Prompt Versioning

- **Status:** Accepted
- **Date:** 2026-12-29
- **Related Spec:** `specs/05-generation-resilience/spec.md`

## Context

Phase 3 introduced the direct `httpx` Anthropic adapter and fail-closed append-only JSONL cost ledger (`ADR-0003`), and Phase 4 adopted `bge-m3` hybrid retrieval as default (`ADR-0004`). Before running larger evaluation suites (Phase 6) and exposing a FastAPI service (Phase 7), Phase 5 must harden the generation path against transient upstream failures, avoid repeat LLM spend on identical queries, protect against prompt-injection and oversized inputs, calibrate the `bge-m3` evidence gate, and version prompts for reproducibility.

Three constraints shape the design:
1. **Zero new dependencies:** keep the `pip-audit` surface minimal by using Python 3.12 stdlib (`sqlite3`, `threading`, `hashlib`, `re`, `time`, `random`, `unicodedata`).
2. **Strict `$5.00` budget protection:** retries must never risk double-billing ambiguous gateway or post-send timeouts.
3. **Strict PII / `hr_confidential` boundary:** confidential employee compensation and evaluation data must never be persisted to disk in a response cache or written to logs.

## Decision

1. **Unbilled-only retries & in-process circuit breaker with neutral `release()` (`resilience/policies.py`, `generation/anthropic_client.py`):**
   - Retry with exponential backoff + jitter (respecting numeric `Retry-After` on `429`/`503`) **only** on server-side rejections / pre-send connection errors: HTTP `429`, `500`, `503`, `529`, `httpx.ConnectError`, and `httpx.ConnectTimeout`.
   - **Never retry** ambiguous gateway or post-send faults (`HTTP 502`, `504`, any other unlisted `5xx`, `httpx.ReadTimeout`, `httpx.WriteTimeout`, `httpx.ReadError`, `httpx.RemoteProtocolError`, malformed `200 OK` usage); they record `estimated: true` in `CostGuard` (`ADR-0003`) and raise `GenerationError` immediately.
   - Wrap each attempt in a single `CircuitBreaker.allow_request()` acquisition (`closed -> open -> half_open`) terminating in `record_success()`, `record_failure()`, or `release()`. Neutral/local outcomes (`BudgetExceededError`, `CostLedgerError` pre-call, HTTP `400`/`401`/`403`/`404`/`422`, `KeyboardInterrupt`) call `release()` so half-open probe slots are never leaked.
2. **Role-partitioned local SQLite response cache with `hr_confidential` exclusion (`resilience/cache.py`):**
   - Persist non-confidential, non-degraded verified answers and pre-LLM evidence-gate abstentions in `.rag/response_cache.sqlite3` (lazy-opened, atomic `0o600` creation, TTL + LRU eviction, expired-row purge on `set()`, `busy_timeout_seconds=5.0`) so separate CLI invocations (`rag ask`), Phase 6 eval runs, and Phase 7 API calls share `$0` cache hits without loading ONNX embedding weights on hits.
   - Partition every cache key by SHA-256 over 17 dimensions: `(query_hash, role, model_id, prompt_version, prompt_sha256, index_state_hash, retrieval_mode, embedder_model, top_k, min_score, rrf_k, prefetch_limit, reranker_enabled, reranker_model, reranker_candidates, reranker_min_score, as_of_date)`. `index_state_hash` is derived from `QdrantStore.point_ids()` (distinct from `IngestionReport.index_version`, which hashes document fingerprints during ingestion). Raw query text is never stored.
   - **Never write to the cache** when any retrieved chunk has `access_level == hr_confidential`, when `degraded == True`, or when an abstention occurs post-LLM (`refusal`, rejected citation, or missing citations).
   - Unlike `CostGuard` (which fails closed), cache SQLite/OS errors fail open with `WARNING cache.error` and `degraded=True`, and corrupt rows are deleted and treated as misses (`cache.corrupt_entry`).
3. **Deterministic guardrails & sliding-window rate limiter (`security/guardrails.py`):**
   - `sanitize_query` strips non-printable control characters, trims outer whitespace, applies Unicode NFC normalization (preserving case and accents), and enforces `security.max_query_chars` on the cleaned text. `validate_query` adds deterministic ES/EN prompt-injection blocking (`GuardrailError`, verified for `0` false positives across `evals/dataset.jsonl`) and returns the cleaned string used downstream by `hash_query`, retrieval, and generation.
   - Scan retrieved chunks for embedded injection patterns without mutating or dropping legitimate corpus text (preserving exact citations), logging static `rule_id` metadata only.
   - Provide `redact_pii`, NFC `hash_query`, and a thread-safe `SlidingWindowRateLimiter` ready for Phase 7 FastAPI middleware.
4. **Versioned prompts & calibrated `bge-m3` evidence gate (`generation/prompts.py`, `configs/settings.yaml`):**
   - Register immutable `PromptTemplate(version, system_prompt, sha256)` entries (`v1` default) exposed via `LLMClient.prompt_version` so cache keys, telemetry, and eval reports record the exact prompt version and hash.
   - Calibrate `retrieval.bge_m3_min_score` from `0.50` to `0.66` based solely on the Phase 4 `calibration` score separation (`abstain_max=0.6386`, `answerable_min=0.6897`), and add `rag eval-abstention` for `$0` offline verification against pre-registered `report` targets (`abstention_accuracy >= 0.90`, `false_abstentions <= 2`, `rbac_leaks == 0`).

## Alternatives Considered

1. **In-memory cache only:** Avoids disk persistence entirely, but gives zero cache hits across separate `rag ask` CLI invocations. Rejected in favor of lazy-opened `0o600` SQLite with strict `hr_confidential` exclusion.
2. **Caching `hr_confidential` responses on disk with `0o600`:** Simpler write path, but persists confidential employee compensation answers to local storage unnecessarily. Rejected to uphold defense-in-depth on `hr_confidential`.
3. **Retrying `ReadTimeout` or `502`/`504` with `estimated: true` per attempt:** Improves resilience to slow reads/gateways, but risks burning `3x` estimated cost against the `$5.00` cap on a single slow query. Rejected.
4. **External retry library (`tenacity`) or Redis cache:** Adds runtime dependencies and infrastructure complexity unnecessary for a local-first system. Rejected.

## Consequences

- **Positive:** Zero new dependencies; `$0` cross-process CLI cache hits that skip ONNX model loading; confidential HR data never touches the disk cache; transient upstream hiccups recover automatically without risking budget double-charging or half-open breaker deadlock; `rag eval-abstention` verifies gate accuracy and false-abstention rates offline.
- **Negative / Risks:** In-process `CircuitBreaker` and `SlidingWindowRateLimiter` do not share state across separate CLI processes (acceptable; they become long-lived in Phase 6 eval runner and Phase 7 FastAPI). Deterministic regex injection rules are defense-in-depth alongside the untrusted-data system prompt, not a standalone silver bullet against novel obfuscated attacks.
