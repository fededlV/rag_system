# Handoff Log: `06-evaluation-suite`

- **Spec:** `specs/06-evaluation-suite/spec.md`
- **Tasks:** `specs/06-evaluation-suite/tasks.md`
- **Current Phase:** `Complete`
- **Author Agent:** `claude`
- **Created:** `2026-12-30`

---

## 1. Handoff Status

- **Spec Status:** `Approved`
- **Completed Tasks:** `T1`, `T2`, `T3`, `T4a`, `T4b`, `T5a`, `T5b`, `T6`, `T7a`, `T7b`, `T8a`, `T8b`, `T9`, `T10a`, `T10b`, `T11`, `T12`, `T13`
- **Pending Tasks:** none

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
- **Round 4 (Claude, 2026-12-30): `READY`** on the approved text (6 Important, 6 Minor, no Blocking). The reviewer was Claude because of the Gemini quota.

- **Build evidence (2026-12-30, `T1` to `T11`, `$0` spent, `.rag/cost_ledger.jsonl` unchanged):**
  - Lint, format, and `mypy --strict`: clean. Unit and contract tests: 1295 passed; coverage of the changed lines: 99%. `make scan`: exit `0`. `make e2e`: 34 passed.
  - `rag eval` without `--confirm-paid` on the real dataset: exit `2`, nothing sent. Upper estimates of the pilot with the final judge: `$0.77` (baseline) and `$1.93` (RAG). They are upper limits by design; the run cap is what bounds the spend.
  - Finding: a `budget.max_budget_usd` lower than the caps of `evaluation.*` is an invalid configuration for every command. `README.md` documents it.

- **Audit round 1 (Claude, 2026-12-30): `FAIL`**, only because `S8.2` to `S8.4` need the paid runs. The security part is `PASS`, the other criteria are met, and there is no Blocking defect in `T1` to `T11`. All NonBlocking findings are fixed:
  - A process killed during a transaction made the store unusable, so `--resume` could not continue a paid run. It was reproduced with a killed writer and fixed: the store rolls the transaction back, and only in a file that is its own.
  - `FullCorpusBaseline` rejects a plain string as a role, the exit code for an accepted citation outside the context has a test, and `README.md` names the right cap for each call.
  - `make lint`, `make scan`, and `make e2e` (34 passed) ran on the fixed code, with 1299 unit and contract tests and 99% coverage of the changed lines.

- **Audit round 2 (Claude, 2026-12-30): `FAIL`** (1 Blocking, 2 NonBlocking). The security part is `PASS`. All findings are fixed:
  - Blocking (`S5.1`): a SQLite file of another application with `user_version` 1 was accepted and its header and mode were changed. Three tests reproduced it. The store now sets `PRAGMA application_id` and requires it before any change, also to roll back a journal.
  - NonBlocking: a test asserts the timeout of each kind of call, and the output of `make test-diff`, `make scan`, and `make e2e` on the audited commit goes to the audit as evidence.

- **Audit rounds, numbering:** the tables below count every attempt. `audit-r1` was interrupted by a usage limit and has no verdict, `audit-r2` is round 1, `audit-r3` is round 2, and `audit-r4` is round 3.
- **Audit round 3 (Claude, 2026-12-30): `PASS`** with 3 NonBlocking findings. The author's vendor is also Claude, so it needs `ai-workflow review confirm` by the human.
  - The history of the rounds was hard to follow: fixed with the note above.
  - The comment in `.env.example` names `rag eval --confirm-paid`: fixed.
  - Both performance targets of section 4 are met, measured on an idle computer (load average about 1 on 4 cores): `rag stats` with 10,000 traces takes 1.5 s in five runs (target `<= 2 s`), and the 307 tests of the new unit test files take 6.7 s (target `<= 10 s`). Earlier figures of 3 to 8 s and 21 to 26 s were taken while other programs used the CPU, and are not valid.
- **Gentle AI review (2026-12-30), requested by the human before the final audit:** the branch up to `8963c16` was too large for one review, so 9 commit ranges were reviewed in temporary worktrees (cuts `b3bd95a`, `7926b5b`, `00b539c`, `6bd4d67`, `9c0e34c`, `54e7772`, `f5f3e15`, `6a57e24`, `8963c16`). All 9 are approved and acknowledged.
  - One finding needed a correction: a store from an earlier commit of this branch, without the application ID, was rejected. Such a store is now accepted if its schema is exact.
  - Fixed after the review: an interruption while the ledger records a paid call could settle it at `$0`; the trace of `rag ask` was stored before the answer was printed; an update of an unknown run or call passed in silence; a run stopped by an error printed no summary; the plan did not say what its estimate excludes; the reranker timeout was not in the run identity; an incomplete final judge score was shown without a mark.
  - Accepted without a change: two processes that resume the same run at the same time can pay for the same case. The run cap and the project cap still count both, and the user must confirm each one. A settlement error replaces the original error of a call, and its reservation still counts.
  - Tenth range, `8963c16` to `180f699` (the fixes above): approved and acknowledged. One suggestion is open: if the output fails, for example with a closed pipe, `rag ask` stores no trace.

- **Audit round 4 (`audit-r5`, Claude, 2026-12-30): `PASS`** on the code after the Gentle AI review. It replaces round 3. The human authorized `ai-workflow review confirm --force-same-vendor` on 2026-12-30. Two NonBlocking findings are open, to fix before `T13`, because a change now makes the audit stale:
  - Equal routine and final judge models are rejected only after the first case was paid. The default configuration is not affected.
  - A store in a directory without search permission makes `rag stats` print a traceback, with the right exit code.

- **Pilot, attempt 1 (`T12`, authorized by the human on 2026-12-30, limit `$0.50`): stopped, not finished.**
  - Baseline run `baseline-20261231T000542Z-8e5876` with `RAG_EVALUATION__MAX_RUN_COST_USD=0.20`: status `stopped_budget`, `$0.104039` spent, 4 of 5 cases stored. RAG was not run.
  - Prefix tokens: viewer 25,081; sales 129,317; hr 79,023; admin 183,259.
  - Two cases (`cal-company-restructuring-es`, `cal-temporal-roadway-renewal-es`) failed with `GenerationError`. Both used exactly 1,024 output tokens, the value of `generation.max_output_tokens`.
  - The `admin` case was not sent: its estimate, `$0.117166`, exceeds `evaluation.max_cost_per_call_usd` (`$0.10`). Its prefix is over 100,000 tokens, where Haiku costs five times more.
  - Both answered cases have correct answers for both judges (0.9 and 1.0; 1.0 and 1.0). Cost by call: cache write `$0.0034` (viewer) and `$0.0825` (sales); Haiku judge about `$0.0002`; Sonnet judge `$0.0033` to `$0.0039`.
- **Gentle AI review of the range `180f699..c65ccd6`:** approved with one informational warning, the 30 s timeout of `rag ask`.
- **Pilot, attempt 2 (`T12`, authorized by the human on 2026-12-30, limit `$0.60` with attempt 1): baseline finished, RAG stopped by its cap.**
  - Baseline run `baseline-20261231T002151Z-4c898d`, cap `$0.30`: `completed`, 5 of 5 cases, no errors, `$0.237963`. Generation `$0.213501` (5 calls, 4,500 output tokens), Haiku judge `$0.003282` (15 calls), Sonnet judge `$0.021180` (5 calls).
  - RAG run `rag-20261231T002310Z-137cf8`, cap `$0.257`: `stopped_budget`, 4 of 5 cases stored, `$0.211987`. Generation `$0.003490` (5 calls, 17,923 input and 3,396 output tokens), Haiku judge `$0.009098` (30 calls), Sonnet judge `$0.199398` (25 calls). The `admin` case is paid in part (`$0.022357`) and not stored; its Haiku `faithfulness` failed with `verdict_count_mismatch`.
  - Spend of the pilot with attempt 1: `$0.553989`.

    | Case | Role | Baseline generation | RAG generation | RAG judges (Haiku, Sonnet) | Sonnet correctness (baseline, RAG) |
    | :--- | :--- | ---: | ---: | ---: | ---: |
    | `cal-markellm-pricing-es` | viewer | `$0.003460` | `$0.000646` | `$0.001560`, `$0.040116` | 1.0, 1.0 |
    | `cal-company-restructuring-es` | viewer | `$0.000691` | `$0.000640` | `$0.001819`, `$0.048652` | 1.0, 1.0 |
    | `cal-evergreen-contract-number-en` | sales | `$0.081935` | `$0.000629` | `$0.001635`, `$0.047068` | 1.0, 1.0 |
    | `cal-temporal-roadway-renewal-es` | sales | `$0.009761` | `$0.000721` | `$0.001774`, `$0.044372` | 0.9, 0.4 |
    | `cal-contradiction-carllm-count-en` | admin | `$0.117655` | `$0.000855` | `$0.002312`, `$0.019190` (partial) | 1.0, not measured |
  - The longest answer has 1,306 output tokens, and the slowest generation took 6.5 s (baseline) and 4.9 s (RAG), so neither the new output limit nor the 30 s timeout was reached.
  - The Sonnet judge costs about `$0.045` for each RAG case, 6 calls, which is more than the earlier projection assumed (`$0.032`).
  - Projection of `S8.3`: `all` and `routine`, baseline `$0.36` and RAG `$0.06` (32 cases); `final`, baseline `$0.36` and RAG `$0.71` (15 cases); total `$1.49`. With the pilot so far, the phase would cost about `$2.05`, above the limit of `$1.75`: the human decides (`S8.2`).
- **Pilot, resume of the RAG run (`T12`, authorized by the human on 2026-12-31, limit `$0.67`): finished.**
  - `rag-20261231T002310Z-137cf8`, cap `$0.327`: `completed`, 5 of 5 cases, no errors, `$0.262198` for the whole run. It resumed only the `admin` case, `cal-contradiction-carllm-count-en`, for `$0.050211`: generation `$0.000639`, Haiku judge `$0.001876`, Sonnet judge `$0.047696`. Its question was sent again, because the stopped attempt had not stored the case.
  - That case is the worst of the pilot for RAG: recall 0.2, correctness 0.2 (Haiku) and 0.3 (Sonnet), faithfulness 0.43 and 0.5. The baseline has correctness 0.9 and 1.0.
  - Mean Sonnet correctness of the 5 cases: baseline 0.98, RAG 0.74. Mean generation cost: baseline `$0.0427`, RAG `$0.0007`. Five cases of `calibration` describe the pilot only.
  - **Total spend of the pilot: `$0.604200`** (`$0.104039`, `$0.237963`, and `$0.262198`), within `$0.67`.
  - Calls, tokens, and cost for each case, system, and judge, from `paid_calls` of the three runs (the RAG `admin` rows include the stopped attempt):

    | Run | Case | Kind | Model | Calls | Input | Output | Cache write | Cache read | Cost |
    | :--- | :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: |
    | baseline 1 | `cal-markellm-pricing-es` | generation | `claude-haiku-5-5` | 1 | 33 | 515 | 25,077 | 0 | `$0.003395` |
    | baseline 1 | `cal-markellm-pricing-es` | judge | `claude-haiku-5-5` | 3 | 2,850 | 476 | 0 | 0 | `$0.000523` |
    | baseline 1 | `cal-markellm-pricing-es` | judge | `claude-sonnet-5-6` | 1 | 964 | 202 | 0 | 0 | `$0.003948` |
    | baseline 1 | `cal-company-restructuring-es` | generation | `claude-haiku-5-5` | 1 | 49 | 1,024 | 0 | 25,077 | `$0.000768` |
    | baseline 1 | `cal-evergreen-contract-number-en` | generation | `claude-haiku-5-5` | 1 | 38 | 669 | 129,313 | 0 | `$0.082512` |
    | baseline 1 | `cal-evergreen-contract-number-en` | judge | `claude-haiku-5-5` | 3 | 2,835 | 496 | 0 | 0 | `$0.000531` |
    | baseline 1 | `cal-evergreen-contract-number-en` | judge | `claude-sonnet-5-6` | 1 | 938 | 143 | 0 | 0 | `$0.003306` |
    | baseline 1 | `cal-temporal-roadway-renewal-es` | generation | `claude-haiku-5-5` | 1 | 60 | 1,024 | 0 | 129,313 | `$0.009056` |
    | baseline 2 | `cal-markellm-pricing-es` | generation | `claude-haiku-5-5` | 1 | 33 | 645 | 25,077 | 0 | `$0.003460` |
    | baseline 2 | `cal-markellm-pricing-es` | judge | `claude-haiku-5-5` | 3 | 3,025 | 558 | 0 | 0 | `$0.000581` |
    | baseline 2 | `cal-markellm-pricing-es` | judge | `claude-sonnet-5-6` | 1 | 1,047 | 155 | 0 | 0 | `$0.003644` |
    | baseline 2 | `cal-company-restructuring-es` | generation | `claude-haiku-5-5` | 1 | 49 | 870 | 0 | 25,077 | `$0.000691` |
    | baseline 2 | `cal-company-restructuring-es` | judge | `claude-haiku-5-5` | 3 | 3,270 | 687 | 0 | 0 | `$0.000670` |
    | baseline 2 | `cal-company-restructuring-es` | judge | `claude-sonnet-5-6` | 1 | 1,108 | 171 | 0 | 0 | `$0.003926` |
    | baseline 2 | `cal-evergreen-contract-number-en` | generation | `claude-haiku-5-5` | 1 | 38 | 438 | 129,313 | 0 | `$0.081935` |
    | baseline 2 | `cal-evergreen-contract-number-en` | judge | `claude-haiku-5-5` | 3 | 2,591 | 296 | 0 | 0 | `$0.000407` |
    | baseline 2 | `cal-evergreen-contract-number-en` | judge | `claude-sonnet-5-6` | 1 | 862 | 113 | 0 | 0 | `$0.002854` |
    | baseline 2 | `cal-temporal-roadway-renewal-es` | generation | `claude-haiku-5-5` | 1 | 60 | 1,306 | 0 | 129,313 | `$0.009761` |
    | baseline 2 | `cal-temporal-roadway-renewal-es` | judge | `claude-haiku-5-5` | 3 | 3,651 | 923 | 0 | 0 | `$0.000827` |
    | baseline 2 | `cal-temporal-roadway-renewal-es` | judge | `claude-sonnet-5-6` | 1 | 1,281 | 364 | 0 | 0 | `$0.006202` |
    | baseline 2 | `cal-contradiction-carllm-count-en` | generation | `claude-haiku-5-5` | 1 | 36 | 1,241 | 183,255 | 0 | `$0.117655` |
    | baseline 2 | `cal-contradiction-carllm-count-en` | judge | `claude-haiku-5-5` | 3 | 3,465 | 899 | 0 | 0 | `$0.000796` |
    | baseline 2 | `cal-contradiction-carllm-count-en` | judge | `claude-sonnet-5-6` | 1 | 1,182 | 219 | 0 | 0 | `$0.004554` |
    | RAG | `cal-markellm-pricing-es` | generation | `claude-haiku-5-5` | 1 | 2,798 | 732 | 0 | 0 | `$0.000646` |
    | RAG | `cal-markellm-pricing-es` | judge | `claude-haiku-5-5` | 6 | 7,396 | 1,640 | 0 | 0 | `$0.001560` |
    | RAG | `cal-markellm-pricing-es` | judge | `claude-sonnet-5-6` | 6 | 8,083 | 2,395 | 0 | 0 | `$0.040116` |
    | RAG | `cal-company-restructuring-es` | generation | `claude-haiku-5-5` | 1 | 3,622 | 555 | 0 | 0 | `$0.000640` |
    | RAG | `cal-company-restructuring-es` | judge | `claude-haiku-5-5` | 6 | 8,445 | 1,948 | 0 | 0 | `$0.001819` |
    | RAG | `cal-company-restructuring-es` | judge | `claude-sonnet-5-6` | 6 | 9,256 | 3,014 | 0 | 0 | `$0.048652` |
    | RAG | `cal-evergreen-contract-number-en` | generation | `claude-haiku-5-5` | 1 | 4,391 | 379 | 0 | 0 | `$0.000629` |
    | RAG | `cal-evergreen-contract-number-en` | judge | `claude-haiku-5-5` | 6 | 8,012 | 1,667 | 0 | 0 | `$0.001635` |
    | RAG | `cal-evergreen-contract-number-en` | judge | `claude-sonnet-5-6` | 6 | 9,164 | 2,874 | 0 | 0 | `$0.047068` |
    | RAG | `cal-temporal-roadway-renewal-es` | generation | `claude-haiku-5-5` | 1 | 3,600 | 722 | 0 | 0 | `$0.000721` |
    | RAG | `cal-temporal-roadway-renewal-es` | judge | `claude-haiku-5-5` | 6 | 7,718 | 2,004 | 0 | 0 | `$0.001774` |
    | RAG | `cal-temporal-roadway-renewal-es` | judge | `claude-sonnet-5-6` | 6 | 8,416 | 2,754 | 0 | 0 | `$0.044372` |
    | RAG | `cal-contradiction-carllm-count-en` | generation | `claude-haiku-5-5` | 2 | 7,024 | 1,584 | 0 | 0 | `$0.001494` |
    | RAG | `cal-contradiction-carllm-count-en` | judge | `claude-haiku-5-5` | 12 | 15,894 | 5,197 | 0 | 0 | `$0.004188` |
    | RAG | `cal-contradiction-carllm-count-en` | judge | `claude-sonnet-5-6` | 7 | 10,658 | 4,557 | 0 | 0 | `$0.066886` |

  - **Projection of `S8.3`:** `all` and `routine`, baseline `$0.36` and RAG `$0.06`; `final`, baseline `$0.36` and RAG `$0.72`; total `$1.50`. The phase would cost about `$2.10`, above `$1.75`. Work stops until the human decides (`S8.2`).
  - Fixed after the pilot, from audit round 7: the cost without the first call of each role can keep a cache write when that first call cost `$0`, and the README has no table of the evaluation settings.
  - Fixed after the pilot, from audit round 8: an estimated first call could still leave a cache write in that mean, and `ADR-0006` now says that an unfinished case is paid again on resume. The mean leaves out both the estimated call and the first measured call of the role, because it is unknown which one wrote the cache.
  - Fixed after the pilot, from audit round 9: the token table of the report counted the tokens of estimated calls as measured. It now has a column with the number of estimated calls and sums only the measured ones.
  - Fixed after the pilot, from audit round 10: the report did not show which part of the generation and judge costs is estimated. The totals still include it, because it is possible spend.
  - **Audit round 11 (`audit-r11`, Claude, 2026-12-31): `PASS`** at `6449245`. Two NonBlocking documentation findings stay open for `S8.4`: the tree in `docs/ARCHITECTURE.md` section 6 names evaluation modules that do not exist and omits `anthropic_transport.py`, and `.env.example` and `docs/product-brief.md` are not in the `Surfaces` of the spec.
  - **Gentle AI review of the range `c65ccd6..6449245`:** approved without findings and acknowledged. With the earlier 11 ranges, the whole branch up to `6449245` is reviewed.
  - **Decision of the human on the projection (2026-12-31):** a higher limit, `$2.30` for the phase (amendment 5), with the scope unchanged. This does not approve `T13`.
- **`T13`, gate 2 (2026-12-31): approved by the human** for the four paid runs, with a projection of `$1.50` and at most `$1.695800`, which is `$2.30` minus the `$0.604200` of the pilot.
  - **Frozen commit:** `ded6598`. Prompts, judge steps, settings, and thresholds do not change after it. The runs start from the next commit, which only adds this record.
  - All runs used commit `32277c9` without uncommitted changes. Each cap is the value of `RAG_EVALUATION__MAX_RUN_COST_USD`; on resume it includes the earlier spend of that run:

    | Run | ID | Cap | Judge failures | Cap on resume | Total cost |
    | :--- | :--- | ---: | ---: | ---: | ---: |
    | baseline, `all`, `routine` | `baseline-20261231T223537Z-1c6a87` | `$1.000000` | 2 of 66 | `$0.591175` | `$0.363791` |
    | RAG, `all`, `routine` | `rag-20261231T224013Z-175e32` | `$1.000000` | 1 | `$0.274733` | `$0.050084` |
    | baseline, `final`, `final` | `baseline-20261231T224544Z-4639e0` | `$1.000000` | 0 | - | `$0.363395` |
    | RAG, `final`, `final` | `rag-20261231T224920Z-f2b054` | `$0.935935` | 3 | `$0.918530` | `$0.850677` |

  - **Total spend of the phase: `$2.232146`**, within `$2.30`. No call has an estimated cost.
  - **Resumes:** the same rule for all runs: after the four first passes, each run with errors was resumed once. All the failures were `verdict_count_mismatch` of the Haiku judge (5 in `answer_relevancy`, 1 in `faithfulness`), and no generation failed. The 6 cases ran again from their start (`S5.4`), which replaced their scores. No `answer_correctness` score changed. The other scores that existed before and changed are, for RAG `all`, `rep-techdrive-carllm-tier-es` (Haiku faithfulness 1.00 to 0.86), and for RAG `final`:

    | Case | Judge | Metric | Before | After |
    | :--- | :--- | :--- | ---: | ---: |
    | `rep-avery-founder-salary-en` | Haiku | faithfulness | 0.50 | 0.67 |
    | `rep-avery-founder-salary-en` | Sonnet | faithfulness | 0.75 | 1.00 |
    | `rep-avery-founder-salary-en` | Sonnet | answer_relevancy | 0.78 | 0.75 |
    | `rep-drivesmart-contract-id-es` | Sonnet | answer_relevancy | 0.78 | 1.00 |
    | `rep-missing-belvedere-start-date-en` | Haiku | answer_relevancy | 0.70 | 0.89 |
    | `rep-missing-belvedere-start-date-en` | Sonnet | faithfulness | 0.82 | 0.50 |
    | `rep-missing-belvedere-start-date-en` | Sonnet | answer_relevancy | 0.91 | 1.00 |

  - **Thresholds:** both blocking ones pass. The goals pass, except faithfulness: 0.817 with the routine judge, below 0.85.
  - **`answer_correctness` for each case,** from `judge_scores` and `case_results`. The two abstentions of `rep-alex-chen-rating` have no generation call in `paid_calls`, so the evidence gate made them:

    | Case | Category | Baseline `all` (Haiku) | RAG `all` (Haiku) | Baseline `final` (Sonnet) | RAG `final` (Sonnet) |
    | :--- | :--- | ---: | ---: | ---: | ---: |
    | `rep-contradiction-total-contracts-en` | contradiction | 0.9 | 0.9 | 1.0 | 0.9 |
    | `rep-contradiction-total-contracts-es` | contradiction | 0.9 | 0.8 | 0.9 | 0.9 |
    | `rep-alex-chen-rating-en` | exact_term | 1.0 | 0.0 (abstained) | - | - |
    | `rep-alex-chen-rating-es` | exact_term | 0.8 | 0.0 (abstained) | - | - |
    | `rep-drivesmart-contract-id-en` | exact_term | 1.0 | 1.0 | 1.0 | 1.0 |
    | `rep-drivesmart-contract-id-es` | exact_term | 1.0 | 1.0 | 1.0 | 1.0 |
    | `rep-velocity-contract-id-en` | exact_term | 1.0 | 1.0 | - | - |
    | `rep-velocity-contract-id-es` | exact_term | 1.0 | 1.0 | - | - |
    | `rep-missing-belvedere-start-date-en` | missing_data | 0.9 | 0.9 | 1.0 | 1.0 |
    | `rep-missing-belvedere-start-date-es` | missing_data | 0.9 | 0.0 (abstained) | 1.0 | 1.0 |
    | `rep-avery-founder-salary-en` | multi_doc | 1.0 | 0.6 | 0.7 | 0.7 |
    | `rep-avery-founder-salary-es` | multi_doc | 1.0 | 0.6 | 1.0 | 0.6 |
    | `rep-techdrive-carllm-tier-en` | multi_doc | 0.9 | 0.9 | - | - |
    | `rep-techdrive-carllm-tier-es` | multi_doc | 0.9 | 0.9 | 1.0 | 1.0 |
    | `rep-claimllm-tiers-en` | single_doc | 1.0 | 1.0 | - | - |
    | `rep-claimllm-tiers-es` | single_doc | 1.0 | 1.0 | - | - |
    | `rep-company-offices-en` | single_doc | 0.9 | 1.0 | 1.0 | 1.0 |
    | `rep-company-offices-es` | single_doc | 1.0 | 0.9 | 1.0 | 1.0 |
    | `rep-priya-compensation-en` | single_doc | 1.0 | 1.0 | 1.0 | 1.0 |
    | `rep-priya-compensation-es` | single_doc | 1.0 | 1.0 | 1.0 | 1.0 |
    | `rep-temporal-techdrive-renewal-en` | temporal | 0.9 | 0.3 | 0.8 | 0.0 (abstained) |
    | `rep-temporal-techdrive-renewal-es` | temporal | 0.7 | 0.0 (abstained) | 1.0 | 0.3 |

  - **Cost of the resume of the baseline:** the two repeated generations cost `$0.003418` and `$0.010109`, and each one wrote its prefix again. The mean without the first call of each role (`$0.004722`) keeps both. Without them the mean cost is `$0.010455` instead of `$0.010877`, and the mean of the 26 cases without any cache write is `$0.004501`. `S7.2` defines the metric by the first call of each role, so the report is not changed, and `README.md` explains it.
  - **Audit round 12 (`audit-r12`, Claude, 2026-12-31): `PASS`** at `25e80b1`, with the evidence of `S8.2`, `S8.3`, and `S8.4`. Its four NonBlocking findings were about the published text and are fixed: the relevancy of the 15 cases, where the baseline is better; the cost of the resume; the table above; and an old sentence in `docs/product-brief.md`.
  - **Audit round 13 (`audit-r13`, Claude, 2026-12-31): `PASS`** at `d23da41`. Its two NonBlocking findings were wrong figures in the text of `README.md` (the cost ratio, and the number of cases with faithfulness from the final judge), and are fixed.
  - **Final audit, round 14 (`audit-r14`, Claude, 2026-12-31): `PASS`** at `40709d0`, without findings. The human authorized `ai-workflow review confirm --force-same-vendor` on 2026-12-31, and the phase is `Complete`.
  - **Gentle AI review of the range `ded6598..40709d0`** (documentation and reports only): declined by the human for this candidate.
  - **Found after the runs, not fixed because the settings are frozen:** `rep-avery-founder-salary-es` has `Recall@5` 1.0 in one run and 0.5 in the other. Two chunks have the same RRF score (`0.016129`) in the fifth position, and Qdrant returns either one: 13 and 12 times in 25 free repetitions. The other 21 questions always return the same set of chunks, and some of them in another order. A stable tie-break belongs to a new change, because it touches retrieval.
  - `.env.example` and `docs/product-brief.md` changed outside the `Surfaces` of the spec, as audit round 11 noted. Both are documentation without effect at runtime. The tree in `docs/ARCHITECTURE.md` section 6 is corrected.

### Amendment 1 (approved by the human on 2026-12-30, in `spec.md`)

| ID | Criteria | Change |
| :--- | :--- | :--- |
| `E1` | `S5.3`, `S5.4`, `S7.1` | The run identity adds `judge_effort`, both output limits, and the SHA-256 of the judge `evaluation_steps`. Resume and report compare them. |
| `E2` | `S5.3`, `S5.4`, `S6.1`, `S6.3`, `S7.1` | A run that ends with cases in error gets the new status `completed_with_errors`, exits `1`, and can be resumed to retry those cases and failed metrics. HTTP `400`, `401`, `403`, and `404` stop the run as `failed`. The report accepts this status and shows the errors, so a persistent error cannot block publication. |
| `E3` | `S1.3`, `S2.1` | Baseline and judge calls use the call cap (`$0.10`) and timeout (120 s) of `evaluation.*`. RAG generation keeps the cap (`$0.05`) and timeout (30 s) of `rag ask`. Both systems use `generation.max_output_tokens`, and the judge uses `judge_max_output_tokens`. |
| `E4` | `S1.2`, `S4.2` | Set `DEEPEVAL_DISABLE_LEGACY_KEYFILE=1` and pass `eval_mode="llm"`. The test includes a legacy key file. Without this, DeepEval can restore `CONFIDENT_API_KEY` from disk or call another decision model. |
| `E5` | `S8.3` | The run cap of each full run is `$1.75` minus the spend of the phase so far, and never above `$1.00`. This enforces the approved limit; it does not raise it. |
| `E6` | `S6.1` | The upper estimate is the sum, over all planned calls, of the maximum input for each call type (constants in code) at the cache-write rate where it applies, plus the maximum output. The run cap is shown beside it. |
| `E7` | `S4.1`, `S4.4` | A number of verdicts different from the number of claims or statements is a judge failure. The adapter requires a schema and never raises `TypeError`, because DeepEval would then repeat the paid call without the schema. |
| `E8` | `S5.1`, `S6.4`, `S7.2` | Each paid call stores its kind, case, role, and token counts. `AnswerResult` adds the count of rejected citations. A failed `rag ask` stores a trace with null values for the data that does not exist; a question rejected by a guardrail stores no trace. |
| `E9` | `A6`, `S1.1`, `ADR-0006` | `click` also moves back (`8.5.1` to `8.3.3`). "The wheel metadata does not mention `deepeval`" becomes "`Requires-Dist` does not list `deepeval`", because the README text in the metadata names it. |

### Amendment 2 (approved by the human on 2026-12-30, in `spec.md`)

| ID | Criteria | Change |
| :--- | :--- | :--- |
| `E10` | `S8.2`, `S8.3`, `S8.4` | They say `Route: human-only`, as `T12` and `T13` already do in `tasks.md`, so the audit of `T1` to `T11` can pass before the paid runs. The audit is repeated after `T13`, and the phase is not `Complete` before it passes. No spending limit or threshold changes. |

### Amendment 3 (approved by the human on 2026-12-30, in `spec.md`)

| ID | Criteria | Change |
| :--- | :--- | :--- |
| `E11` | `S1.3` | `generation.max_output_tokens` goes from `1024` to `4096`, also for `rag ask`: 2 of the 4 answers of the stopped pilot were cut at exactly 1,024 tokens. |
| `E12` | `S1.3` | `evaluation.max_cost_per_call_usd` goes from `0.10` to `0.15`: the estimate of the `admin` call of the baseline was `$0.117166` with 1,024 output tokens. |
| `E13` | `S8.2` | The limit of the pilot goes from `$0.50` to `$0.60`, which includes the `$0.104039` of the stopped attempt. The cap of the repeated baseline run is `$0.30`. |

Fixed with it, without a change of the criteria: the constant upper limit of the baseline prompt goes from 130,000 to 200,000 tokens, because the measured `admin` prefix has 183,259; equal judge models are rejected before any request; a store folder that cannot be searched is a store error; `rag ask` stores the trace of a paid answer that cannot be printed.

### Amendment 4 (approved by the human on 2026-12-31, in `spec.md`)

| ID | Criteria | Change |
| :--- | :--- | :--- |
| `E14` | `S8.2` | The limit of the pilot goes from `$0.60` to `$0.67`, with the `$0.553989` already spent, to resume `rag-20261231T002310Z-137cf8` for its missing `admin` case. The cap of that run is `$0.327`: `$0.67` minus the `$0.342002` of both baseline runs. |

### Amendment 5 (approved by the human on 2026-12-31, in `spec.md`)

| ID | Criteria | Change |
| :--- | :--- | :--- |
| `E15` | `S8.3` | The limit of the whole phase goes from `$1.75` to `$2.30`, with the `$0.604200` of the pilot included. It replaces `$1.75` in `E5`: the cap of each full run is `$2.30` minus the spend of the phase so far, and never above `$1.00`. `S8.2` keeps `$1.75`, the limit that applied when the pilot ended. `T13` still needs its own approval. |

---

## 3. Delegation Sessions

| Task | Agent | Model | Session ID | Worktree | Updated |
| :--- | :--- | :--- | :--- | :--- | :--- |
| challenge-r1 | gemini | gemini-4-neon-high | 431dc727-b4d1-4815-8b88-7abffbb92320 | - | 2026-12-30 |
| challenge-r2 | gemini | gemini-4-neon-high | a7d72fad-1b11-4edf-913e-778b852bd074 | - | 2026-12-30 |
| challenge-r3 | gemini | gemini-4-neon-high | 8c5a650e-3ddc-48f3-80f7-eb0f681806d2 | - | 2026-12-30 |
| challenge-r4 | claude | sonnet | 045c67cc-fdcf-4726-9329-d55ff2ac5738 | - | 2026-12-30 |
| audit-r1-security | claude | opus | c822a98a-1167-4055-a54b-3fe890feaded | - | 2026-12-30 |
| audit-r1 | claude | opus | 8a86bb95-9135-4ca0-86ad-2f1ba5609702 | - | 2026-12-30 |
| audit-r2-security | claude | opus | bf0c8943-e2b7-4a4b-8d70-4d55829a0ceb | - | 2026-12-30 |
| audit-r2 | claude | opus | b310a764-07a3-4490-9b14-3599035f760a | - | 2026-12-30 |
| audit-r3-security | claude | opus | d90b9bdf-d8eb-4edd-897b-5be45064f777 | - | 2026-12-30 |
| audit-r3 | claude | opus | 9caad07f-4b41-432c-a006-efc7017418b4 | - | 2026-12-30 |
| audit-r4-security | claude | opus | d5bc7186-30f3-4943-8b78-ab694228690c | - | 2026-12-30 |
| audit-r4 | claude | opus | 40080ddf-9b03-4b6a-bf43-82c0ce69b779 | - | 2026-12-30 |
| audit-r5-security | claude | opus | 31241112-faeb-4cb0-b806-2f3c7857bc7a | - | 2026-12-30 |
| audit-r5 | claude | opus | 6c7190af-42cd-4942-bdfe-72398ed0e39d | - | 2026-12-30 |
| audit-r6-security | claude | opus | 3826a0dd-024c-47d9-9036-839b642da095 | - | 2026-12-30 |
| audit-r6 | claude | opus | 0ab4b372-99ec-46a5-8ffe-70a84b4658e7 | - | 2026-12-30 |
| audit-r7-security | claude | opus | cccb31c8-5b25-409d-adfe-bb7fd19001ac | - | 2026-12-31 |
| audit-r7 | claude | opus | d6f18d91-ac96-4185-813f-b0a3a3707bc7 | - | 2026-12-31 |
| audit-r8-security | claude | opus | a73bcb55-9dd0-4bd3-8987-c5c4ba740410 | - | 2026-12-31 |
| audit-r8 | claude | opus | d967a4c6-309c-433c-87a3-22c174262c29 | - | 2026-12-31 |
| audit-r9-security | claude | opus | 181e1bc0-90a0-4242-bdee-d75c17b1d3b4 | - | 2026-12-31 |
| audit-r9 | claude | opus | 0da26899-2e0e-4ce3-80c6-73350f7707f0 | - | 2026-12-31 |
| audit-r10-security | claude | opus | 855838fc-42bd-4adc-b2b9-6a25b876b642 | - | 2026-12-31 |
| audit-r10 | claude | opus | 9c3eb6da-e036-4727-b23b-cdb612e5b26d | - | 2026-12-31 |
| audit-r11-security | claude | opus | 58d8489f-1831-4b1e-bf63-b7e7b2bea400 | - | 2026-12-31 |
| audit-r11 | claude | opus | c0567e4b-02e4-41ae-875d-fdbe82267d90 | - | 2026-12-31 |
| audit-r12-security | claude | opus | 5e0d55bd-b180-4424-957b-138094f0ee7a | - | 2026-12-31 |
| audit-r12 | claude | opus | bead8167-8a5b-4c7f-bab2-06098b0abc25 | - | 2026-12-31 |
| audit-r13-security | claude | opus | 22a2eb41-3c11-44ab-866e-d5af025804e4 | - | 2026-12-31 |
| audit-r13 | claude | opus | b1af9d76-137f-4429-be2c-b68b31e8b193 | - | 2026-12-31 |
| audit-r14-security | claude | opus | 6dc03d02-fb6a-480d-b44e-3ef20766739f | - | 2026-12-31 |
| audit-r14 | claude | opus | 163c3ac8-f14f-4a74-a4f4-6ce7de45e551 | - | 2026-12-31 |

---

## 4. Prompt Versions

| Task | Prompt ID@Version | Builder Model | Verifier Model | RDD Receipt | Findings |
| :--- | :--- | :--- | :--- | :--- | :--- |
| challenge-r1 | architect/spec-challenge@v4 | - | gemini-4-neon-high | - | NOT_READY |
| challenge-r2 | architect/spec-challenge@v4 | - | gemini-4-neon-high | - | NOT_READY |
| challenge-r3 | architect/spec-challenge@v4 | - | gemini-4-neon-high | - | READY |
| challenge-r4 | architect/spec-challenge@v4 | - | sonnet | - | READY |
| audit-r1-security | reviewer/security-audit@v2 | - | opus | - | PASS |
| audit-r1 | reviewer/adversarial-diff-review@v7 | - | opus | - | - |
| audit-r2-security | reviewer/security-audit@v2 | - | opus | - | PASS |
| audit-r2 | reviewer/adversarial-diff-review@v7 | - | opus | - | FAIL |
| audit-r3-security | reviewer/security-audit@v2 | - | opus | - | PASS |
| audit-r3 | reviewer/adversarial-diff-review@v7 | - | opus | - | FAIL |
| audit-r4-security | reviewer/security-audit@v2 | - | opus | - | PASS |
| audit-r4 | reviewer/adversarial-diff-review@v7 | - | opus | - | PASS |
| audit-r5-security | reviewer/security-audit@v2 | - | opus | - | PASS |
| audit-r5 | reviewer/adversarial-diff-review@v7 | - | opus | - | PASS |
| audit-r6-security | reviewer/security-audit@v2 | - | opus | - | PASS |
| audit-r6 | reviewer/adversarial-diff-review@v7 | - | opus | - | PASS |
| audit-r7-security | reviewer/security-audit@v2 | - | opus | - | PASS |
| audit-r7 | reviewer/adversarial-diff-review@v7 | - | opus | - | PASS |
| audit-r8-security | reviewer/security-audit@v2 | - | opus | - | PASS |
| audit-r8 | reviewer/adversarial-diff-review@v7 | - | opus | - | PASS |
| audit-r9-security | reviewer/security-audit@v2 | - | opus | - | PASS |
| audit-r9 | reviewer/adversarial-diff-review@v7 | - | opus | - | PASS |
| audit-r10-security | reviewer/security-audit@v2 | - | opus | - | PASS |
| audit-r10 | reviewer/adversarial-diff-review@v7 | - | opus | - | PASS |
| audit-r11-security | reviewer/security-audit@v2 | - | opus | - | PASS |
| audit-r11 | reviewer/adversarial-diff-review@v7 | - | opus | - | PASS |
| audit-r12-security | reviewer/security-audit@v2 | - | opus | - | PASS |
| audit-r12 | reviewer/adversarial-diff-review@v7 | - | opus | - | PASS |
| audit-r13-security | reviewer/security-audit@v2 | - | opus | - | PASS |
| audit-r13 | reviewer/adversarial-diff-review@v7 | - | opus | - | PASS |
| audit-r14-security | reviewer/security-audit@v2 | - | opus | - | PASS |
| audit-r14 | reviewer/adversarial-diff-review@v7 | - | opus | - | PASS |

---

## 5. Durable Decisions & Rationale

| Date | Actor | Decision | Rationale / Tradeoff | Ref |
| :--- | :--- | :--- | :--- | :--- |
| `2026-12-30` | `claude` | Keep DeepEval, isolated in a development group | It was already selected in `docs/ARCHITECTURE.md`; the new findings are for the human to weigh at approval | `ADR-0006` |
