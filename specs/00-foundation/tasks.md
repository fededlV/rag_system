# Implementation Tasks: `00-foundation`

- **Spec Reference:** `specs/00-foundation/spec.md` (`Status` must be `Approved` before execution)
- **Delivery Strategy:** Bottom-up TDD (`Red -> Green -> Refactor`), reviewable vertical slices (`<= 400` authored changed lines per commit; `uv.lock` is generated and excluded).

---

## Task Breakdown

### `T1`: Package, tooling, and basic Make targets
- **Covers Spec IDs:** `S1.1`, `S1.2`, `S1.3`, `S1.5`, `S1.6`
- **Dependencies:** `None`
- **Route:** `worker`
- **Risk Tier:** `medium`
- **Target Modules / Files:** `pyproject.toml`, `uv.lock`, `.python-version`, `Makefile`, `src/rag_system/__init__.py`, `tests/unit/`, `tests/contract/test_make_targets.py`
- **Acceptance Criteria:**
  - [ ] Every dependency listed in spec `A7` is declared and locked, and the `e2e` pytest marker is registered.
  - [ ] RED: contract tests with injected defects fail against the stub targets.
  - [ ] GREEN: `setup`, `lint`, `fmt`, `fmt-fix`, `test`, `build`, and `release` meet the covered criteria.
- **Verification Command:** `make setup && make lint && make fmt && make test && make build && make release`
- **Status:** `[ ] pending`

### `T2`: Validated settings
- **Covers Spec IDs:** `S2.1`, `S2.3`, `S2.4`
- **Dependencies:** `T1`
- **Route:** `worker`
- **Risk Tier:** `high (credentials and secrets handling)`
- **Target Modules / Files:** `src/rag_system/config.py`, `configs/settings.yaml`, `.env.example`, `tests/unit/test_config.py`
- **Acceptance Criteria:**
  - [ ] RED: precedence, invalid-value, and settings-object secret-masking tests fail. The `rag doctor` part of `S2.3` belongs to `T5`.
  - [ ] GREEN: tests pass; unknown keys and variables are rejected.
- **Verification Command:** `make lint && make test`
- **Status:** `[ ] pending`

### `T3`: JSON logging with allowlisted fields
- **Covers Spec IDs:** `S4`
- **Dependencies:** `T1`
- **Route:** `worker`
- **Risk Tier:** `high (src/rag_system/observability/**)`
- **Target Modules / Files:** `src/rag_system/observability/telemetry.py`, `tests/unit/test_telemetry.py`
- **Acceptance Criteria:**
  - [ ] RED: sentinel-leak tests fail for fields, exceptions, and third-party records.
  - [ ] GREEN: tests pass, including concurrent correlation IDs.
- **Verification Command:** `make lint && make test`
- **Status:** `[ ] pending`

### `T4`: Local Qdrant and e2e target
- **Covers Spec IDs:** `S3`
- **Dependencies:** `T2`
- **Route:** `worker`
- **Risk Tier:** `high (docker-compose*.yml)`
- **Target Modules / Files:** `docker-compose.yml`, `Makefile`, `tests/contract/test_compose.py`, `tests/integration/test_qdrant.py`
- **Acceptance Criteria:**
  - [ ] RED: compose contract and persistence tests fail.
  - [ ] GREEN: `make e2e` passes twice in a row and leaves no test collection behind.
- **Verification Command:** `make lint && make test && make e2e`
- **Status:** `[ ] pending`

### `T5`: `rag doctor`
- **Covers Spec IDs:** `S2.2`, `S2.3`, `S5`
- **Dependencies:** `T2`, `T3`, `T4`
- **Route:** `worker`
- **Risk Tier:** `medium`
- **Target Modules / Files:** `pyproject.toml` (the `rag` entry point), `src/rag_system/cli/main.py`, `Makefile`, `tests/unit/test_doctor.py`, `tests/integration/test_doctor.py`
- **Acceptance Criteria:**
  - [ ] RED: exit-code tests fail for invalid config, a wrong Python version, a leaked API key sentinel, and stopped, not-ready, unresponsive, and outdated servers.
  - [ ] GREEN: tests pass against local fake servers and the real Qdrant.
- **Verification Command:** `make lint && make test && make e2e && make doctor`
- **Status:** `[ ] pending`

### `T6`: Security scan and diff coverage
- **Covers Spec IDs:** `S1.4`, `S6.1`, `S6.2`
- **Dependencies:** `T5`
- **Route:** `worker`
- **Risk Tier:** `medium`
- **Target Modules / Files:** `scripts/scan.sh`, `Makefile`, `tests/contract/test_scan.py`, `tests/contract/test_test_diff.py`
- **Acceptance Criteria:**
  - [ ] RED: scan tests fail for a finding, for a scanner that cannot run, and for a missing read-only mount of the git common directory in a linked worktree; diff tests fail for coverage below `90%`, coverage at or above `90%`, no changed lines, and an unresolvable `DIFF_BASE`.
  - [ ] GREEN: tests pass with stub scanners and temporary git repositories; `make scan` passes with the real scanners.
- **Verification Command:** `make lint && make test && make test-diff && make scan`
- **Status:** `[ ] pending`

### `T7`: CI workflow
- **Covers Spec IDs:** `S6.3`
- **Dependencies:** `T6`
- **Route:** `worker`
- **Risk Tier:** `high (.github/workflows/**)`
- **Target Modules / Files:** `.github/workflows/ci.yml`, `tests/contract/test_ci_workflow.py`
- **Acceptance Criteria:**
  - [ ] RED: the contract test fails on the generated workflow, including its shallow checkout.
  - [ ] GREEN: it passes, and the placeholder jobs are gone.
- **Verification Command:** `make lint && make test`
- **Status:** `[ ] pending`

### `T8`: Project documents and quickstart
- **Covers Spec IDs:** `S7`
- **Dependencies:** `T7`
- **Route:** `worker`
- **Risk Tier:** `medium`
- **Target Modules / Files:** `specs/00-foundation/handoff.md`, `docs/product-brief.md`, `docs/adr/0001-stack.md`, `GLOSSARY.md`, `README.md`, `AGENTS.md`, `tests/contract/test_docs.py`
- **Acceptance Criteria:**
  - [ ] In `AGENTS.md`, only the stub note under `## Commands` changes.
  - [ ] RED: the placeholder test fails.
  - [ ] GREEN: it passes, and the quickstart is executed on a clean clone with its output recorded in `handoff.md`.
- **Verification Command:** `make lint && make test && make doctor`
- **Status:** `[ ] pending`

### `T9`: First CI run
- **Covers Spec IDs:** `S6.4`
- **Dependencies:** `T8`
- **Route:** `human-only`
- **Risk Tier:** `high (external publishing)`
- **Target Modules / Files:** `specs/00-foundation/handoff.md`
- **Acceptance Criteria:**
  - [ ] The user authorizes the push and the pull request, and all jobs of both runs conclude with `success`.
- **Verification Command:** `gh run list --workflow ci.yml --limit 5`
- **Status:** `[ ] pending`
