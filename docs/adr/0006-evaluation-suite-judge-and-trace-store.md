# ADR-0006: DeepEval Behind an Anthropic Judge, a Cached Full-Corpus Baseline & a Metadata-Only SQLite Store

- **Status:** Accepted
- **Date:** 2026-12-30
- **Related Spec:** `specs/06-evaluation-suite/spec.md`

## Context

Phase 6 must score generated answers, compare RAG with a baseline that receives the whole permitted corpus, and keep a history of results. `docs/ARCHITECTURE.md` selects DeepEval, but an inspection of version 4.3.7 found costs that were unknown at that time: a large dependency tree, usage events sent to PostHog by default, a `pytest` plugin that loads by itself, and a perfect score when the judge returns no verdicts. The cost guard of `ADR-0003` also counts one token per byte, which would block the baseline.

## Decision

- **DeepEval as a development tool:** it lives in the dependency group `eval`, never in the wheel. One module imports it, lazily, after disabling its telemetry.
- **Own judge adapter:** the judge uses the same `httpx` transport as the generator, so that retries, the circuit breaker, and the cost ledger apply to each judge call.
- **Baseline through `search_result` blocks:** the baseline reuses the prompt, citation checks, and permission function of RAG, with prompt caching over the documents of each role. The free token-counting endpoint replaces the byte estimate.
- **SQLite for results and traces, JSONL for spend:** the store holds metadata and scores only. The ledger of `ADR-0003` stays the only source of spend.
- **Longer answers:** `generation.max_output_tokens` is `4096` and replaces the `1024` of `ADR-0003`, because 2 of the 4 answers of the first pilot were cut at that limit.

## Alternatives Considered

1. **DeepEval in an isolated group (chosen):** known metrics that reviewers recognize, at the price of a large development tree and older versions of `huggingface-hub`, `rich`, and `click` in the lock file.
2. **Own implementation of the three metrics:** about six prompts and no new dependency, but the project would have to justify and maintain its own metric definitions. It is the fallback if DeepEval becomes a burden.
3. **The Anthropic model class of DeepEval:** less code, but its calls would bypass the cost guard and the ledger.
4. **Storing answers and judge reasons:** easier to debug, but it would write compensation data to disk. A case can be reproduced with `rag ask`.
5. **Faithfulness for the baseline against the whole corpus:** expensive and not comparable, because the metric first extracts facts from its context.

## Consequences

- **Result (2026-12-31):** both blocking thresholds pass. The baseline is better in answer correctness (0.941 against 0.718) and RAG is about 24 times cheaper for each query. The goal for faithfulness is missed (0.817, below 0.85).
- **Positive:** every paid call has the same controls; both systems follow the same rules; a resumed run does not pay again for completed cases.
- **Negative / Risks:** an unfinished or failed case is repeated from its start on resume, so its calls are paid again, and all of them count toward the run cap. Results depend on the DeepEval version, which each run records. A bad score cannot be explained from the store alone. The baseline is a path to the corpus outside Qdrant, so its permission tests are critical.
