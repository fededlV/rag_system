# ADR-0003: Direct `httpx` Anthropic Adapter & Append-Only JSONL Cost Ledger

- **Status:** Accepted
- **Date:** 2026-12-28
- **Related Spec:** `specs/03-walking-skeleton/spec.md`

## Context

Phase 3 introduces the first paid external API calls (Anthropic Messages API with `claude-haiku-5-5` and native `search_result` citations) and a hard spending cap over a `$5.00` total project budget.

The repository already pins `httpx` as a runtime dependency, enforces `make scan` (`pip-audit --strict`, `gitleaks`, `ruff --select S`), and requires `trust_env=False` to prevent proxy variables from intercepting credentials or corpus content. Full SQLite trace and evaluation persistence is scheduled for Phase 6 (`observability/store.py`).

## Decision

- **Anthropic client (`generation/anthropic_client.py`):** Implement `AnthropicClient` directly on top of `httpx.Client(trust_env=False)` against `POST /v1/messages`, behind the `LLMClient` port in `domain/ports.py`. Do not add the `anthropic` Python SDK in Phase 3.
- **Cost ledger (`resilience/cost_guard.py`):** Persist cumulative spend across CLI invocations in a local append-only JSONL file (default `.rag/cost_ledger.jsonl`, excluded by `.gitignore`). Each line holds only numeric and metadata fields (`timestamp`, `model`, `input_tokens`, `output_tokens`, `cache_creation_input_tokens`, `cache_read_input_tokens`, `cost_usd`, `estimated`), never query, chunk, or answer text. Ambiguous failures after sending a request (such as a read timeout, `KeyboardInterrupt`, or `200 OK` without usable `usage`) record a conservative entry with `estimated: true` equal to the pre-call estimate so spend is never undercounted against the `$5.00` cap.

## Alternatives Considered

1. **Direct `httpx` adapter (chosen):** Zero new runtime dependencies, no `pip-audit` surface increase, full control over `trust_env=False`, explicit timeouts, exact `search_result` request/response serialization, and strict error sanitization without leaking SDK internals or raw bodies.
2. **Official `anthropic` Python SDK:** Provides typed wrappers and may be revisited if Phase 6 DeepEval integration benefits from it, but adds another dependency tree and hides HTTP transport behavior (including proxy handling and retries, which Phase 5 owns explicitly).
3. **Append-only JSONL cost ledger (chosen):** Human-auditable, zero schema migrations, atomic single-line appends with `O_APPEND`, fail-closed parsing on corruption, and trivial to migrate or supersede when SQLite trace persistence arrives in Phase 6.
4. **Early SQLite store in Phase 3:** Prematurely couples Phase 3 to Phase 6's trace and evaluation schema before generation telemetry and DeepEval runs exist.

## Consequences

- **Positive:** Runtime dependency set stays unchanged (`test_project_metadata.py` needs no new package); no automatic hidden retries before Phase 5; cost cap is enforced across separate CLI processes from the very first paid call; ledger contains zero PII or corpus content.
- **Negative / Risks:** The adapter owns Messages API schema parsing for `search_result_location` citations and `usage` fields; contract tests against a captured real wire fixture and a live smoke check verify wire compatibility. Live probing confirmed that `claude-haiku-5-5` emits `thinking` blocks by default (245 thinking tokens out of 415 output tokens in the captured fixture), which count toward `generation.max_output_tokens` (`1024`) and can trigger `stop_reason=max_tokens` (`GenerationError`) if the limit is set too low (observed at `256`). `generation.timeout_seconds` is a per-operation `httpx` timeout (matching `qdrant.timeout_seconds`), not a total wall-clock deadline. Concurrent `rag ask` processes share one ledger file without a distributed lock; single-user CLI usage makes `O_APPEND` writes sufficient until the API service in Phase 7.
