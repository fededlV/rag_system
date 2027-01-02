# Implementation Tasks: `08-web-ui-chat`

- **Spec Reference:** `specs/08-web-ui-chat/spec.md` (`Status` must be `Approved` before execution)
- **Delivery Strategy:** Bottom-up TDD (`Red -> Green -> Refactor`), reviewable vertical slices (`<= 400` authored changed lines per commit; `web/package-lock.json` and `docs/openapi.json` do not count). A task that would exceed the limit is split into `a` and `b` commits. `T1` to `T10` make no request to Anthropic.

---

## Task Breakdown

### `T1`: `GET /v1/me` and the access level of citations
- **Covers Spec IDs:** `S1.1`, `S1.2`, `S1.3`
- **Dependencies:** `None`
- **Route:** `worker`
- **Risk Tier:** `high (api/**, ingestion/metadata.py, public API contract)`
- **Target Modules / Files:** `src/rag_system/ingestion/metadata.py`, `src/rag_system/api/auth.py`, `src/rag_system/api/middleware.py`, `src/rag_system/api/app.py`, `src/rag_system/api/schemas.py`, `src/rag_system/api/routes/me.py`, `src/rag_system/api/routes/query.py`, `docs/openapi.json`, `tests/unit/test_metadata.py`, `tests/unit/api/test_auth.py`, `tests/unit/api/test_me.py`, `tests/unit/api/test_query.py`, `tests/contract/test_openapi.py`, `tests/integration/test_api_e2e.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for each role, a missing key, a query parameter, the rate limit, each folder, an unknown folder in the ingestion and in an answer, and an answer cached without a level.
  - [ ] GREEN: they pass, and the diff of `docs/openapi.json` has only additions and the version.
- **Verification Command:** `make lint && make fmt && make test && make test-diff && make e2e`
- **Status:** `[ ] pending`

### `T2`: Security headers and static files
- **Covers Spec IDs:** `S2.1`, `S2.2`, `S2.3`, `S2.4`, `S2.5`
- **Dependencies:** `T1`
- **Route:** `worker`
- **Risk Tier:** `high (api/**, shared configuration schema)`
- **Target Modules / Files:** `configs/settings.yaml`, `.env.example`, `src/rag_system/config.py`, `src/rag_system/api/app.py`, `src/rag_system/api/middleware.py`, `src/rag_system/api/routes/web.py`, `tests/unit/conftest.py`, `tests/unit/test_config.py`, `tests/unit/api/test_web.py`, `tests/unit/api/test_auth.py`, `tests/unit/api/test_middleware.py`, `tests/unit/test_serve_command.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for the setting, both routes, a symbolic link, an encoded `../`, another extension, a file added later, a missing build, a missing or linked `assets/`, an unreadable file, each content type, the headers of successes and errors, and the logged route.
  - [ ] GREEN: they pass with temporary builds, without Node.
- **Verification Command:** `make lint && make fmt && make test && make test-diff && make e2e`
- **Status:** `[ ] pending`

### `T3`: Web project and make targets
- **Covers Spec IDs:** `S7.1`, `S7.4`
- **Dependencies:** `T2`
- **Route:** `worker`
- **Risk Tier:** `high (build and scan scripts)`
- **Target Modules / Files:** `web/package.json`, `web/package-lock.json`, `web/.nvmrc`, `web/.npmrc`, `web/scripts/check-bundle.mjs`, `web/src/assets/icon.svg`, `web/tsconfig.json`, `web/vite.config.ts`, `web/index.html`, `web/src/main.tsx`, `web/src/app.tsx`, `web/src/app.test.tsx`, `web/src/index.css`, `web/src/test-setup.ts`, `biome.json`, `.gitignore`, `Makefile`, `scripts/scan.sh`, `tests/contract/conftest.py`, `tests/contract/test_make_targets.py`, `tests/contract/test_scan.py`, `tests/contract/test_test_diff.py`
- **Acceptance Criteria:**
  - [ ] RED: contract tests with a stub of `npm` fail for each added step and for its failure, and the size check fails for a build over the limit.
  - [ ] GREEN: they pass, and the real targets pass with a page that only has a title. The versions of `A6`, `react-markdown`, Playwright, and its axe package are in the lock file. A contract test checks the rules of `S7.1` for `package.json` and `.npmrc`; the size check is a command of `make build` and not a `postbuild` script, and `handoff.md` records one rejected run with another Node version.
- **Verification Command:** `make setup && make lint && make fmt && make test && make test-diff && make scan && make build && make e2e`
- **Status:** `[ ] pending`

### `T4`: Continuous integration
- **Covers Spec IDs:** `S7.2`
- **Dependencies:** `T3`
- **Route:** `worker`
- **Risk Tier:** `high (.github/workflows/**)`
- **Target Modules / Files:** `.github/workflows/ci.yml`, `tests/contract/test_ci_workflow.py`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for the pinned action, the Node version, the order of the steps, and the browser only in `e2e`.
  - [ ] GREEN: they pass, and the browser comes from the locked package of `T3`. `T3` and `T4` go in the same pull request. The commit of the action is checked against its tag. The workflow runs on GitHub only after the human authorizes a push.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T5`: API client, contract test, and text catalogs
- **Covers Spec IDs:** `S5.2`, `S5.3`, `S5.4`
- **Dependencies:** `T3`
- **Route:** `worker`
- **Risk Tier:** `high (credentials)`
- **Target Modules / Files:** `web/src/api/client.ts`, `web/src/api/types.ts`, `web/src/api/client.test.ts`, `web/src/api/contract.test.ts`, `web/src/i18n/messages.ts`, `web/src/i18n/language.tsx`, `web/src/i18n/language.test.tsx`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for each code, an unknown code, a body that is not JSON, a body with a missing field, a `503` of `/ready`, a network failure, `Retry-After`, and changed copies of the contract, one of them in a nested schema.
  - [ ] GREEN: they pass, and the client sends nothing but the contract.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T6`: Key store, role selector, and conversations
- **Covers Spec IDs:** `S3.1`, `S3.2`, `S3.3`, `S3.4`, `S5.2`
- **Dependencies:** `T5`
- **Route:** `worker`
- **Risk Tier:** `high (credentials, RBAC, PII)`
- **Target Modules / Files:** `web/src/i18n/messages.ts`, `web/src/state/session.ts`, `web/src/state/session.test.ts`, `web/src/components/problem.tsx`, `web/src/components/problem.test.tsx`, `web/src/components/key-form.tsx`, `web/src/components/key-form.test.tsx`, `web/src/components/role-selector.tsx`, `web/src/components/role-selector.test.tsx`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for each answer of `/v1/me`, its countdown, a repeated role, a blank or non-ASCII key, a late answer after a switch, after a removal, and after another key of the same role, the draft of each conversation, no active key after a removal, a `401`, and empty browser storage.
  - [ ] GREEN: they pass, and no component shows a key.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T7`: Chat and safe answers
- **Covers Spec IDs:** `S3.3`, `S3.4`, `S4.1`, `S4.2`, `S4.4`, `S5.2`, `S5.3`, `S6.1`
- **Dependencies:** `T6`
- **Route:** `worker`
- **Risk Tier:** `high (untrusted content, cost control)`
- **Target Modules / Files:** `web/package.json`, `web/package-lock.json`, `web/src/i18n/messages.ts`, `web/src/app.tsx`, `web/src/app.test.tsx`, `web/src/components/chat.tsx`, `web/src/components/chat.test.tsx`, `web/src/components/answer.tsx`, `web/src/components/answer.test.tsx`, `web/src/state/session.ts`, `web/src/state/session.test.ts`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for the live region, a late answer or a draft of another role in any node, a double submit, IME, the date, each badge, `null` values, HTML, links, images, the forbidden calls in the source, the countdown with the button and with `Enter`, the billing notice of each failure with `ledger_unavailable`, the `lang` of an answer, a change of language that keeps the conversation, and a repeated request after a failure.
  - [ ] GREEN: they pass, and one action sends at most one question.
- **Verification Command:** `make lint && make fmt && make test && make test-diff`
- **Status:** `[ ] pending`

### `T8`: Evidence panel, service status, and layout
- **Covers Spec IDs:** `S4.3`, `S4.4`, `S5.1`, `S6.1`, `S6.2`
- **Dependencies:** `T7`
- **Route:** `worker`
- **Risk Tier:** `high (PII and compensation data, untrusted content)`
- **Target Modules / Files:** `web/src/i18n/messages.ts`, `web/src/app.tsx`, `web/src/app.test.tsx`, `web/src/index.css`, `web/src/components/evidence-panel.tsx`, `web/src/components/evidence-panel.test.tsx`, `web/src/components/service-status.tsx`, `web/src/components/service-status.test.tsx`, `web/src/components/chat.tsx`, `web/src/components/answer.tsx`, `web/src/components/answer.test.tsx`
- **Acceptance Criteria:**
  - [ ] RED: tests fail for the content of the panel, HTML and Markdown in `section` and `cited_text`, the focus, `Escape`, a switched key, the three states, a request without an answer, the interval, and a hidden page.
  - [ ] GREEN: they pass.
- **Verification Command:** `make lint && make fmt && make test && make test-diff && make build`
- **Status:** `[ ] pending`

### `T9`: Browser tests
- **Covers Spec IDs:** `S2.4`, `S3.2`, `S3.3`, `S4.4`, `S6.1`, `S6.2`, `S7.3`, `S7.4`
- **Dependencies:** `T4`, `T8`
- **Route:** `worker`
- **Risk Tier:** `high (RBAC, PII)`
- **Target Modules / Files:** `web/playwright.config.ts`, `web/e2e/**`, `web/package.json`, `web/package-lock.json`, `web/src/**`, `Makefile`, `tests/fake_anthropic.py`, `tests/integration/conftest.py`, `tests/integration/test_web_e2e.py`, `tests/contract/test_make_targets.py`
- **Acceptance Criteria:**
  - [ ] RED: after the human approves the download of the browser with `npx playwright install chromium` in `web/`, the browser tests fail before the fixture exists, and a probe with an inline script proves that a CSP violation fails them.
  - [ ] GREEN: they pass with the real build, and `handoff.md` records the targets of section 4.
- **Verification Command:** `make lint && make fmt && make test && make test-diff && make scan && make build && make e2e`
- **Status:** `[ ] pending`

### `T10`: Documentation
- **Covers Spec IDs:** `S2.1`, `S3.2`, `S7.1`
- **Dependencies:** `T9`
- **Route:** `worker`
- **Risk Tier:** `low`
- **Target Modules / Files:** `README.md`, `GLOSSARY.md`, `docs/ARCHITECTURE.md`, `THIRD_PARTY_NOTICES.md`
- **Acceptance Criteria:**
  - [ ] RED: N/A: documentation.
  - [ ] GREEN: `README.md` covers the build, the keys, and the limits; `docs/ARCHITECTURE.md` (Spanish) matches the result.
- **Verification Command:** `make test`
- **Status:** `[ ] pending`

### `T11`: Live check and closure (human gate)
- **Covers Spec IDs:** `S7.5`
- **Dependencies:** T10 and a passing audit of `T1` to `T10`
- **Route:** `human-only`
- **Risk Tier:** `high (paid calls)`
- **Target Modules / Files:** `specs/08-web-ui-chat/handoff.md`, `docs/adr/0008-same-origin-web-ui-with-keys-in-memory.md`
- **Acceptance Criteria:**
  - [ ] RED: N/A: manual check after human approval of `$0.05`.
  - [ ] GREEN: the evidence is in `handoff.md`, and `ADR-0008` is `Accepted`.
- **Verification Command:** `uv run --no-sync rag budget`
- **Status:** `[ ] pending`
