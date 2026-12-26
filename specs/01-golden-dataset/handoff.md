# Handoff Log: `01-golden-dataset`

- **Spec:** `specs/01-golden-dataset/spec.md`
- **Tasks:** `specs/01-golden-dataset/tasks.md`
- **Current Phase:** `Build`
- **Author Agent:** `claude`
- **Created:** `2026-12-22`

---

## 1. Handoff Status

- **Spec Status:** `Approved`
- **Completed Tasks:** `T1`–`T7`
- **Pending Tasks:** `T8` (`human-only`)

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

---

## 3. Delegation Sessions

| Task | Agent | Model | Session ID | Worktree | Updated |
| :--- | :--- | :--- | :--- | :--- | :--- |
| challenge-r1 | gemini | gemini-4-carbon-high | 9c1486e2-9619-4a3a-ac19-f029c6ddeeff | - | 2026-12-22 |
| challenge-r2 | gemini | gemini-4-carbon-high | 61c1acaa-0c3c-40ef-b0b2-a94d1e9fdf1c | - | 2026-12-22 |
| challenge-r3 | gemini | gemini-4-carbon-high | 6de580a6-d5d6-4b82-b6fe-eaff680de5c0 | - | 2026-12-22 |
| challenge-r4 | gemini | gemini-4-carbon-high | 4d18aab5-14dd-41a3-9259-96c55afdc521 | - | 2026-12-26 |

---

## 4. Prompt Versions

| Task | Prompt ID@Version | Builder Model | Verifier Model | RDD Receipt | Findings |
| :--- | :--- | :--- | :--- | :--- | :--- |
| challenge-r1 | architect/spec-challenge@v4 | - | gemini-4-carbon-high | - | NOT_READY |
| challenge-r2 | architect/spec-challenge@v4 | - | gemini-4-carbon-high | - | - |
| challenge-r3 | architect/spec-challenge@v4 | - | gemini-4-carbon-high | - | - |
| challenge-r4 | architect/spec-challenge@v4 | - | gemini-4-carbon-high | - | READY |

---

## 5. Durable Decisions & Rationale

| Date | Actor | Decision | Rationale / Tradeoff | Ref |
| :--- | :--- | :--- | :--- | :--- |
| `2026-12-22` | `claude`, proposed | Classify as Tier 3 although no listed path is touched | The dataset certifies RBAC and copies `hr_confidential` passages | Spec header |
| `2026-12-22` | `claude`, proposed | Store verbatim evidence quotes and derive `gold_doc_ids` | Independent of the chunker, checkable against the corpus, and reusable for passage-level metrics | `S1.5`, `S2` |
| `2026-12-22` | `claude`, proposed | Write each question as an ES/EN pair | The language gap then compares the same questions; the cost is fewer distinct questions (24) | `S3.2` |
| `2026-12-22` | `claude`, proposed | Keep the access matrix of the dataset test separate from application code | An RBAC defect cannot hide in its own reference; the cost is one duplicated table | `S3.4` |
| `2026-12-22` | `claude`, proposed | Bind the human review to the SHA-256 of the dataset | Any later change to an expected answer requires a new review | `S5` |
