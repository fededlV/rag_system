# Project Glossary (`GLOSSARY.md`)

> Ubiquitous language for this project and the **AI-Workflow** multi-agent SDLC.

## Workflow Terms (AI-Workflow)

- **Tier 1 (Fast Track):** Contained, low-risk change (`<= 100` lines, zero `## High-Risk Surfaces` touched) verified locally via tests and lint.
- **Tier 2 (Feature):** Multi-step behavior change requiring an approved spec, TDD implementation, and flagship same-family verification.
- **Tier 3 (Critical):** Change touching any path or domain listed in `AGENTS.md` (`## High-Risk Surfaces`), requiring cross-vendor Spec-Challenge before human approval and mandatory cross-vendor adversarial review.
- **High-Risk Surfaces:** The explicit list of critical paths and domains in `AGENTS.md` that deterministically elevate a change to Tier 3.
- **Asymmetric Model Ladder:** Pairing cost-efficient builder models with higher-capability read-only verifier models in Tier 2/3.
- **`adversarial-verifier`:** Read-only verification subagent with write and shell tools disabled; audits diffs and parent-supplied verification outputs against `spec.md`.
- **`ai-delegate`:** Symmetric CLI delegation bridge wrapping `claude` (`--resume`) and `agy` (`--conversation`) with role-scoped permissions, sibling worktrees, and `handoff.md` session persistence.
- **Prompt Retro:** Metric-driven evolution of `~/.config/ai-workflow/prompts/` bounded strictly to `prompts/**` with automatic 2-strike rollback.

## Domain Terms

- `<Term>`: `<Concise, unambiguous definition>`
