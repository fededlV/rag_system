# Implementation Tasks: `06-evaluation-suite`

- **Spec Reference:** `specs/06-evaluation-suite/spec.md` (`Status` must be `Approved` before execution)
- **Delivery Strategy:** Bottom-up TDD (`Red -> Green -> Refactor`), reviewable vertical slices (`<= 400` authored changed lines per commit; `uv.lock` does not count). A task that would exceed the limit is split into `a` and `b` commits. `T1` to `T11` make no request to Anthropic. The adversarial audit covers `T1` to `T11` before `T12`, and a short second audit covers the published results.

---

## Task Breakdown

### `T1`: Settings, price correction, and isolated DeepEval group
- **Covers Spec IDs:** `S1.1`, `S1.3`, `S1.4`
- **Dependencies:** `None`
- **Route:** `worker`
- **Risk Tier:** `high (configs/pricing.yaml, shared configuration schema)`
- **Target Modules / Files:** `pyproject.toml`, `uv.lock`, `configs/settings.yaml`, `configs/pricing.yaml`, `src/rag_system/config.py`, `tests/unit/conftest.py`, `tests/unit/test_config.py`, `tests/unit/test_pricing.py`, `tests/unit/test_project_metadata.py`
- **Acceptance Criteria:**
  - [x] RED: tests fail for each setting and invalid value, the literal prices, the group, the default groups, and the disabled `pytest` plugin.
  - [x] GREEN: they pass, and the wheel metadata has no `deepeval`.
- **Verification Command:** `make lint && make fmt && make test && make test-diff && make scan && make build`
- **Status:** `[x] done`

### `T2`: Extract `AnthropicTransport` without behavior changes
- **Covers Spec IDs:** `S2.1`
- **Dependencies:** `T1`
- **Route:** `worker`
- **Risk Tier:** `high (generation/anthropic_client.py, cost control)`
- **Target Modules / Files:** `src/rag_system/generation/anthropic_transport.py`, `src/rag_system/generation/anthropic_client.py`, `tests/unit/test_anthropic_transport.py`
- **Acceptance Criteria:**
  - [x] RED: transport tests fail for a generic body, its token estimate, and the ledger entry.
  - [x] GREEN: they pass, and the existing client tests pass with unchanged assertions.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[x] done`

### `T3`: Supplied estimates, cache-write prices, call limit, and token count
- **Covers Spec IDs:** `S2.1`, `S2.2`, `S2.4`, `S1.5`
- **Dependencies:** `T2`
- **Route:** `worker`
- **Risk Tier:** `high (cost control)`
- **Target Modules / Files:** `src/rag_system/resilience/cost_guard.py`, `src/rag_system/generation/anthropic_transport.py`, `tests/unit/test_cost_guard.py`, `tests/unit/test_anthropic_transport.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for both price tiers, the estimate after an ambiguous failure, a body without `max_tokens`, and each failure of `count_tokens`.
  - [ ] GREEN: they pass, and earlier estimates do not change.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T4a`: Store: creation, run identity, and content rule
- **Covers Spec IDs:** `S5.1`, `S5.2`, `S5.3`
- **Dependencies:** `T1`
- **Route:** `worker`
- **Risk Tier:** `high (observability/**, PII)`
- **Target Modules / Files:** `src/rag_system/observability/store.py`, `src/rag_system/domain/errors.py`, `tests/unit/test_evaluation_store.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for the file mode, a foreign or corrupt file that must not change, the schema version, and each identity field.
  - [ ] GREEN: they pass, and the marker search finds no text in the database.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T4b`: Store: paid calls, reservation in the transport, run cap, and resume
- **Covers Spec IDs:** `S2.3`, `S5.4`
- **Dependencies:** `T3`, `T4a`
- **Route:** `worker`
- **Risk Tier:** `high (observability/**, cost control)`
- **Target Modules / Files:** `src/rag_system/observability/store.py`, `src/rag_system/evaluation/run_budget.py`, `src/rag_system/generation/anthropic_transport.py`, `tests/unit/test_evaluation_store_resume.py`, `tests/unit/test_run_budget.py`, `tests/unit/test_anthropic_transport.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for a call that was billed, billed as an estimate, not billed, and rejected before sending, a reserved call that survives a crash, the exact run limit, an atomic case, a replaced error, and identity differences.
  - [ ] GREEN: they pass, and no interruption lowers the spend of a run.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T5a`: Traces of `rag ask`
- **Covers Spec IDs:** `S5.5`, `S6.4`, `S8.5`
- **Dependencies:** `T4a`
- **Route:** `worker`
- **Risk Tier:** `high (observability/**, PII)`
- **Target Modules / Files:** `src/rag_system/observability/store.py`, `src/rag_system/observability/telemetry.py`, `src/rag_system/domain/models.py`, `src/rag_system/generation/service.py`, `src/rag_system/cli/main.py`, `tests/unit/test_ask_command.py`, `tests/unit/test_telemetry.py`, `tests/integration/conftest.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for each trace outcome, the new `language` and `retrieved_count` fields of `AnswerResult`, an unwritable store, and the telemetry allowlist.
  - [ ] GREEN: they pass, and the output of `rag ask` does not change.
- **Verification Command:** `make lint && make fmt && make test && make test-diff && make e2e`
- **Status:** `[ ] pending`

### `T5b`: `rag stats`
- **Covers Spec IDs:** `S6.5`
- **Dependencies:** `T5a`
- **Route:** `worker`
- **Risk Tier:** `high (observability/**)`
- **Target Modules / Files:** `src/rag_system/evaluation/operations.py`, `src/rag_system/observability/store.py`, `src/rag_system/cli/stats.py`, `src/rag_system/cli/main.py`, `tests/unit/test_stats_command.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for no traces, a missing or corrupt store, null latencies, `--days`, and hand-calculated percentiles.
  - [ ] GREEN: they pass, and the command creates no file.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T6`: Baseline without retrieval
- **Covers Spec IDs:** `S3.1`, `S3.2`, `S3.3`, `S3.4`, `S1.5`
- **Dependencies:** `T3`, `T5a`
- **Route:** `worker`
- **Risk Tier:** `high (RBAC, untrusted content, cost control)`
- **Target Modules / Files:** `src/rag_system/evaluation/baseline.py`, `src/rag_system/generation/service.py`, `src/rag_system/generation/prompts.py`, `tests/unit/test_baseline.py`, `tests/contract/test_baseline_corpus.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for the exact document set of each role, the identical prefix, the single cache mark, the reference date, and rejected citations.
  - [ ] GREEN: they pass, and the existing service tests pass with unchanged assertions.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T7a`: Judge adapter, schemas, and DeepEval isolation
- **Covers Spec IDs:** `S1.1`, `S1.2`, `S4.1`, `S1.5`
- **Dependencies:** `T3`
- **Route:** `worker`
- **Risk Tier:** `high (cost control, untrusted content, telemetry)`
- **Target Modules / Files:** `src/rag_system/evaluation/judge.py`, `src/rag_system/evaluation/judge_schema.py`, `tests/unit/test_judge.py`, `tests/unit/test_judge_schema.py`, `tests/contract/test_deepeval_isolation.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for the request body, each schema and removed keyword, the lazy import, and any connection attempt.
  - [ ] GREEN: they pass with a fake transport.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T7b`: Metrics and judge failures
- **Covers Spec IDs:** `S4.2`, `S4.3`, `S4.4`, `S4.5`
- **Dependencies:** `T7a`
- **Route:** `worker`
- **Risk Tier:** `high (cost control, untrusted content, telemetry)`
- **Target Modules / Files:** `src/rag_system/evaluation/generation_metrics.py`, `tests/unit/test_generation_metrics.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for the 6, 3, and 1 calls, unsupported claims, abstentions, each judge failure, and empty lists.
  - [ ] GREEN: they pass with a fake transport, and the module gets the DeepEval classes only from `judge.py`.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T8a`: Case selections and permission guard
- **Covers Spec IDs:** `S6.1`, `S6.2`
- **Dependencies:** `T6`
- **Route:** `worker`
- **Risk Tier:** `high (RBAC)`
- **Target Modules / Files:** `src/rag_system/evaluation/selection.py`, `src/rag_system/evaluation/guard.py`, `evals/final_subset.json`, `tests/unit/test_eval_guard.py`, `tests/contract/test_eval_selection.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for the pilot and final cases, and for an unauthorized chunk, document, and gold document.
  - [ ] GREEN: they pass.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T8b`: Evaluation runner with resume
- **Covers Spec IDs:** `S4.3`, `S5.4`, `S6.1`, `S6.3`, `S1.5`
- **Dependencies:** `T4b`, `T7b`, `T8a`
- **Route:** `worker`
- **Risk Tier:** `high (RBAC, cost control)`
- **Target Modules / Files:** `src/rag_system/evaluation/runner.py`, `src/rag_system/generation/service.py`, `tests/unit/test_eval_runner.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for an interruption, a resume without repeated calls, each error that stops or continues a run, and a leak that must stop before any request.
  - [ ] GREEN: they pass with fakes for both systems.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T9`: `rag eval` command
- **Covers Spec IDs:** `S1.3`, `S5.5`, `S6.1`, `S6.2`
- **Dependencies:** `T5b`, `T8b`
- **Route:** `worker`
- **Risk Tier:** `high (cost control)`
- **Target Modules / Files:** `src/rag_system/cli/eval.py`, `src/rag_system/cli/main.py`, `tests/unit/test_eval_command.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for a run without `--confirm-paid`, the order of the checks, each exit code, and the unused response cache, and a resume without the other options.
  - [ ] GREEN: they pass, and no unconfirmed run reaches the transport.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T10a`: Report: comparison rules, aggregates, and thresholds
- **Covers Spec IDs:** `S7.1`, `S7.2`, `S7.4`
- **Dependencies:** `T9`
- **Route:** `worker`
- **Risk Tier:** `medium (published results)`
- **Target Modules / Files:** `src/rag_system/evaluation/report.py`, `tests/unit/test_eval_report.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for each rejected pair of runs, hand-calculated aggregates, incomplete metrics, a better baseline, and each threshold result.
  - [ ] GREEN: they pass.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T10b`: Report: projection, files, and command
- **Covers Spec IDs:** `S7.1`, `S7.3`, `S7.4`
- **Dependencies:** `T10a`
- **Route:** `worker`
- **Risk Tier:** `medium (published results)`
- **Target Modules / Files:** `src/rag_system/evaluation/projection.py`, `src/rag_system/evaluation/report_files.py`, `src/rag_system/cli/eval.py`, `src/rag_system/cli/main.py`, `tests/unit/test_eval_report_command.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for the price tiers, a prompt over the context limit, the exit codes, and files that are not identical.
  - [ ] GREEN: they pass, and two executions produce identical bytes.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T11`: End-to-end test with a fake API and full free verification
- **Covers Spec IDs:** `S5.2`, `S8.1`
- **Dependencies:** `T10b`
- **Route:** `worker`
- **Risk Tier:** `high (RBAC, PII)`
- **Target Modules / Files:** `tests/integration/test_eval_e2e.py`, `README.md`, `GLOSSARY.md`
- **Acceptance Criteria:**
  - [ ] RED: an integration test fails for both systems, a resume, a report, and the marker search in database, reports, and logs.
  - [ ] GREEN: it passes with real Qdrant and a fake API, and the commands are documented.
- **Verification Command:** `make lint && make fmt && make test-diff && make scan && make e2e`
- **Status:** `[ ] pending`

### `T12`: Paid pilot (human gate 1)
- **Covers Spec IDs:** `S8.2`
- **Dependencies:** `T11`
- **Route:** `human-only`
- **Risk Tier:** `high (cost control)`
- **Target Modules / Files:** `specs/06-evaluation-suite/handoff.md`, `docs/ARCHITECTURE.md`
- **Acceptance Criteria:**
  - [ ] GATE: the human approves the pilot after the audit of the code.
  - [ ] DONE: both pilot runs finish within `$0.50`, the measured costs and new projection are recorded, and work stops.
- **Verification Command:** `uv run --no-sync rag budget --json`
- **Status:** `[ ] pending`

### `T13`: Full paid runs and publication (human gate 2)
- **Covers Spec IDs:** `S8.3`, `S8.4`
- **Dependencies:** `T12`
- **Route:** `human-only`
- **Risk Tier:** `high (cost control, published results)`
- **Target Modules / Files:** `evals/reports/**`, `README.md`, `docs/ARCHITECTURE.md`, `docs/adr/0006-evaluation-suite-judge-and-trace-store.md`, `specs/06-evaluation-suite/handoff.md`
- **Acceptance Criteria:**
  - [ ] GATE: the human approves the projected cost, and the frozen commit is recorded.
  - [ ] DONE: the four runs finish once each within `$1.75` for the phase, and the results are published as measured.
- **Verification Command:** `make lint && make fmt && make test && make scan && uv run --no-sync rag budget --json`
- **Status:** `[ ] pending`
