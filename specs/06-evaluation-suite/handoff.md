# Handoff Log: `06-evaluation-suite`

- **Spec:** `specs/06-evaluation-suite/spec.md`
- **Tasks:** `specs/06-evaluation-suite/tasks.md`
- **Current Phase:** `Build`
- **Author Agent:** `claude`
- **Created:** `2026-12-30`

---

## 1. Handoff Status

- **Spec Status:** `Approved`
- **Completed Tasks:** `None`
- **Pending Tasks:** `T1`, `T2`, `T3`, `T4a`, `T4b`, `T5a`, `T5b`, `T6`, `T7a`, `T7b`, `T8a`, `T8b`, `T9`, `T10a`, `T10b`, `T11`, `T12`, `T13`

---

## 2. Spec-Challenge & Review Notes

- **Author evidence (2026-12-30, `$0` spent):**
  - Branch `feat/06-evaluation-suite` starts at `origin/main` (`9838974`), which contains Phase 5 (PR #11).
  - DeepEval 4.3.7 was resolved and installed in a scratch copy, outside the repository. `pip-audit --strict` on all groups: `No known vulnerabilities found`.
  - Probe with a fake judge and blocked sockets: `Faithfulness` 3 calls (`Truths`, `Claims`, `Verdicts`), `Answer Relevancy` 2 (`Statements`, `Verdicts`), `GEval` 1 (`ReasonScore`). With default settings it tried to reach `us.i.posthog.com`; with the opt-out it made no connection attempt.
  - Corpus bytes: `company` 14,082, `products` 34,918, `contracts` 170,189, `employees` 85,183.
  - Prices and API behavior were read from the official Anthropic documentation on the same day.
- **Round 1 (cross-vendor, 2026-12-30): `NOT_READY` (5 Blocking, 5 Important, 1 Minor). All findings accepted and fixed:**
  - Blocking: comparison rules inside and across pairs of runs (`S7.1`); a table of paid calls, reserved before sending, so that no crash lowers the spend of a run (`S2.3`, `S5.4`); a token count without `max_tokens` and estimates that reach the ledger (`S2.1`, `S2.4`); no retrieved `doc_id` in the store, only retrieval metrics (`S5.2`, `S7.2`); errors that stop a run, and a permission guard before any request (`S6.1`, `S6.3`).
  - Important and Minor: exact threshold formulas, reference date in the baseline, token counts for all four roles, pilot limit for each run, boundary rules, telemetry allowlist (`S8.5`), split and reordered tasks, and fixed pilot cases.
  - The author also reduced the baseline under the final judge to `answer_correctness`. This lowers the planned Sonnet calls from 180 to 140, about `$1.26` at the provisional `$0.009` for each call.
- **Round 2 (cross-vendor, 2026-12-30): `NOT_READY` (2 Blocking, 3 Important, 2 Minor). All findings accepted and fixed:**
  - Blocking: the pilot runs the baseline first and gives RAG the rest of the `$0.50` (`S8.2`); `--resume` takes its options from the stored run (`S5.4`, `S6.1`).
  - Important and Minor: the final RAG run matches the index and retrieval settings (`S7.1`), the transport reserves and settles each call (`S2.3`, `T4b`), `T5` is split, one DeepEval loader, stored role token counts, and exit codes for a corrupt store.
- **Round 3 (cross-vendor, 2026-12-30): `READY`** with 3 Minor findings. The human approved the spec together with the fixes of the first two: thresholds on `calibration` (`S7.4`) and the hash of the selected cases (`S5.3`, `S7.1`). The third lists claims that `T1`, `T6`, `T7a`, and `T12` verify.
- **Human instruction (2026-12-30):** the final audit runs with Claude, because the Gemini quota is almost used up.

---

## 3. Delegation Sessions

| Task | Agent | Model | Session ID | Worktree | Updated |
| :--- | :--- | :--- | :--- | :--- | :--- |
| challenge-r1 | gemini | gemini-4-neon-high | 431dc727-b4d1-4815-8b88-7abffbb92320 | - | 2026-12-30 |
| challenge-r2 | gemini | gemini-4-neon-high | a7d72fad-1b11-4edf-913e-778b852bd074 | - | 2026-12-30 |
| challenge-r3 | gemini | gemini-4-neon-high | 8c5a650e-3ddc-48f3-80f7-eb0f681806d2 | - | 2026-12-30 |
| challenge-r4 | claude | sonnet | 045c67cc-fdcf-4726-9329-d55ff2ac5738 | - | 2026-12-30 |

---

## 4. Prompt Versions

| Task | Prompt ID@Version | Builder Model | Verifier Model | RDD Receipt | Findings |
| :--- | :--- | :--- | :--- | :--- | :--- |
| challenge-r1 | architect/spec-challenge@v4 | - | gemini-4-neon-high | - | NOT_READY |
| challenge-r2 | architect/spec-challenge@v4 | - | gemini-4-neon-high | - | NOT_READY |
| challenge-r3 | architect/spec-challenge@v4 | - | gemini-4-neon-high | - | READY |
| challenge-r4 | architect/spec-challenge@v4 | - | sonnet | - | READY |

---

## 5. Durable Decisions & Rationale

| Date | Actor | Decision | Rationale / Tradeoff | Ref |
| :--- | :--- | :--- | :--- | :--- |
| `2026-12-30` | `claude` | Keep DeepEval, isolated in a development group | It was already selected in `docs/ARCHITECTURE.md`; the new findings are for the human to weigh at approval | `ADR-0006` |
