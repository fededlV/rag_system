# Implementation Tasks: `05-generation-resilience`

- **Spec Reference:** `specs/05-generation-resilience/spec.md` (`Status` must be `Approved` before execution)
- **Delivery Strategy:** Bottom-up TDD (`Red -> Green -> Refactor`), reviewable vertical slices (`<= 400` authored changed lines per commit). Tasks run sequentially in order; every commit passes `make lint && make fmt && make test && make test-diff`.

---

## Task Breakdown

### `T1`: Configuration schema extensions & calibrated `bge_m3_min_score`
- **Covers Spec IDs:** `S1.1`
- **Dependencies:** `None`
- **Route:** `worker`
- **Risk Tier:** `high (shared configuration schema)`
- **Target Modules / Files:** `src/rag_system/config.py`, `configs/settings.yaml`, `tests/unit/conftest.py`, `tests/unit/test_config.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for every new/updated setting in `S1.1` (`retrieval.bge_m3_min_score=0.66`, `generation.prompt_version`, `budget.warn_threshold_ratio`, `resilience.retry.*`, `resilience.circuit_breaker.*`, `resilience.cache.*`, `security.max_query_chars`, `security.rate_limit.*`), missing keys, boolean rejection on ints/floats, strict bool parsing for `cache.enabled`/`rate_limit.enabled`, non-finite float rejection, and cross-field `max_delay_seconds >= base_delay_seconds` naming both keys and origins without leaking rejected values.
  - [ ] GREEN: `load_settings()` passes all unit tests; `tests/unit/conftest.py` updated with all new defaults.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T2`: Domain errors, `CachedAnswer`, `AnswerResult` fields, & `ResponseCache` protocol
- **Covers Spec IDs:** `S2.1`
- **Dependencies:** `T1`
- **Route:** `worker`
- **Risk Tier:** `high (domain/ports.py)`
- **Target Modules / Files:** `src/rag_system/domain/errors.py`, `src/rag_system/domain/models.py`, `src/rag_system/domain/ports.py`, `src/rag_system/domain/__init__.py`, `tests/fakes.py`, `tests/unit/test_ports.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for `CircuitOpenError(GenerationError)`, `GuardrailError`, `RateLimitError`, `CachedAnswer` (`answer` `repr=False`), `AnswerResult` defaults (`prompt_version="v1"`, `cached=False`, `budget_warning=False`), `ResponseCache` protocol + `FakeResponseCache`, and zero third-party imports in `domain/`. (`LLMClient.prompt_version` is added in `T5` alongside `AnthropicClient` and `FakeLLMClient`.)
  - [ ] GREEN: domain types, protocol, and fakes pass all tests and `mypy --strict`.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T3`: Versioned prompt registry (`generation/prompts.py`)
- **Covers Spec IDs:** `S3.1`
- **Dependencies:** `T2`
- **Route:** `worker`
- **Risk Tier:** `medium`
- **Target Modules / Files:** `src/rag_system/generation/prompts.py`, `tests/unit/test_prompts.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for `PromptTemplate`, `DEFAULT_PROMPT_VERSION`, `PROMPT_VERSIONS`, `get_prompt("v1")` SHA-256 verification, unknown version `ValueError`, and backward-compatible `build_system_prompt()` / `build_user_content()`.
  - [ ] GREEN: `prompts.py` passes all unit tests.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T4a`: Resilience policies (`RetryPolicy`, `CircuitBreaker` with `release()`) & telemetry allowlist
- **Covers Spec IDs:** `S4.1`, `S4.2`, `S8.1`
- **Dependencies:** `T2`
- **Route:** `worker`
- **Risk Tier:** `high (resilience, availability)`
- **Target Modules / Files:** `src/rag_system/resilience/policies.py`, `src/rag_system/observability/telemetry.py`, `tests/unit/test_policies.py`, `tests/unit/test_telemetry.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for `RetryPolicy` exponential backoff + jitter bounds + `Retry-After` clamping; `CircuitBreaker` `closed -> open -> half_open -> closed/open` transitions, `half_open_max_calls` concurrency rejection, `release()` freeing half-open probe slots without changing state or failure count, and `ALLOWED_FIELDS` redaction in `telemetry.py` (`prompt_version`, `cached`, `budget_warning`, `circuit_state`, `retry_after_seconds`, `rule_id`).
  - [ ] GREEN: `policies.py` and `telemetry.py` pass all unit tests (`<= 400` authored lines).
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T4b`: `CostGuard` warning threshold & budget summary
- **Covers Spec IDs:** `S4.4`
- **Dependencies:** `T4a`
- **Route:** `worker`
- **Risk Tier:** `high (cost control)`
- **Target Modules / Files:** `src/rag_system/resilience/cost_guard.py`, `tests/unit/test_cost_guard.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for `CostGuard(..., warn_threshold_ratio=0.80)`, `BudgetSummary`, `is_warning()`, `budget.warning` log on crossing threshold, `budget.exceeded` log before `BudgetExceededError`, and fail-closed `CostLedgerError` on corrupt ledger.
  - [ ] GREEN: `cost_guard.py` passes all unit tests (`<= 400` authored lines).
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T5`: `AnthropicClient` retry, circuit breaker, & `LLMClient.prompt_version`
- **Covers Spec IDs:** `S2.1`, `S4.3`
- **Dependencies:** `T3`, `T4b`
- **Route:** `worker`
- **Risk Tier:** `high (generation/anthropic_client.py, domain/ports.py, cost control)`
- **Target Modules / Files:** `src/rag_system/domain/ports.py`, `src/rag_system/generation/anthropic_client.py`, `tests/fakes.py`, `tests/unit/test_ports.py`, `tests/unit/test_anthropic_client.py`, `tests/unit/test_anthropic_client_errors.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for `LLMClient.prompt_version` on `AnthropicClient` and `FakeLLMClient`; single `allow_request()` per attempt; retry on `429`/`500`/`503`/`529`/`ConnectError`/`ConnectTimeout` with `Retry-After` and zero estimated ledger entries; no retry + `estimated: true` on `502`/`504`/`ReadTimeout`/`WriteTimeout`/`ReadError`/`RemoteProtocolError`/malformed `200 OK`; budget re-check before each retry; circuit breaker open rejection (`CircuitOpenError`, zero HTTP calls), half-open recovery, and **half-open `release()` on `BudgetExceededError`, `400`, `401`, and `KeyboardInterrupt` admitting the next call**.
  - [ ] GREEN: `AnthropicClient` and `LLMClient` protocol pass all unit and contract tests with `$0` paid calls (`<= 400` authored lines).
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T6a`: Input/chunk guardrails, PII redaction, & query hashing (`security/guardrails.py`)
- **Covers Spec IDs:** `S5.1`, `S5.2`
- **Dependencies:** `T2`, `T4a`
- **Route:** `worker`
- **Risk Tier:** `high (security/**, untrusted content, PII)`
- **Target Modules / Files:** `src/rag_system/security/guardrails.py`, `tests/unit/test_guardrails.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for `sanitize_query` (control chars, NFC, trim, length on cleaned text), `validate_query` returning cleaned text (EN/ES prompt-injection blocking, `security.injection_blocked` log with zero query text, `0` false positives across all 48 cases of `evals/dataset.jsonl`), `scan_chunks_for_injection` (non-mutating detection + safe log), `redact_pii` (email, SSN, phone, compensation), and NFC `hash_query`.
  - [ ] GREEN: `guardrails.py` passes all unit tests (`<= 400` authored lines).
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T6b`: Thread-safe `SlidingWindowRateLimiter`
- **Covers Spec IDs:** `S5.3`
- **Dependencies:** `T6a`
- **Route:** `worker`
- **Risk Tier:** `high (security/**)`
- **Target Modules / Files:** `src/rag_system/security/guardrails.py`, `tests/unit/test_rate_limiter.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for `SlidingWindowRateLimiter` allowing `max_requests`, rejecting the `(max_requests + 1)`-th with `RateLimitError` (safe `retry_after`, never echoing `key`, logging `security.rate_limited`), recovering after `window_seconds`, and isolating independent keys.
  - [ ] GREEN: `SlidingWindowRateLimiter` passes all unit tests (`<= 400` authored lines).
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T7`: Role-partitioned SQLite response cache (`resilience/cache.py`)
- **Covers Spec IDs:** `S6.1`, `S6.2`
- **Dependencies:** `T2`, `T6a`
- **Route:** `worker`
- **Risk Tier:** `high (resilience/cache.py, RBAC, PII)`
- **Target Modules / Files:** `src/rag_system/resilience/cache.py`, `tests/unit/test_cache.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for `compute_index_state_hash`, `build_cache_key` sensitivity to every one of the 17 fields (`query_hash`, `role`, `model_id`, `prompt_version`, `prompt_sha256`, `index_state_hash`, `retrieval_mode`, `embedder_model`, `top_k`, `min_score`, `rrf_k`, `prefetch_limit`, `reranker_enabled`, `reranker_model`, `reranker_candidates`, `reranker_min_score`, `as_of_date`), lazy initialization (no disk touch in `__init__`), atomic `0o600` creation + widening permission tightening, `busy_timeout_seconds`, cross-instance persistence, global expired-row purge on `set()`, LRU `max_entries` eviction, malformed row self-healing (`cache.corrupt_entry` -> miss), `clear()`, and asserting raw query text is absent from the SQLite file.
  - [ ] GREEN: `cache.py` passes all unit tests (`<= 400` authored lines).
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T8`: `answer_question` guardrail, cache, `prompt_version`, & post-call `budget_warning`
- **Covers Spec IDs:** `S6.3`
- **Dependencies:** `T5`, `T6a`, `T7`
- **Route:** `worker`
- **Risk Tier:** `high (RBAC, PII, cache integration)`
- **Target Modules / Files:** `src/rag_system/generation/service.py`, `tests/unit/test_generation_service.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for `validate_query` returning cleaned text used downstream, reading `llm.prompt_version`, cache hit short-circuit (`cached=True`, `cost_usd=0.0`, zero retriever/LLM calls, `ask.cache_hit` log), caching verified answers and pre-LLM gate abstentions, **NOT caching post-LLM abstentions** (`refusal`, rejected citation, no citations), **NOT caching any response with `hr_confidential` chunks** (`Role.HR` and `Role.ADMIN`), NOT caching `degraded=True`, fail-open degradation on `sqlite3.Error`/`OSError` (`degraded=True`, `cache.error`), post-call `budget_warning` crossing 80%, and chunk injection scanning.
  - [ ] GREEN: `generation/service.py` passes all unit tests (`<= 400` authored lines).
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T9a`: Deterministic abstention evaluator (`evaluation/abstention.py`)
- **Covers Spec IDs:** `S7.1`
- **Dependencies:** `T2`
- **Route:** `worker`
- **Risk Tier:** `medium`
- **Target Modules / Files:** `src/rag_system/evaluation/abstention.py`, `tests/unit/test_abstention.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for `evaluate_abstention` across `calibration`, `report`, and `all` splits, exact gate parity with `answer_question`, confusion counts, `abstention_accuracy`, `false_abstention_rate`, `overall_gate_accuracy`, `rbac_leaks`, and min/max score ranges.
  - [ ] GREEN: `evaluation/abstention.py` passes all unit tests.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T9b`: CLI `rag eval-abstention` & `rag budget`
- **Covers Spec IDs:** `S7.2`, `S7.3`
- **Dependencies:** `T4b`, `T9a`
- **Route:** `worker`
- **Risk Tier:** `medium`
- **Target Modules / Files:** `src/rag_system/cli/main.py`, `tests/unit/test_eval_abstention_command.py`, `tests/unit/test_budget_command.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for `rag eval-abstention` (text + `--json`, `false_abstentions`/`false_abstention_rate`, `--threshold`, exit codes `0`/`1`/`2`) and `rag budget` (works without `ANTHROPIC_API_KEY`, text + `--json`, corrupt ledger exit `1`).
  - [ ] GREEN: both commands pass all unit tests (`<= 400` authored lines).
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T9c`: CLI `rag ask` hardening & integration cache isolation
- **Covers Spec IDs:** `S7.4`
- **Dependencies:** `T8`, `T9b`
- **Route:** `worker`
- **Risk Tier:** `high (CLI entrypoints, RBAC, cost control)`
- **Target Modules / Files:** `src/rag_system/cli/main.py`, `tests/integration/conftest.py`, `tests/unit/test_ask_command.py`, `tests/unit/test_ask_failures.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for `rag ask` exact startup order (`validate_query` returning cleaned text used downstream, `GuardrailError` exit `2`, cache lookup via `store.point_ids()` BEFORE `embedder.load()` asserting `embedder.load()` is NOT called on a cache hit, `--no-cache`, non-database cache file / unwritable cache dir / malformed cache row fail-open with `degraded=True`, `CircuitOpenError` exit `1`, `--json` fields `prompt_version`/`cached`/`budget_warning`, and `WARNING budget>=...%` text output), and `tests/integration/conftest.py` isolating `RAG_RESILIENCE__CACHE__PATH` to `tmp_path`.
  - [ ] GREEN: all unit and integration tests pass (`<= 400` authored lines).
- **Verification Command:** `make lint && make fmt && make test && make test-diff && make e2e`
- **Status:** `[ ] pending`

### `T10`: Offline abstention calibration, `model` off-topic test, fault-injection E2E, `ADR-0005`, & docs
- **Covers Spec IDs:** `S8.2`, `S8.3`
- **Dependencies:** `T9c`
- **Route:** `worker`
- **Risk Tier:** `medium`
- **Target Modules / Files:** `tests/integration/test_resilience_e2e.py`, `docs/ARCHITECTURE.md`, `docs/adr/0005-resilience-cache-guardrails-and-prompt-versioning.md`, `README.md`, `specs/05-generation-resilience/handoff.md`
- **Acceptance Criteria:**
  - [ ] RED: integration tests verify cross-process SQLite cache hits (`role` isolation, `hr_confidential` never cached, corrupt cache graceful degradation), simulated `429`/`503` retry recovery and circuit-breaker open/half-open recovery (`$0` LLM cost), and `model`-marked `bge-m3` `calibration` abstention gate (`16/16` + `3/3` off-topic `admin` queries, `0` RBAC leaks).
  - [ ] GREEN: run `rag eval-abstention --split calibration` (`16/16`) and `uv run --no-sync pytest -m model tests/integration/test_resilience_e2e.py -v` (`3/3` off-topic), freeze `0.66`, run `rag eval-abstention --split report` ONCE, record exact tables in `handoff.md` and `README.md`. If `report` meets `abstention_accuracy >= 0.90`, `false_abstentions <= 2`, and `rbac_leaks == 0`, update `docs/ARCHITECTURE.md` section 9 (Spanish, linking `ADR-0005`) and mark `ADR-0005` `Accepted`; otherwise stop with `ADR-0005` `Proposed` and ask human.
- **Verification Command:** `make lint && make fmt && make test-diff && make scan && make e2e && uv run --no-sync pytest -m model tests/integration/test_resilience_e2e.py -v`
- **Status:** `[ ] pending`
