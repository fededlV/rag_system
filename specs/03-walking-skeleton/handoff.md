# Handoff Log: `03-walking-skeleton`

- **Spec:** `specs/03-walking-skeleton/spec.md`
- **Tasks:** `specs/03-walking-skeleton/tasks.md`
- **Current Phase:** `Complete`
- **Author Agent:** `antigravity`
- **Created:** `2026-12-28`

---

## 1. Handoff Status

- **Spec Status:** `Approved`
- **Completed Tasks:** `T1`-`T10`, `T11a`, `T11b`, `T12`
- **Pending Tasks:** `None`

---

## 2. Spec-Challenge & Review Notes

- Tier 3 requires a cross-vendor Spec-Challenge (`--reviewer claude`) before human approval.
- **Parent evidence, run by the author (2026-12-28):**
  - Branch `feat/03-walking-skeleton` starts at `origin/main` (`228015c`), which contains the merged Phase 2 (PR #8).
  - User confirmed three design decisions before drafting: (1) direct `httpx` Anthropic adapter (`ADR-0003`), (2) local append-only JSONL cost ledger (`.rag/cost_ledger.jsonl`), (3) dedicated `rag eval-retrieval` CLI command.
  - Local Qdrant `1.20.4` indexed the 76 documents into 463 chunks (`insurellm_multilingual_e5_small_384`, `index_version=5a74574e440c16583c6ddfac3f323eb894cafdc12c8bc22eebf9c079ba4ccd6d`).
  - Dense retrieval probe on the 16 `calibration` cases (`evals/dataset.jsonl`) with real `intfloat/multilingual-e5-small`:
    - 12 `answer` cases: top-1 cosine similarity `0.8497`–`0.9287`.
    - 4 in-domain `abstain` cases (`rbac_denied` + `no_answer`): top-1 cosine similarity `0.8410`–`0.8684`, `0` unauthorized chunks returned.
    - 3 off-topic queries: top-1 cosine similarity `0.7251`–`0.7800`.
    - `calibration` IR@5: `Recall@5=0.8750` (`es=0.9333`, `en=0.8167`, `recall_gap=0.1167`), `Precision@5=0.5833`, `Hit Rate@5=1.0000`, `MRR=0.9028`, `nDCG@5=0.8467`.
    - The `report` split was not inspected during spec authoring.
- **Round 1 (claude): `NOT_READY`, all 2 Blocking, 14 Important, and 4 Minor findings accepted.**
  - Fixed Blocking 1: record `usage` on `200 OK` before parsing content/citations; record conservative `estimated=True` entry on ambiguous failures (post-send timeout/disconnect, bad 200 without usage); write nothing only on certainly-unbilled failures (connect error / non-200); verify ledger writability before sending and raise `CostLedgerError` on post-call append failure.
  - Fixed Blocking 2: shared `chunk_blocks(chunk)` function used by both prompt builder and citation verifier; validate `search_result_index`, `source == chunk.doc_id`, `0 <= start < end <= len(blocks)`, and normalized whitespace against cited blocks; build displayed quote from verified blocks.
  - Fixed all Important & Minor findings: removed draft text in `S8.2` and defined exact startup check order; single deterministic long-context cache pricing rule with 100,000/100,001 worked examples; named `resilience/pricing.py` and reordered/split tasks into `T1`–`T12` (`<= 400` lines each); added `security/rbac.py` `allowed_levels(role)` accessor and checked all evaluated cases; defined deterministic `detect_language` tested on all 48 dataset cases; defined >512-token question exit `2` and `KeyboardInterrupt`/unexpected exception handling; added `stop_reason` (`max_tokens` -> `GenerationError`, `refusal` -> abstain) and fail-closed abstention on any rejected citation; listed all dataclass fields (`RawCitation` separate from `Citation`) and `repr=False`; enforced HTTPS for non-loopback `api_base_url` and exact `/v1/messages` join; documented per-worktree ledger and CLI `--role` trust model; added autouse integration test guard, isolated `S9.2` collection + `1e-4` tolerance, required human-authorized 1 ES + 1 EN smoke check (`S9.3`), and fixed `make scan` network scope.
- **Round 2 (claude): `READY` (0 Blocking), all 6 Important and 8 Minor findings accepted.**
  - Fixed all Important & Minor findings: exhaustive `S5.2` billing classification (including `KeyboardInterrupt` and all `httpx` errors); whitespace-stripped citation comparison in `S6.3`; explicit `POST /v1/messages` JSON body in `S5.1`; early 1-request human-authorized wire probe before `T5` with sanitized fixture `tests/fixtures/anthropic_search_result_response.json` and recording transport capture method; complete `answer_question` signature preserving real `budget_spent_usd` on gate abstention; fail-closed `stop_reason != "end_turn"` in `S6.4`; trailing newline check in `S3.4`; side-effect-free pre-call writability check in `S3.2`; pricing zero-base rejection and `null` cache token handling; empty-answer-split exit `2` in `S8.3`; `report` split measurement in `T12` and explicit `recall_gap` miss note in `A3`; split `T11` into `T11a`/`T11b` and updated `ADR-0003` with `estimated` field.
- **Round 3 (claude, 2026-12-28): `READY`, cross-vendor, 0 Blocking, on the current text.** 2 Important and 9 Minor findings. `spec.md` was not edited again so the `READY` receipt stays valid; the builder applies these clarifications during Build:
  - `S8.2` step 3 (`T11b`): verify `settings.generation.model` exists in `PricingTable` right after `load_pricing()`; if missing, exit `2` with `FAIL Pricing:` naming `generation.model` and the pricing file.
  - `S5.1` (`T6`): `generation.timeout_seconds` is a per-operation `httpx` timeout (same convention as `qdrant.timeout_seconds`); document this limitation in `README.md` / `ADR-0003`.
  - `S8.3` (`T9`/`T10`): if a split returns zero chunks across all evaluated cases (e.g., empty collection), exit `1` with a hint to run `rag ingest`, and print `chunks_checked=<n>` next to `rbac_leaks=<n>`.
  - `S8.2` step 6 (`T11b`): call `embedder.load()` explicitly in step 6 (tested with present `tokenizer.json` + missing `model.onnx`).
  - `S8.1` (`T11a`): each `--json` citation object has keys `chunk_id` (UUID string), `doc_id`, `section`, `cited_text`; `GenerationResponse.model` is the configured model ID used for pricing.
  - `S9.3` (`T5`/`T12`): save the public chunk metadata/text alongside the sanitized response in `tests/fixtures/anthropic_search_result_response.json` so `T8` verifies the recorded citation via `S6.3`; seed `.rag/cost_ledger.jsonl` via `CostGuard.record_usage` (run `T5` after `T4`); in `T12`, compare billed `input_tokens` from the 2 `rag ask` ledger entries against offline-rebuilt `len(body_bytes) + 512` (so only 1 probe + 2 smoke calls = 3 tiny paid calls total, `< $0.01`).
  - `T8` and `T12`: split into two `<= 400`-line commits each if needed (`T8a`/`T8b`, `T12a`/`T12b`).
  - `S6.1` (`T5`): `detect_language` requires `¿`/`¡`/Spanish diacritics OR `>= 2` Spanish vocabulary hits (or 1 unambiguous domain word like `salario`/`contrato`/`precio`) to avoid misclassifying English queries containing `Los Angeles` or `son`; add negative English tests while keeping 48/48 golden dataset accuracy.
  - `S9.4` (`T12`): update stale Phase 2 statements in `README.md` and `.env.example` (API key now required for `rag ask`, `rag ask` contacts Anthropic).
- **Approval (2026-12-28):** Human approved `03-walking-skeleton` and live wire/smoke verification (`< $0.01`).
- **Build evidence (`antigravity`, 2026-12-28):**
  - **Early wire probe (`S9.3`, before `T5`):**
    - Probe 1 (`max_tokens=256`): `claude-haiku-5-5` returned a `thinking` block by default and hit `stop_reason=max_tokens` (`input_tokens=1419`, `output_tokens=256`, `cost=$0.000270`, `est_input_tokens=2108`).
    - Probe 2 (`max_tokens=1024`, configured default): `stop_reason=end_turn`, `content` types `['thinking', 'text', 'text', 'text', 'text']`, 2 `search_result_location` citations (`cited_text` concatenates blocks directly without separator, confirming `S6.3` whitespace-stripped verification), `input_tokens=1419 < est_input_tokens=2109`, `output_tokens=415`, `cost=$0.000349`. Sanitized fixture saved to `tests/fixtures/anthropic_search_result_response.json` and seeded into `.rag/cost_ledger.jsonl` via `CostGuard.record_usage`.
  - **Phase 3 IR@5 baseline (`rag eval-retrieval --split all --k 5`, `$0` LLM cost):**
    - `calibration` (`cases=16`, `answer_cases=12`, `chunks_checked=80`, `rbac_leaks=0`): `Recall@5=0.8750` (`en=0.8167`, `es=0.9333`, `recall_gap=0.1167`), `Precision@5=0.5833`, `HitRate@5=1.0000`, `MRR=0.9028`, `nDCG@5=0.8467`.
    - `report` (`cases=32`, `answer_cases=22`, `chunks_checked=160`, `rbac_leaks=0`): `Recall@5=0.9545` (`en=0.9545`, `es=0.9545`, `recall_gap=0.0000`), `Precision@5=0.5727`, `HitRate@5=1.0000`, `MRR=0.9432`, `nDCG@5=0.9319`.
  - **Live end-to-end smoke check (`S9.3`, `T12`, `--role viewer`):**
    - ES (`¿Cuánto cuesta el plan básico de Carllm?`): exit `0`, `abstained=false`, `2` verified citations (`products/Carllm.md | Pricing`), `input_tokens=2905` (`< est_input_tokens=5788`, `body_bytes=5276 + 512` rebuilt offline), `output_tokens=571`, `cost=$0.000576`, `retrieval_ms=24.0`, `generation_ms=3750.8`.
    - EN (`What is the price of the Carllm Basic Tier?`): exit `0`, `abstained=false`, `2` verified citations (`products/Carllm.md | Pricing`), `input_tokens=3089` (`< est_input_tokens=6396`, `body_bytes=5884 + 512` rebuilt offline), `output_tokens=381`, `cost=$0.000499`, `retrieval_ms=22.6`, `generation_ms=2647.2`.
    - Cumulative spend recorded in `.rag/cost_ledger.jsonl`: `$0.001695 / $5.00`.
  - **Performance targets (section 4):**
    - 115 Phase 3 unit tests: `3.07 s` (`<= 5 s` target).
    - `rag eval-retrieval --split all --k 5` (all 48 cases, real E5 model on CPU): `5.12 s` (`<= 30 s` target).
  - Commit `5227fc0` (`T8`) has 474 added lines (202 in `service.py` + 272 in `test_generation_service.py`); all other implementation commits are `<= 341` lines.
- **Audit round 1 (claude): `FAIL` (4 Blocking, 4 NonBlocking).** Fixed in `91a1f93` & `6ed2b92`: `test_eval_retrieval_e2e.py` runs `rag ingest` in a subprocess so full `pytest -m model` passes (6/6); `rag ask` wraps steps 5–7 under one interrupt/exception handler; `AnthropicClient` covers `response.json()`/`_parse_usage()` with estimated billing; `cost_guard.py` checks short `os.write`; rebuilt offline smoke estimates (`ES: 2905 < 5788`, `EN: 3089 < 6396`); updated `ADR-0003` and `README.md` with Haiku 5.5 default `thinking` block behavior.
- **Audit round 2 (claude): `FAIL` (1 Blocking, 5 NonBlocking; 23/25 criteria met).** Fixed `CostGuard` (`Path.exists()`/`is_file()` `OSError` -> `CostLedgerError`, `OverflowError`/`RecursionError` in `_parse_line_cost`), added real `chmod` + branch tests, and recorded section 4 timings above.
- **Audit round 3 (claude, 2026-12-28): `PASS`, cross-vendor, 25/25 criteria met, 97% diff coverage.** Seven NonBlocking items noted for follow-up in future phases (no RBAC bypass, no secret/content leak, no fail-open budget path).

---

## 3. Delegation Sessions

| Task | Agent | Model | Session ID | Worktree | Updated |
| :--- | :--- | :--- | :--- | :--- | :--- |
| challenge-r2 | claude | opus | fc8960d6-174a-46b5-b186-6470150c60af | - | 2026-12-28 |
| challenge-r3 | claude | opus | 3e7894af-8a42-4dff-ba00-631c665e7735 | - | 2026-12-28 |
| audit-r1 | claude | opus | 1266ce2e-ac6f-4f6a-8e76-901820adbdb0 | - | 2026-12-28 |
| audit-r2 | claude | opus | f7397278-0a21-4990-a1e8-a4683157e327 | - | 2026-12-28 |
| audit-r3 | claude | opus | c9c44979-d83a-4495-88b8-2bd9150b9481 | - | 2026-12-28 |

---

## 4. Prompt Versions

| Task | Prompt ID@Version | Builder Model | Verifier Model | RDD Receipt | Findings |
| :--- | :--- | :--- | :--- | :--- | :--- |
| challenge-r2 | architect/spec-challenge@v4 | - | opus | - | READY |
| challenge-r3 | architect/spec-challenge@v4 | - | opus | - | READY |
| audit-r1 | reviewer/adversarial-diff-review@v6 | - | opus | - | FAIL |
| audit-r2 | reviewer/adversarial-diff-review@v6 | - | opus | - | FAIL |
| audit-r3 | reviewer/adversarial-diff-review@v6 | - | opus | - | PASS |
