# Handoff Log: `01-golden-dataset`

- **Spec:** `specs/01-golden-dataset/spec.md`
- **Tasks:** `specs/01-golden-dataset/tasks.md`
- **Current Phase:** `Complete`
- **Author Agent:** `antigravity`
- **Created:** `2026-12-22`

---

## 1. Handoff Status

- **Spec Status:** `Approved`
- **Completed Tasks:** `T1`–`T8`
- **Pending Tasks:** `None`

---

## 2. Spec-Challenge & Review Notes

- Tier 3 requires a cross-vendor Spec-Challenge before human approval.
- **Parent evidence, run by the author (2026-12-22):**
  - `git rev-parse HEAD` returned `89c51a20154a6fd352a66a66eee2bec861f40360`, equal to `origin/main`, with a clean tree before this draft.
  - A read-only script over `knowledge-base/` counted 76 files (4, 8, 32, 32), 4 contracts per product, and no file outside Unicode NFC; `grep` found no CR line endings.
  - `grep` for bracketed placeholders found an unfilled start date only in the Apex Reinsurance, Belvedere Insurance, and Greenstone Insurance contracts.
  - The values of `S4.1` were calculated by an independent script that is not part of the repository.
- **Round 1 (gemini): `NOT_READY`, all findings accepted.** `S1` no longer decides whether a `doc_id` exists, and `S2.2` covers symbolic links; groups without `answer` cases are defined (`S4.4`); the sentinel covers every kind of defect and CI output (`S1.4`, `S3`); the review record has a schema (`S5.1`); the wheel is tested; `S3.6` applies to `report`; `T1` and `T4` were split, which renumbered the tasks.
- **Round 2: no verdict yet.** The first attempt aborted because the reviewer requested a denied MCP tool; the second stopped on the Gemini quota (HTTP 429), which resets at about 04:42 UTC on 2026-12-23. The revised draft has not been reviewed.
- **Round 4 (gemini): `READY`, zero findings (2026-12-26).** User approved `01-golden-dataset` on `2026-12-26`.
- **Audit Round 1 (`claude`): `FAIL`, all findings accepted and fixed.** Fixed `S1.2` (track duplicate `id` before model validation; catch `ValueError`/`RecursionError` as malformed JSON), `S2.1` (overlapping quote detection), `S3.7` (named all read employee files in `rep-no-answer-parental-leave`), missing supporting quotes in 3 pairs, and added `check_review_record` + `S5.2` tests.
- **T8 Human Review (2026-12-26):** All 24 pairs presented in 3 batches and explicitly confirmed by `Federico de la Vega`; `evals/dataset.review.yaml` written with SHA-256 `737c7431d44358439167b7fe25d7e52f2dba420af0ef680345ff2ee81b098e74` and `S5.2` contract test enabled.
- **Audit Round 2 (`claude`): `FAIL`, both blocking findings fixed.** Fixed `S1.2` (track `seen_ids` before repeated-key skip) and `S5.2` (catch `(yaml.YAMLError, ValueError)` for unquoted impossible YAML dates), plus expanded `S5.1` variant tests, per-group IR metric assertions, and missing corpus dir test (`bd988e3`).
- **Audit Round 3 (`claude`): `PASS`, receipt current (2026-12-26).** 311 passed (75 new tests in ~0.5s), 99% diff coverage, `make lint`, `make fmt`, `make build`, and `make scan` clean, empty `knowledge-base/` diff. Phase transitioned to `Complete`. Non-blocking notes deferred: repeated top-level `id` key tracking, `Co-Founder` wording in `rep-avery-founder-salary` on next dataset revision, and `README.md` status line update on merge.

---

## 3. Delegation Sessions

| Task | Agent | Model | Session ID | Worktree | Updated |
| :--- | :--- | :--- | :--- | :--- | :--- |
| challenge-r1 | gemini | gemini-4-carbon-high | 9c1486e2-9619-4a3a-ac19-f029c6ddeeff | - | 2026-12-22 |
| challenge-r2 | gemini | gemini-4-carbon-high | 61c1acaa-0c3c-40ef-b0b2-a94d1e9fdf1c | - | 2026-12-22 |
| challenge-r3 | gemini | gemini-4-carbon-high | 6de580a6-d5d6-4b82-b6fe-eaff680de5c0 | - | 2026-12-22 |
| challenge-r4 | gemini | gemini-4-carbon-high | 4d18aab5-14dd-41a3-9259-96c55afdc521 | - | 2026-12-26 |
| audit-r1 | claude | opus | 47cc44a2-125a-4770-8901-8bf2c656789f | - | 2026-12-26 |
| audit-r2 | claude | opus | 5fdc339f-658b-412c-9797-40e55b4aca59 | - | 2026-12-26 |
| audit-r3 | claude | opus | 4f58c40c-254f-4377-a62d-8e36749bc83d | - | 2026-12-26 |

---

## 4. Prompt Versions

| Task | Prompt ID@Version | Builder Model | Verifier Model | RDD Receipt | Findings |
| :--- | :--- | :--- | :--- | :--- | :--- |
| challenge-r1 | architect/spec-challenge@v4 | - | gemini-4-carbon-high | - | NOT_READY |
| challenge-r2 | architect/spec-challenge@v4 | - | gemini-4-carbon-high | - | - |
| challenge-r3 | architect/spec-challenge@v4 | - | gemini-4-carbon-high | - | - |
| challenge-r4 | architect/spec-challenge@v4 | - | gemini-4-carbon-high | - | READY |
| audit-r1 | reviewer/adversarial-diff-review@v6 | - | opus | - | FAIL |
| audit-r2 | reviewer/adversarial-diff-review@v6 | - | opus | - | FAIL |
| audit-r3 | reviewer/adversarial-diff-review@v6 | - | opus | - | PASS |

---

## 5. Durable Decisions & Rationale

| Date | Actor | Decision | Rationale / Tradeoff | Ref |
| :--- | :--- | :--- | :--- | :--- |
| `2026-12-22` | `claude`, proposed | Classify as Tier 3 although no listed path is touched | The dataset certifies RBAC and copies `hr_confidential` passages | Spec header |
| `2026-12-22` | `claude`, proposed | Store verbatim evidence quotes and derive `gold_doc_ids` | Independent of the chunker, checkable against the corpus, and reusable for passage-level metrics | `S1.5`, `S2` |
| `2026-12-22` | `claude`, proposed | Write each question as an ES/EN pair | The language gap then compares the same questions; the cost is fewer distinct questions (24) | `S3.2` |
| `2026-12-22` | `claude`, proposed | Keep the access matrix of the dataset test separate from application code | An RBAC defect cannot hide in its own reference; the cost is one duplicated table | `S3.4` |
| `2026-12-22` | `claude`, proposed | Bind the human review to the SHA-256 of the dataset | Any later change to an expected answer requires a new review | `S5` |
| `2026-12-26` | `Federico de la Vega` | Standard Phase 3 abstention phrasing for `no_answer` | Keep `expected_answer: null` in `evals/dataset.jsonl` per `S1`; use `"There is no content in the Knowledge Base to support an answer to this question. Please consult the appropriate personnel to obtain an accurate response."` (and Spanish equivalent) for runtime abstentions in Phase 3 | `T8`, Phase 3 |
