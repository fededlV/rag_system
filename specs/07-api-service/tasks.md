# Implementation Tasks: `07-api-service`

- **Spec Reference:** `specs/07-api-service/spec.md` (`Status` must be `Approved` before execution)
- **Delivery Strategy:** Bottom-up TDD (`Red -> Green -> Refactor`), reviewable vertical slices (`<= 400` authored changed lines per commit; `uv.lock` and `docs/openapi.json` do not count). A task that would exceed the limit is split into `a` and `b` commits. `T1` to `T16` make no request to Anthropic.

---

## Task Breakdown

### `T1`: Settings and dependencies
- **Covers Spec IDs:** `S1.1`, `S1.2`
- **Dependencies:** `None`
- **Route:** `worker`
- **Risk Tier:** `high (shared configuration schema)`
- **Target Modules / Files:** `pyproject.toml`, `uv.lock`, `configs/settings.yaml`, `.env.example`, `src/rag_system/config.py`, `tests/unit/conftest.py`, `tests/unit/test_config.py`, `tests/unit/test_project_metadata.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for each setting, each invalid value, and the dependency groups.
  - [ ] GREEN: they pass, and no locked version moves.
- **Verification Command:** `make lint && make fmt && make test && make test-diff && make scan && make build`
- **Status:** `[ ] pending`

### `T2`: Durable budget reservations
- **Covers Spec IDs:** `S5.1`, `S5.3`
- **Dependencies:** `T1`
- **Route:** `worker`
- **Risk Tier:** `high (cost control)`
- **Target Modules / Files:** `src/rag_system/resilience/reservations.py`, `src/rag_system/resilience/cost_guard.py`, `tests/unit/test_reservations.py`, `tests/unit/test_cost_guard.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for threads, two processes, the exact limit, the file mode, a corrupt or locked file, and a read that must not create the file.
  - [ ] GREEN: they pass, and the ledger format does not change.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T3`: Reservations in the transport
- **Covers Spec IDs:** `S5.1`, `S5.2`
- **Dependencies:** `T2`
- **Route:** `worker`
- **Risk Tier:** `high (cost control)`
- **Target Modules / Files:** `src/rag_system/generation/anthropic_transport.py`, `tests/unit/test_anthropic_transport.py`, `tests/unit/test_run_budget.py`
- **Acceptance Criteria:**
  - [ ] RED: the scenario of `A2` exceeds the cap; tests fail for billed, possibly billed, not billed, retried, and interrupted calls, for a lock timeout at settlement, and for a failed removal of an unbilled reservation.
  - [ ] GREEN: they pass, and the existing assertions of the client and transport tests do not change.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T4`: Visible and releasable reservations
- **Covers Spec IDs:** `S5.4`
- **Dependencies:** `T3`
- **Route:** `worker`
- **Risk Tier:** `high (cost control)`
- **Target Modules / Files:** `src/rag_system/resilience/reservations.py`, `src/rag_system/resilience/cost_guard.py`, `src/rag_system/cli/main.py`, `src/rag_system/cli/stats.py`, `tests/unit/test_budget_command.py`, `tests/unit/test_stats_command.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for the totals, the one-hour limit, and the ledger entries of a release.
  - [ ] GREEN: they pass, and a release never lowers the possible spend.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T5`: Extract the query pipeline without behavior changes
- **Covers Spec IDs:** `S4.2`
- **Dependencies:** `T3`
- **Route:** `worker`
- **Risk Tier:** `high (RBAC, cost control)`
- **Target Modules / Files:** `src/rag_system/application/__init__.py`, `src/rag_system/application/query.py`, `src/rag_system/application/factories.py`, `src/rag_system/domain/errors.py`, `src/rag_system/security/guardrails.py`, `src/rag_system/cli/main.py`, `tests/unit/test_query_pipeline.py`
- **Acceptance Criteria:**
  - [ ] RED: pipeline tests fail for the order of the checks, a lazy model, shared resources, the trace, both question limits, and a lone surrogate.
  - [ ] GREEN: they pass, and the tests of `rag ask` pass with unchanged assertions. `cli/main.py` injects its factories and `answer_question`, so that the patches of those tests still work.
- **Verification Command:** `make lint && make fmt && make test && make test-diff && make e2e`
- **Status:** `[ ] pending`

### `T6`: API key store and commands
- **Covers Spec IDs:** `S2.1`, `S2.2`, `S2.4`
- **Dependencies:** `T1`
- **Route:** `worker`
- **Risk Tier:** `high (security/**, credentials)`
- **Target Modules / Files:** `src/rag_system/security/api_keys.py`, `src/rag_system/domain/errors.py`, `src/rag_system/cli/api_key.py`, `src/rag_system/cli/main.py`, `tests/unit/test_api_keys.py`, `tests/unit/test_api_key_command.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for the format, the digest, the mode, concurrent writes, revocation, a repeated ID, and each damaged file, which no command rewrites.
  - [ ] GREEN: they pass, and no output or log holds a stored key.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T7`: Application shell: errors, request ID, body limit, and logs
- **Covers Spec IDs:** `S1.2`, `S8.1`, `S8.3`, `S8.4`, `S8.5`
- **Dependencies:** `T1`
- **Route:** `worker`
- **Risk Tier:** `high (api/**, observability/**, PII)`
- **Target Modules / Files:** `src/rag_system/api/__init__.py`, `tests/unit/api/__init__.py`, `src/rag_system/api/app.py`, `src/rag_system/api/errors.py`, `src/rag_system/api/middleware.py`, `src/rag_system/observability/telemetry.py`, `tests/unit/api/test_errors.py`, `tests/unit/api/test_middleware.py`, `tests/unit/test_telemetry.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for each error source, a false `Content-Length`, the marker search with an unknown path and method, and mixed request IDs.
  - [ ] GREEN: they pass, and no answer has the submitted values.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T8`: Authentication, authorization, and rate limits
- **Covers Spec IDs:** `S2.3`, `S2.4`, `S3.1`, `S3.2`, `S8.2`
- **Dependencies:** `T6`, `T7`
- **Route:** `worker`
- **Risk Tier:** `high (authentication, api/**)`
- **Target Modules / Files:** `src/rag_system/api/auth.py`, `src/rag_system/api/app.py`, `src/rag_system/security/guardrails.py`, `tests/unit/api/test_auth.py`, `tests/unit/api/test_rate_limit.py`, `tests/unit/test_rate_limiter.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for each invalid credential, an invalid body without a key, the route matrix, and the limits.
  - [ ] GREEN: they pass with the routes registered so far and a test route for each rule. The matrix test fails for a route without an entry, and each later task adds its own routes to it.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T9`: `POST /v1/query`
- **Covers Spec IDs:** `S3.2`, `S4.1`, `S4.3`, `S4.4`
- **Dependencies:** `T5`, `T8`, `T11`
- **Route:** `worker`
- **Risk Tier:** `high (api/**, RBAC, cost control)`
- **Target Modules / Files:** `src/rag_system/api/schemas.py`, `src/rag_system/api/routes/__init__.py`, `src/rag_system/api/routes/query.py`, `src/rag_system/api/app.py`, `src/rag_system/resilience/policies.py`, `src/rag_system/retrieval/reranker.py`, `tests/unit/api/test_auth.py`, `tests/unit/api/test_query.py`, `tests/unit/test_policies.py`, `tests/unit/test_reranker.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for the contract, each error code, a full service, a disconnected client, concurrent reranking, and a failed trace.
  - [ ] GREEN: they pass, and every slot is released.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T10`: Ingestion routes
- **Covers Spec IDs:** `S6.1`, `S6.2`, `S6.3`
- **Dependencies:** `T9`
- **Route:** `worker`
- **Risk Tier:** `high (api/**, RBAC)`
- **Target Modules / Files:** `src/rag_system/api/routes/ingest.py`, `src/rag_system/application/ingestion.py`, `src/rag_system/application/query.py`, `src/rag_system/cli/main.py`, `src/rag_system/api/app.py`, `src/rag_system/api/schemas.py`, `tests/unit/api/test_auth.py`, `tests/unit/api/test_ingest.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for a second call, each state, an overlapping query, and the shutdown.
  - [ ] GREEN: they pass, and `rag ingest` does not change.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T11`: Store reads: pages, filters, and runs
- **Covers Spec IDs:** `S4.4`, `S7.2`, `S7.3`, `S7.4`
- **Dependencies:** `T1`
- **Route:** `worker`
- **Risk Tier:** `high (observability/**)`
- **Target Modules / Files:** `src/rag_system/observability/store.py`, `src/rag_system/evaluation/comparison.py`, `tests/unit/test_store_pages.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for rows added between pages, each filter, a missing store, 8 parallel first writes, and a schema that is committed in the middle of the ownership check.
  - [ ] GREEN: they pass, and the schema version is still `1`.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T12`: Metrics, evaluation, and trace routes
- **Covers Spec IDs:** `S7.1`, `S7.2`, `S7.3`, `S7.4`
- **Dependencies:** `T4`, `T9`, `T11`
- **Route:** `worker`
- **Risk Tier:** `high (api/**)`
- **Target Modules / Files:** `src/rag_system/api/routes/operations.py`, `src/rag_system/api/schemas.py`, `src/rag_system/application/stats.py`, `src/rag_system/evaluation/report_files.py`, `src/rag_system/cli/stats.py`, `src/rag_system/api/app.py`, `tests/unit/api/test_auth.py`, `tests/unit/api/test_operations.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for equality with `rag stats --json`, an unfinished run, an unknown run, and an invalid cursor.
  - [ ] GREEN: they pass.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T13`: Health, readiness, and `rag serve`
- **Covers Spec IDs:** `S1.3`, `S6.3`, `S8.4`, `S9.1`
- **Dependencies:** `T9`, `T10`, `T12`
- **Route:** `worker`
- **Risk Tier:** `high (api/**)`
- **Target Modules / Files:** `src/rag_system/api/routes/health.py`, `src/rag_system/cli/serve.py`, `src/rag_system/cli/main.py`, `src/rag_system/resilience/reservations.py`, `src/rag_system/resilience/cost_guard.py`, `tests/unit/test_reservations.py`, `src/rag_system/api/app.py`, `tests/unit/api/test_auth.py`, `tests/serve_launcher.py`, `tests/unit/api/test_health.py`, `tests/unit/test_serve_command.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for each check, each exit code, each damaged key file, an unusable reservation store, a used port, the Uvicorn options, the marker search on the output of a real process, and both signals with a blocked query and a blocked ingestion, where the exit code is `0` within the limit and the reservation stays.
  - [ ] GREEN: they pass.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T14`: OpenAPI contract
- **Covers Spec IDs:** `S9.2`
- **Dependencies:** `T13`
- **Route:** `worker`
- **Risk Tier:** `high (public API contract)`
- **Target Modules / Files:** `docs/openapi.json`, `src/rag_system/api/**`, `tests/contract/test_openapi.py`
- **Acceptance Criteria:**
  - [ ] RED: the contract test fails without the committed schema.
  - [ ] GREEN: the schema matches, and Schemathesis finds no failure.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T15`: End-to-end tests and performance
- **Covers Spec IDs:** `S3.3`, `S4.2`, `S9.3`
- **Dependencies:** `T14`
- **Route:** `worker`
- **Risk Tier:** `high (RBAC)`
- **Target Modules / Files:** `tests/integration/test_api_e2e.py`, `tests/serve_launcher.py`, `tests/integration/conftest.py`
- **Acceptance Criteria:**
  - [ ] RED: the tests fail before the service fixture exists. The shared fixture sets `RAG_API__KEYS_PATH` to a temporary path.
  - [ ] GREEN: they pass with the real corpus and `0` unauthorized chunks; `handoff.md` records the measured targets of section 4.
- **Verification Command:** `make lint && make fmt && make test && make test-diff && make scan && make e2e`
- **Status:** `[ ] pending`

### `T16`: Documentation
- **Covers Spec IDs:** `S9.2`
- **Dependencies:** `T15`
- **Route:** `worker`
- **Risk Tier:** `low`
- **Target Modules / Files:** `README.md`, `GLOSSARY.md`, `docs/ARCHITECTURE.md`
- **Acceptance Criteria:**
  - [ ] RED: N/A: documentation.
  - [ ] GREEN: `README.md` covers keys, routes, and limits; `docs/ARCHITECTURE.md` (Spanish) matches the result.
- **Verification Command:** `make test`
- **Status:** `[ ] pending`

### `T17`: Live check and closure (human gate)
- **Covers Spec IDs:** `S9.4`
- **Dependencies:** T16 and a passing audit of `T1` to `T16`
- **Route:** `human-only`
- **Risk Tier:** `high (paid calls)`
- **Target Modules / Files:** `specs/07-api-service/handoff.md`, `docs/adr/0007-rest-api-keys-and-budget-reservations.md`
- **Acceptance Criteria:**
  - [ ] RED: N/A: manual check after human approval of `$0.05`.
  - [ ] GREEN: the evidence is in `handoff.md`, and `ADR-0007` is `Accepted`.
- **Verification Command:** `uv run --no-sync rag budget`
- **Status:** `[ ] pending`
