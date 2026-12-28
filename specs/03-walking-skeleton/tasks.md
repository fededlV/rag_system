# Implementation Tasks: `03-walking-skeleton`

- **Spec Reference:** `specs/03-walking-skeleton/spec.md` (`Status` must be `Approved` before execution)
- **Delivery Strategy:** Bottom-up TDD (`Red -> Green -> Refactor`), reviewable vertical slices (`<= 400` authored changed lines per commit). Tasks run sequentially in order; each commit passes `make lint && make fmt && make test && make test-diff`.

---

## Task Breakdown

### `T1`: Settings extensions
- **Covers Spec IDs:** `S1.1`
- **Dependencies:** `None`
- **Route:** `worker`
- **Risk Tier:** `high (shared configuration schema)`
- **Target Modules / Files:** `src/rag_system/config.py`, `configs/settings.yaml`, `.gitignore`, `.env.example`, `tests/unit/conftest.py`, `tests/unit/test_config.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for every new settings rule in `S1.1`, including HTTPS-only non-loopback `api_base_url`, rejected userinfo/query/fragment, boolean rejection on ints, and `max_cost_per_query_usd > max_budget_usd` naming both keys and origins.
  - [ ] GREEN: `load_settings()` passes all tests; `tests/unit/conftest.py` includes the new keys; `.gitignore` excludes `.rag/`; `.env.example` documents `ANTHROPIC_API_KEY` and `RAG_BUDGET__LEDGER_PATH`.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T2`: Domain models, errors, `LLMClient` port, and shared fakes
- **Covers Spec IDs:** `S2.1`, `S2.2`
- **Dependencies:** `T1`
- **Route:** `worker`
- **Risk Tier:** `high (domain/ports.py)`
- **Target Modules / Files:** `src/rag_system/domain/models.py`, `src/rag_system/domain/ports.py`, `src/rag_system/domain/errors.py`, `src/rag_system/domain/__init__.py`, `src/rag_system/retrieval/dense.py`, `tests/unit/test_ports.py`, `tests/unit/test_dense.py`, `tests/fakes.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for `repr()` hiding `RawCitation.cited_text`, `Citation.cited_text`, `GenerationResponse.text`, and `AnswerResult.answer`, for `Tokenizer.count_query_input` on `E5Tokenizer` and `FakeTokenizer`, and for `LLMClient` protocol compliance and zero third-party imports in `domain/`.
  - [ ] GREEN: types, errors (`PricingError`, `BudgetExceededError`, `CostLedgerError`, `GenerationError`), `LLMClient` protocol, `count_query_input`, `FakeLLMClient`, and role-filtered `MemoryStore.search` with configurable scores in `tests/fakes.py` pass all tests.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T3`: Pricing table and loader (`configs/pricing.yaml`)
- **Covers Spec IDs:** `S1.2`, `S3.1`
- **Dependencies:** `T2`
- **Route:** `worker`
- **Risk Tier:** `high (configs/pricing.yaml, Cost control)`
- **Target Modules / Files:** `configs/pricing.yaml`, `src/rag_system/resilience/__init__.py`, `src/rag_system/resilience/pricing.py`, `tests/unit/test_pricing.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for every invalid `pricing.yaml` case in `S1.2` (missing/malformed, negative/non-finite, unknown field, partial long-context triple, long-context triple with `input_per_mtok == 0`), unknown model, and the three worked cost examples in `S3.1` (100,000 vs 100,001 tokens and cache write scaling) within `1e-12`.
  - [ ] GREEN: `load_pricing()` and `PricingTable.calculate_cost()` pass all unit tests.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T4`: Cost ledger and `CostGuard`
- **Covers Spec IDs:** `S3.2`, `S3.3`, `S3.4`
- **Dependencies:** `T3`
- **Route:** `worker`
- **Risk Tier:** `high (Cost control, PII)`
- **Target Modules / Files:** `src/rag_system/resilience/cost_guard.py`, `tests/unit/test_cost_guard.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for per-query cap, total cap, side-effect-free pre-call writability check, `cost_ledger.created` logged through `check_budget` -> `record_usage`, `O_APPEND` JSONL write with `estimated` flag and zero text fields, non-empty ledger missing trailing `\n`, and fail-closed `CostLedgerError` (naming damaged line and repair hint) on corrupt/unreadable/unwritable ledger.
  - [ ] GREEN: `CostGuard` passes all unit tests.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T5`: Early wire probe, prompts, `chunk_blocks`, `search_result` builder, and language detection
- **Covers Spec IDs:** `S4.1`, `S6.1`, `S9.3` (early probe)
- **Dependencies:** `T2`
- **Route:** `worker`
- **Risk Tier:** `high (Untrusted content / prompt injection)`
- **Target Modules / Files:** `src/rag_system/generation/__init__.py`, `src/rag_system/generation/prompts.py`, `tests/unit/test_prompts.py`, `tests/fixtures/anthropic_search_result_response.json`
- **Acceptance Criteria:**
  - [ ] Run the human-authorized 1-request live wire probe (`S9.3`, `< $0.002`), save sanitized response to `tests/fixtures/anthropic_search_result_response.json`, record cost in `handoff.md`, and seed `.rag/cost_ledger.jsonl`.
  - [ ] RED: tests fail for `chunk_blocks`, anti-injection/bilingual/contradiction/abstention instructions, `search_result` schema with `citations.enabled: true`, optional `as_of_date`, unaccented Spanish detection, and `detect_language(case.question) == case.language` across all 48 cases in `evals/dataset.jsonl`.
  - [ ] GREEN: `chunk_blocks`, `detect_language`, `build_system_prompt`, and `build_user_content` pass all tests.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T6`: Anthropic HTTP adapter (`AnthropicClient`)
- **Covers Spec IDs:** `S5.1`, `S5.2`, `S5.3`
- **Dependencies:** `T4`, `T5`
- **Route:** `worker`
- **Risk Tier:** `high (generation/anthropic_client.py, Cost control, PII)`
- **Target Modules / Files:** `src/rag_system/generation/anthropic_client.py`, `tests/unit/test_anthropic_client.py`
- **Acceptance Criteria:**
  - [ ] May be split into two `<= 400`-line commits: (a) happy path, exact body/path, fixture contract test; (b) exhaustive failure classes, `KeyboardInterrupt`, sanitization, and proxy bypass.
  - [ ] RED: tests with `httpx.MockTransport`, `tests/fixtures/anthropic_search_result_response.json`, and a local proxy listener fail for exact `/v1/messages` path, exact body fields (`model`, `max_tokens`, `system`, `messages`), pre-call `len(body_bytes) + 512` estimate, missing/`null` cache tokens as `0`, recording usage BEFORE parsing content/citations, unknown block tolerance, certainly-unbilled zero-ledger writes, ambiguous failures + `KeyboardInterrupt` `estimated=True` ledger writes, post-call ledger write error -> `CostLedgerError`, sanitized error messages (no key or sentinel), no retries, and proxy bypass (`trust_env=False`).
  - [ ] GREEN: `AnthropicClient` passes all unit tests with `$0` external calls.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T7`: Telemetry allowlist update
- **Covers Spec IDs:** `S7.1`
- **Dependencies:** `T2`
- **Route:** `worker`
- **Risk Tier:** `high (observability/**, PII)`
- **Target Modules / Files:** `src/rag_system/observability/telemetry.py`, `tests/unit/test_telemetry.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for the new safe metadata fields in `ALLOWED_FIELDS` and verify that `question`, `answer`, `cited_text`, `text`, and `api_key` remain redacted.
  - [ ] GREEN: `ALLOWED_FIELDS` updated and redaction tests pass.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T8`: Generation service (`answer_question`) with evidence gate & citation verification
- **Covers Spec IDs:** `S6.1`, `S6.2`, `S6.3`, `S6.4`
- **Dependencies:** `T5`, `T6`, `T7`
- **Route:** `worker`
- **Risk Tier:** `high (RBAC, Untrusted content, PII)`
- **Target Modules / Files:** `src/rag_system/generation/service.py`, `tests/unit/test_generation_service.py`
- **Acceptance Criteria:**
  - [ ] RED: tests with fakes fail for pre-LLM abstention (empty or `< min_score`, ES & EN messages, zero LLM calls, real cumulative `budget_spent_usd` preserved), role propagation to `VectorStore.search`, single-block and multi-block-across-blank-line citation verification via `chunk_blocks` (both space-joined and directly concatenated `cited_text`), bad `search_result_index`/`source`/block-range/altered-text rejection, fail-closed abstention on mixed valid+invalid citations or `refusal` or zero citations, and `GenerationError` on `stop_reason == "max_tokens"` or any unknown `stop_reason`.
  - [ ] GREEN: `answer_question` passes all unit tests.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T9`: RBAC `allowed_levels` accessor & retrieval evaluation runner
- **Covers Spec IDs:** `S8.3`
- **Dependencies:** `T2`, `T7`
- **Route:** `worker`
- **Risk Tier:** `high (security/rbac.py, RBAC)`
- **Target Modules / Files:** `src/rag_system/security/rbac.py`, `tests/unit/test_rbac.py`, `src/rag_system/evaluation/retrieval_runner.py`, `tests/unit/test_retrieval_runner.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for `allowed_levels(role)` against the literal matrix (and `TypeError` for non-`Role`), split separation (`calibration` vs `report`), IR metrics aggregation, and RBAC leak detection across ALL evaluated cases (`access_level`) plus `gold_doc_ids` on `rbac_denied` cases.
  - [ ] GREEN: `allowed_levels` and `evaluate_dense_retrieval` pass all unit tests.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T10`: CLI command `rag eval-retrieval`
- **Covers Spec IDs:** `S8.3`
- **Dependencies:** `T9`
- **Route:** `worker`
- **Risk Tier:** `high (RBAC)`
- **Target Modules / Files:** `src/rag_system/cli/main.py`, `tests/unit/test_eval_retrieval_command.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for `rag eval-retrieval` (`--dataset`, `--split`, `--k` 1..50, `--json`), zero requirement for `ANTHROPIC_API_KEY`, exit `0` with `rbac_leaks=0`, exit `1` on `rbac_leaks > 0` or runtime error, and exit `2` on invalid config, dataset (including a split with zero `answer` cases), or args.
  - [ ] GREEN: `rag eval-retrieval` passes all unit tests.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T11a`: CLI command `rag ask` — happy path, abstention, and output formats
- **Covers Spec IDs:** `S8.1`
- **Dependencies:** `T8`, `T10`
- **Route:** `worker`
- **Risk Tier:** `high (RBAC, Cost control)`
- **Target Modules / Files:** `src/rag_system/cli/main.py`, `tests/unit/test_ask_command.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for `rag ask` default `viewer` role, `--role`, `--as-of`, human output (answer, numbered citations, summary line), and `--json` output (with `null` for `input_tokens`, `output_tokens`, `generation_ms` on pre-LLM abstention, and real `budget_spent_usd`).
  - [ ] GREEN: `rag ask` happy path and abstention tests pass.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T11b`: CLI command `rag ask` — ordered checks, token guard, and privacy matrix
- **Covers Spec IDs:** `S7.2`, `S8.2`
- **Dependencies:** `T11a`
- **Route:** `worker`
- **Risk Tier:** `high (Cost control, PII)`
- **Target Modules / Files:** `src/rag_system/cli/main.py`, `tests/unit/test_ask_failures.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for ordered checks `1`–`7` in `S8.2`, 512 vs 513 token question boundary (exit `2`, no quote), `KeyboardInterrupt` & unexpected exception handling, and the four-sentinel privacy matrix at `DEBUG` across success, abstention, and failures.
  - [ ] GREEN: all `rag ask` failure and privacy tests pass.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T12`: Integration tests, real-model baseline, smoke check, and docs
- **Covers Spec IDs:** `S9.1`, `S9.2`, `S9.3`, `S9.4`
- **Dependencies:** `T11b`
- **Route:** `worker`
- **Risk Tier:** `medium`
- **Target Modules / Files:** `tests/integration/conftest.py`, `tests/integration/test_ask_e2e.py`, `tests/integration/test_eval_retrieval_e2e.py`, `tests/unit/test_anthropic_client.py`, `tests/fixtures/anthropic_search_result_response.json`, `README.md`, `docs/adr/0003-anthropic-http-adapter-and-cost-ledger.md`
- **Acceptance Criteria:**
  - [ ] RED: autouse fixture in `tests/integration/conftest.py` isolates API key, base URL (`http://127.0.0.1:1`), and ledger path; E2E tests against real Qdrant + local fake Anthropic server verify `rag ask` (RBAC denial, citations, budget cap) and `rag eval-retrieval`; `model` test ingests into a unique prefix and checks `calibration` metrics against `A3` within `1e-4` with `rbac_leaks == 0`.
  - [ ] GREEN: `make lint && make fmt && make test && make test-diff && make scan && make e2e` and `uv run --no-sync pytest -m model` pass; `rag eval-retrieval --split all` run once with both `calibration` and `report` recorded in `handoff.md`; human-authorized 1 ES + 1 EN `rag ask` smoke check + estimate check recorded in `handoff.md`; `README.md` and `ADR-0003` updated.
- **Verification Command:** `make lint && make fmt && make test && make test-diff && make scan && make e2e`
- **Status:** `[ ] pending`
