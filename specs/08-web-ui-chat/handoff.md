# Handoff Log: `08-web-ui-chat`

- **Spec:** `specs/08-web-ui-chat/spec.md`
- **Tasks:** `specs/08-web-ui-chat/tasks.md`
- **Current Phase:** `Complete`
- **Author Agent:** `claude`
- **Created:** `2027-01-02`

---

## 1. Handoff Status

- **Spec Status:** `Approved`
- **Completed Tasks:** `T1`, `T2`, `T3`, `T4`, `T5`, `T6`, `T7`, `T8`, `T9`, `T10`, `T11`
- **Pending Tasks:** none

---

## 2. Spec-Challenge & Review Notes

- **Author evidence (2027-01-02, `$0` spent), from a prototype outside the repository:**
  - `npm i --ignore-scripts` of the toolchain of `A6`, `tsc --noEmit && vite build`, and a component test with Vitest passed. `npm audit`: 0 vulnerabilities.
  - The build has an external script and an external stylesheet, without inline code. JavaScript: 218 kB, 68 kB with gzip.
  - `openapi-typescript` 7.13.0 printed a deprecation warning and failed with `TypeError` under TypeScript 7.1.2.
  - Vitest exits with an error below the configured line coverage.
  - Playwright 1.66.1 needs Chromium revision 1260. This machine has revision 1255, so the browser must be downloaded before `T9`.
  - `actions/setup-node` `v7.2.0` is the commit `8fccf151e3ba8038c300f83b40c8fd1e94f9c5ce`.
- **Round 1 (Claude, 2027-01-02): `READY`** (0 Blocking, 4 Important, 6 Minor). All findings accepted and fixed in the spec and the tasks:
  - Important: one conversation owns its draft, date, pending state, error, and countdown, and only the active one is announced; every way to send is blocked during a countdown, and the billing notice is only for a question; the types come from constants that exist at run time; the performance limits have a criterion and a command that fails.
  - Minor: the main flow and the markers of the browser tests, edge cases of Markdown, missing targets in `T1`, criteria without an oracle, the Node version, and `make e2e` in `T2` and `T3`.
  - The reviewer could not run commands, so the author evidence above covers the versions; `T3` and `T4` confirm them again.
- **Round 2 (Claude, 2027-01-02): `READY`** (0 Blocking, 3 Important, 5 Minor). All findings accepted and fixed in the spec and the tasks:
  - Important: the billing notice also covers `ledger_unavailable` (confirmed in `anthropic_transport.py`: the cost is recorded after the answer); `T3` locks Playwright for `T4`; `T7` and `T8` test the hostile citations and the language of an answer.
  - Minor: the `503` of `/ready`, a fixed table of content types, the Node version, the approval of the browser download, and the countdown of the key form.
  - New evidence: with `engine-strict=true`, `npm ci` exits `0` with an accepted Node version and `1` (`EBADENGINE`) with a rejected one. The prototype with `react-markdown` 10.1.0 has 103 kB of JavaScript with gzip.
- **Round 3 (Claude, 2027-01-02): `READY`** (0 Blocking, 2 Important, 6 Minor). All findings accepted and fixed in the spec and the tasks:
  - Important: the DOM tests of role isolation and the live region move to `T7`, and `T6` to `T8` list every file that they change.
  - Minor: no conversation appears by itself after a removal, late answers are matched by key and not by role, invalid keys, unreadable assets, visible line breaks, nested schemas, and performance checks that cannot pass without data.
- **Round 4 (Claude, 2027-01-02): `READY`** (0 Blocking, 1 Important, 4 Minor). Fixed after the round, so the receipt does not cover these edits: `ignore-scripts` in `web/.npmrc` and a contract test for the npm rules, a limit of 10 seconds for `/ready`, and the targets and risk of `T6` to `T8`. The last finding asks for no change.
- **Round 5 (Claude, 2027-01-02): `READY`** (0 Blocking, 0 Important, 3 Minor), on the current text. The spec did not change after it. Notes that the builders must follow:
  - `T3`: the minimum of 90% of the lines applies to each file (`coverage.thresholds.perFile`), with a contract test for it.
  - `T3`: the size check fails if `web/dist` is missing or has no `.js` file, with a test for both.
  - `T6`: the key form cannot be submitted while its request is pending, with a test for a double submit.
- **Human approval (2027-01-02):** the spec is approved and local commits are authorized; a push is not.
- **Human instruction (2027-01-02):** Claude does the challenge, the build, and the audit. The author is also Claude, so the Tier 3 audit needs `ai-workflow review confirm` by the human.

### Build log

- **`T1`:** `make lint`, `make fmt`, `make test-diff` (2143 passed, 100% of the changed lines), and `make e2e` (40 passed). `make test-diff` runs the same tests as `make test`. The diff of `docs/openapi.json` only adds fields and the route, and changes the version.
- **`T2`:** lint, format, 2062 unit tests, 113 contract tests (the two parts of `make test`, run in parallel), and `make e2e` (40 passed). On a copy, the tests failed without the check of linked files, without the one of a linked `assets/`, without the list of extensions, and without the headers.
- **`T3`:** all targets pass with the page that only has a title: 2062 unit, 124 contract, and 4 web tests, `make scan`, `make build` (67.6 kB of JavaScript with gzip), and `make e2e` (40 passed). `npm ci` with Node 24.15.0 fails with `EBADENGINE`. Biome reports a planted `any`. Its configuration moved to `web/biome.json`, because it only covers that project.
- **`T4`:** the 6 new checks failed before the change, and the 31 tests of the workflow pass after it. The commit of `actions/setup-node` is the one of its tag `v7.2.0` (GitHub API). The workflow has not run on GitHub, because a push is not authorized.
- **`T5`:** lint, format, and 77 web tests, with 100% of the lines. The comparison with the contract finds 8 kinds of planted changes. From here to `T8` only `web/src` changes, so the Python checks run again in `T9`.
- **`T6`:** lint, format, and 113 web tests, with 100% of the lines.
- **`T7`:** lint, format, and 160 web tests, with 100% of the lines. Tests and code were written together, so 9 mutations on copies replace the failing run, and the tests caught each one: raw HTML, the breaks between blocks, the `lang`, IME, one conversation for all the keys, a late answer, a pending question, the countdown, and the billing notice.
- **`T8`:** lint, format, 170 web tests with 100% of the lines, the contract tests, and the build (110.8 kB of JavaScript with gzip). The tests caught 7 mutations on copies: a modal panel in every width, `Escape`, the focus, two requests at the same time, a hidden page, the interval, and another source. jsdom has no `showModal`, so `T9` checks the modal in a browser.
- **`T9`:** all targets pass with the locked Chromium (revision 1260, download approved by the human): 2062 unit, 130 contract, 170 web, and 41 end-to-end tests, `make scan`, and `make build`. The last one runs 23 browser tests. In the main flow LCP is 148 ms, CLS is 0.0003, and the longest interaction is 24 ms; the JavaScript is 110.8 kB with gzip. axe finds 0 violations in 4 states, 3 widths, and 2 color schemes. The keyboard test found a missing outline in the calendar button of the date field, now fixed. An injected inline script is reported as a violation, and a 300 ms handler is rejected. Without the browser, the target fails with the install command.
- **`T10`:** the documentation tests pass. `README.md`, `GLOSSARY.md`, `THIRD_PARTY_NOTICES.md`, and `docs/ARCHITECTURE.md` describe the result.
- **Audit round 1 (`PASS`):** its four NonBlocking findings are fixed. An ordered list keeps its first number, `Enter` with the key code 229 does not send, `README.md` names the coverage of `web/src`, and the output of `make test-diff`, `make scan`, and `make e2e` goes to the next round as evidence. The three new test cases failed before the fixes.
- **Audit round 2 (`PASS`):** its two NonBlocking findings are fixed. `Enter` uses the validation of the form, so an incomplete date stops the question instead of being left out of a paid call, and a `503` of `/ready` is never ready. Both new tests failed before the fixes, the first one in the browser.
- **Audit round 3 (`PASS`):** its NonBlocking finding is fixed. The countdown reads the clock once, so its timer cannot stop before the end. The new test failed before the fix.
- **`T11`:** the live check below, and the approval of the visual design by the human (2027-01-02).
- **Audit round 4 (`PASS`, confirmed by the human):** its NonBlocking finding is fixed. A test checks the security headers of a `500`.

### Live check (`S7.5`, 2027-01-02)

The human approved at most `$0.05`. `rag serve` ran with the real key, the real index, the real build, and `RAG_BUDGET__MAX_BUDGET_USD=2.284825` (the spend plus `0.05`). The human asked in the browser with a temporary `viewer` key. That key and a `sales` key were revoked at the end.

| Question | Language | Result | Retrieval | Generation | Cost |
| :--- | :--- | :--- | :--- | :--- | :--- |
| Price of the basic Carllm plan | Spanish | 3 citations | 248 ms | 3,329 ms | `$0.0005786` |
| Products of Insurellm | English | Abstained: the model cited nothing | 269 ms | 3,752 ms | `$0.0005490` |
| Salary of an employee, which the role cannot read | Spanish | Abstained, without a paid call | 196 ms | - | `$0` |
| Products of Insurellm, repeated by the human | English | 5 citations | 163 ms | 5,215 ms | `$0.0007420` |

- **Cost:** `$0.0018696` in 3 calls. Spend after it: `$2.236695` of `$5.00`, without reservations. The process exited `0` after `SIGTERM`.
- **Markdown:** the human saw no loose symbols in the answers, so nothing outside the list of `S4.4` was visible.
- **Visual design:** approved by the human.
- **For a later change:** the same question, with the same number of input tokens, was a false abstention once. The interface shows it like any other abstention, so a person does not know that a retry can help. A hint must not reveal that restricted content exists.

---

## 3. Delegation Sessions

| Task | Agent | Model | Session ID | Worktree | Updated |
| :--- | :--- | :--- | :--- | :--- | :--- |
| challenge-r1 | claude | sonnet | 66802164-da69-4dc8-9584-b64e9d75c49a | - | 2027-01-02 |
| challenge-r2 | claude | sonnet | 565543e3-7afb-4ff4-a133-dbef7a7dfb90 | - | 2027-01-02 |
| challenge-r3 | claude | sonnet | f935ddbb-36b0-4b50-91f7-bc5df7a76b72 | - | 2027-01-02 |
| challenge-r4 | claude | sonnet | 6370ef4a-e7fe-45e9-a32a-8f500c13a7ab | - | 2027-01-02 |
| challenge-r5 | claude | sonnet | a5d1f821-8d9c-4c59-9f4b-1837c9da32e5 | - | 2027-01-02 |
| audit-r1-devops | claude | opus | e85667c0-ca8b-40c9-8489-714bfd2505ae | - | 2027-01-02 |
| audit-r1 | claude | opus | 8abfab18-a38e-4312-a22c-51685cf08561 | - | 2027-01-02 |
| audit-r2-devops | claude | opus | 11086c13-1a8c-4343-8aaa-0467693b8491 | - | 2027-01-02 |
| audit-r2 | claude | opus | 8893c34d-2a3d-431f-9e88-2d15567deaf4 | - | 2027-01-02 |
| audit-r3-devops | claude | opus | 67d667d4-97e5-4e3f-abb4-647827c0269c | - | 2027-01-02 |
| audit-r3 | claude | opus | 38ff6861-f69d-4dcd-af45-77843f477a11 | - | 2027-01-02 |
| audit-r4-devops | claude | opus | ed88445a-b839-41ea-af2a-3ea4638ea260 | - | 2027-01-02 |
| audit-r4 | claude | opus | 817916ce-1798-4a17-9daf-65f072e62f4d | - | 2027-01-02 |
| audit-r5-devops | claude | opus | 19996206-7d1a-4c3d-a4bf-95067f222305 | - | 2027-01-02 |
| audit-r5 | claude | opus | e027014d-219f-4410-bf70-e3d8b1d1c903 | - | 2027-01-02 |

---

## 4. Prompt Versions

| Task | Prompt ID@Version | Builder Model | Verifier Model | RDD Receipt | Findings |
| :--- | :--- | :--- | :--- | :--- | :--- |
| challenge-r1 | architect/spec-challenge@v4 | - | sonnet | - | READY |
| challenge-r2 | architect/spec-challenge@v4 | - | sonnet | - | READY |
| challenge-r3 | architect/spec-challenge@v4 | - | sonnet | - | READY |
| challenge-r4 | architect/spec-challenge@v4 | - | sonnet | - | READY |
| challenge-r5 | architect/spec-challenge@v4 | - | sonnet | - | READY |
| audit-r1-devops | reviewer/devops-container-review@v2 | - | opus | - | PASS |
| audit-r1 | reviewer/adversarial-diff-review@v7 | - | opus | - | PASS |
| audit-r2-devops | reviewer/devops-container-review@v2 | - | opus | - | PASS |
| audit-r2 | reviewer/adversarial-diff-review@v7 | - | opus | - | PASS |
| audit-r3-devops | reviewer/devops-container-review@v2 | - | opus | - | PASS |
| audit-r3 | reviewer/adversarial-diff-review@v7 | - | opus | - | PASS |
| audit-r4-devops | reviewer/devops-container-review@v2 | - | opus | - | PASS |
| audit-r4 | reviewer/adversarial-diff-review@v7 | - | opus | - | PASS |
| audit-r5-devops | reviewer/devops-container-review@v2 | - | opus | - | PASS |
| audit-r5 | reviewer/adversarial-diff-review@v7 | - | opus | - | PASS |

---

## 5. Durable Decisions & Rationale

| Date | Actor | Decision | Rationale / Tradeoff | Ref |
| :--- | :--- | :--- | :--- | :--- |
| `2027-01-02` | `-` | `-` | `-` | `-` |
