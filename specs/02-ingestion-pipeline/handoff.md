# Handoff Log: `02-ingestion-pipeline`

- **Spec:** `specs/02-ingestion-pipeline/spec.md`
- **Tasks:** `specs/02-ingestion-pipeline/tasks.md`
- **Current Phase:** `Complete`
- **Author Agent:** `claude`
- **Created:** `2026-12-26`

---

## 1. Handoff Status

- **Spec Status:** `Approved`
- **Completed Tasks:** `T1`-`T13`
- **Pending Tasks:** `None`

---

## 2. Spec-Challenge & Review Notes

- Tier 3 requires a cross-vendor Spec-Challenge before human approval.
- **Parent evidence, run by the author (2026-12-26):**
  - Branch `feat/02-ingestion-pipeline` starts at `origin/main` (`d9e7a0a`), which contains the merged Phase 1.
  - Read-only scripts over `knowledge-base/` gave the counts of `A1` to `A4`. They used the real E5 tokenizer.
  - `onnxruntime` with mean pooling gave dense similarities of `0.8639` and `0.7412` for the texts of `S4.5`, equal to FastEmbed `0.10.0` with `socket.connect` blocked. The hashes of `S4.2` come from the files of the pinned revision.
  - In a temporary collection of the local Qdrant `1.20.4`, points and queries with `qdrant/bm25` returned the expected matches, and the `access_level` filter excluded the others. The collection was deleted.
  - `pip-audit --strict` on `qdrant-client` 1.21.0, `onnxruntime` 1.32.0, `tokenizers` 1.0.1, `numpy` 2.5.5, and their dependencies: no known vulnerabilities. With FastEmbed it reports `pillow` 13.0.0 (`CVE-2026-137940`), without a fixed version.
  - 87 of the 521 sections were embedded in 39.4 s with a peak of 1337 MB, while other containers were running. The full-run limit of 6 minutes extrapolates from this and has not been measured.
- **Round 1 (gemini): `NOT_READY`, all findings accepted.** `section` excludes the `#` title and is never empty; links, preambles, and heading-only files are rejected; errors never quote a word; the state method returns point IDs, which decide whether a document is current; every limit is checked before the first write; the settings, vector names, and payload formats are fixed; model files are verified by hash and installed atomically; the settings and domain tasks come first, and the large tasks were split (9 to 13). While collecting the requested evidence, the author found the `pillow` advisory and replaced FastEmbed.
- **Round 2 (gemini): no verdict.** It stopped on the Gemini quota (HTTP 429), which resets at about 03:01 UTC on 2026-12-27.
- **Round 3 (claude, requested by the user): `READY`, same vendor as the author.** It does not satisfy the cross-vendor rule for Tier 3. Its 2 Important and 7 Minor findings were accepted and the draft was revised, so its receipt no longer matches the text. A probe on a temporary collection confirmed that restricted documents change the BM25 scores of public ones (`R8`).
- **Round 4 (gemini, 2026-12-27): `READY`, cross-vendor, no Blocking finding.** Its 3 Important and first 2 Minor findings were accepted: the exact dependency set of `test_project_metadata.py`, the stderr rule for logs and warnings, an empty model directory for integration tests, boundary cases of paths and headings, and equal BM25 options for points and queries. The third Minor asks for evidence that `T7`, `T8`, and `T13` already produce. The text changed after this verdict, so its receipt is stale.
- **Round 5 (gemini, 2026-12-27): `READY`, cross-vendor, on the current text.** 1 Important and 2 Minor findings. The spec was not edited again, so the receipt stays valid; the builder follows these clarifications:
  - `S2.3` (`T5`): `entity` and `product` of a product document are one of the 8 names, so `Rellm.md` gives `Rellm` without its subtitle. The client of a contract comes from its title, `# Contract with <client> for <product>`, not from the parties. The tests also compare products and employees with literal tables.
  - `S8.2` (`T12`): the suggested command is `rag download-models` for model files and a `docker compose` command for an unavailable Qdrant. For configuration, corpus, and incompatible-collection errors, the message says what to correct, because no command repairs them.
  - Parent probe with `qdrant-client` 1.21.0: `Bm25Config` accepts the four options of `S6.4`. With the proxy variables set and two local listeners, `trust_env=False` sent the request to the target and the default sent it to the proxy; with `check_compatibility=False`, construction sent no request. The effect of the explicit options on the real server has not been tested; `T9` covers it.
- **Approval (2026-12-27):** the user approved the spec and three changes to the blueprint: the ingestion state in Qdrant, BM25 in the Qdrant server, and `reindex` in Phase 4.

- **Build evidence (`claude`, inline: the user did not ask for subagents):**
  - `T3`: `T4` was committed before it. Neither depends on the other.
  - `T7`: one real download exited with `0`, wrote nothing to stderr, and a second run downloaded nothing. The digests are written as `sha256:<hex>`, because gitleaks reads a bare hash next to `tokenizer.json` as a key.
  - `T8`: with the real tokenizer the corpus has 463 chunks, and the longest complete input has 433 tokens.
  - `T9`: `qdrant-client` 1.21.0 sends `qdrant/bm25` with the explicit options to the server, without FastEmbed. Its version check runs in a background thread, so the test makes that thread synchronous.
  - `T10`: the tests of `test_role_search.py` fail without the filter for dense queries only, without it for BM25 queries only, when a point without a level is accepted, and when `hr` can read `sales`.
  - A test of Phase 0 failed once under load: the probe thread of `rag doctor` outlived its test and logged into the next one. The fixture now waits for it.
  - `T11`: six mutations of the pipeline fail the unit tests: no deletion before an insertion, no removals, no early load of the model, a load without changes, no comparison of identifiers, and a limit checked without the context line.
  - `T13`: on the reference machine, with other containers running, a full `rag ingest` took 101.4 s and a run without changes 3.7 s, with a peak of 1.55 GB. The limits are 6 min, 20 s, and 2 GB. An earlier run took 83.9 s, 3.5 s, and 1.51 GB.
  - The unit and contract test files added here take 6 s in total, and the complete `make e2e` takes 26 s.
  - Commit `afb570c` has 455 added lines, over the guideline of 400. Most of them are tests of the same adapter.
- **Audit round 1 (gemini, 2026-12-27): `FAIL`, all findings accepted.** Two Blocking findings asked for the output of `make e2e`, `make test-diff`, and `make scan`, which the parent had run but not supplied. The third asked for the counts of the second run after an interruption (`S7.5`), which the test now checks. The Minor added invalid configuration with a sentinel at `DEBUG`. The code in `src/` did not change.
- **Audit round 2 (gemini, 2026-12-27): `PASS`, 40 of 40 criteria met.** Its only finding, a Minor, was fixed: a stored `chunk_id` that is not a string now gives a `VectorStoreError`. The change makes that receipt stale, so a third round audits the final text.
- **Telemetry of ONNX Runtime, found after audit round 2 (`S8.4`):** one run of `make e2e` failed because something connected to the proxy of the test. 44 more runs passed, and 200 open ports received nothing from other processes. The cause was `onnxruntime` 1.32.0: its Linux wheel sends usage events to Microsoft by default, from native code, which the test's record of Python sockets cannot see.
  - `dense.py` now sets `ORT_DISABLE_TELEMETRY=1` before the import, the method that the package documents. `test_native_telemetry_is_off` failed 3 of 3 times without it.
  - `strace` over a full and an unchanged `rag ingest` with the real model showed 86 connections, all to `127.0.0.1:6333`.
  - Earlier runs on the development machine, since 2026-12-26, had the telemetry on. Whether events were delivered, and which, was not captured. According to the package, custom model metadata is not uploaded.
- **Audit round 3 (gemini, 2026-12-27): `PASS`, 40 of 40 criteria met, on the final code.** Its only finding, a Minor, stays open for the next change of the adapter: with a `qdrant.url` without a port, the connection error says `host:None`.

---

## 3. Delegation Sessions

| Task | Agent | Model | Session ID | Worktree | Updated |
| :--- | :--- | :--- | :--- | :--- | :--- |
| challenge-r1 | gemini | gemini-4-carbon-high | 7d82948a-3247-4a61-82f0-5c6a89b7a20c | - | 2026-12-26 |
| challenge-r2 | gemini | gemini-4-carbon-high | 65a45830-6ed1-4288-8210-ef4d98e362be | - | 2026-12-26 |
| challenge-r3 | claude | opus | 7aa6b2d5-5237-48e6-afa4-7f7776203855 | - | 2026-12-26 |
| challenge-r4 | gemini | gemini-4-carbon-high | 6245fef3-7ba9-4cbc-bc47-82aacd84a365 | - | 2026-12-27 |
| challenge-r5 | gemini | gemini-4-carbon-high | 0e5a6322-7f83-4660-8090-bfc00c82d3f2 | - | 2026-12-27 |
| audit-r1 | gemini | gemini-4-carbon-high | 4ebcbb3d-99f3-4945-961b-6f62ad936a1c | - | 2026-12-27 |
| audit-r2 | gemini | gemini-4-carbon-high | 477958a4-ac7b-49ac-b7a9-73edb3382b97 | - | 2026-12-27 |
| audit-r3 | gemini | gemini-4-carbon-high | 36c198a4-a911-45b8-b0b6-31d5f7393e0d | - | 2026-12-27 |

---

## 4. Prompt Versions

| Task | Prompt ID@Version | Builder Model | Verifier Model | RDD Receipt | Findings |
| :--- | :--- | :--- | :--- | :--- | :--- |
| challenge-r1 | architect/spec-challenge@v4 | - | gemini-4-carbon-high | - | NOT_READY |
| challenge-r2 | architect/spec-challenge@v4 | - | gemini-4-carbon-high | - | - |
| challenge-r3 | architect/spec-challenge@v4 | - | opus | - | READY |
| challenge-r4 | architect/spec-challenge@v4 | - | gemini-4-carbon-high | - | READY |
| challenge-r5 | architect/spec-challenge@v4 | - | gemini-4-carbon-high | - | READY |
| audit-r1 | reviewer/adversarial-diff-review@v6 | - | gemini-4-carbon-high | - | FAIL |
| audit-r2 | reviewer/adversarial-diff-review@v6 | - | gemini-4-carbon-high | - | PASS |
| audit-r3 | reviewer/adversarial-diff-review@v6 | - | gemini-4-carbon-high | - | PASS |

---

## 5. Durable Decisions & Rationale

| Date | Actor | Decision | Rationale / Tradeoff | Ref |
| :--- | :--- | :--- | :--- | :--- |
| `2026-12-26` | `claude`, proposed | Keep the ingestion state in Qdrant instead of a local manifest | The shared Qdrant can change without the manifest; differs from the blueprint | ADR-0002, `S7` |
| `2026-12-26` | `claude`, proposed | Fingerprint the computed chunks and access level, not only the file | A change of access rules reaches the index without a manual version number | `S7.4` |
| `2026-12-26` | `claude`, proposed | Delete the old points of a document before inserting the new ones | A brief absence is safer than text with an outdated access level | `S7.6` |
| `2026-12-26` | `claude`, proposed | Run E5 with `onnxruntime` and calculate BM25 in Qdrant, without FastEmbed or PyTorch | FastEmbed requires `pillow`, which has an advisory without a fix; both alternatives were verified | ADR-0002, `A6`, `A8`, `A9` |
| `2026-12-26` | `claude`, proposed | Keep tests with the real model outside CI | CI stays fast and offline; the cost is an explicit local run before the audit | `S9.2` |
| `2026-12-26` | `claude`, proposed | Move `reindex` and `--embedder` to Phase 4 | There is one model until then, and no command deletes a collection | Section 6 |
| `2026-12-27` | `Federico de la Vega` | Approve the state in Qdrant, BM25 in the server, and `reindex` in Phase 4 | Accepts the three differences from the blueprint | ADR-0002, Section 6 |
