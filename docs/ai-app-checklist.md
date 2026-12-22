# AI/LLM Application Quality & Security Checklist

Use this checklist before shipping any prompt, model, RAG, or tool-calling change:

## Security (OWASP LLM Top 10)
- [ ] Wrap untrusted user and retrieved content in explicit delimiters; never interpolate raw input into system instructions.
- [ ] Validate all model outputs against strict JSON/Zod/Pydantic schemas before rendering, executing, or persisting.
- [ ] Scrub PII and secrets before outbound LLM calls and never log raw unredacted prompts in telemetry.
- [ ] Enforce least privilege on tool calls and require explicit user confirmation before any mutating or external-effect action.
- [ ] Apply tenant/document ACL filters inside the retrieval query (never post-filter after the LLM sees restricted chunks).

## Product Evals & Reliability
- [ ] Pin exact date-stamped model snapshots in `evals/product/eval-config.json` (no `:latest` or floating aliases).
- [ ] Run golden-set product evals (`evals/product/golden-dataset.jsonl`) covering happy path, prompt injection, PII refusal, grounding, and structured output before merge.
- [ ] Enforce streaming cancellation (`AbortController`) end-to-end so closed clients abort upstream token generation.
- [ ] Return RFC 9457 error payloads on provider failures without exposing API keys, model traces, or system prompts.

## Observability & FinOps
- [ ] Emit OpenTelemetry `gen_ai.*` spans (`gen_ai.system`, `gen_ai.request.model`, input/output token usage, TTFT, p95 latency).
- [ ] Enforce per-tenant token/dollar rate limits, max output token caps, prompt caching, and circuit-breaker fallbacks.
