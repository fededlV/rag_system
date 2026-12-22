---
name: pack-ai-app
description: Enforce OWASP LLM Top 10 defenses, golden-set product evals, OpenTelemetry GenAI cost/latency instrumentation, and safe streaming/error patterns for AI applications.
---

# AI Application Pack Skill

Apply whenever adding or modifying prompts, model calls, RAG pipelines, or tool-calling endpoints:
1. Defend against `LLM01`–`LLM10` (`docs/ai-owasp-llm-threat-model.md`): delimit untrusted input, scrub PII before model calls, enforce retrieval-time ACLs, and require user confirmation for mutating tools.
2. Validate structured model outputs with strict schemas before rendering, executing, or persisting.
3. Propagate `AbortController` cancellation through SSE/`ReadableStream` handlers, bound retries to transient 429/529 errors, and emit RFC 9457 error envelopes without leaking keys or system prompts.
4. Instrument calls with OpenTelemetry `gen_ai.*` attributes (`TTFT`, token counts, model snapshot) and enforce per-tenant token/USD budgets.
5. Pin date-stamped model snapshots in `evals/product/eval-config.json` and run golden-set evals (`evals/product/golden-dataset.jsonl`) before shipping prompt or model changes.
