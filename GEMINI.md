# Antigravity / Gemini Project Instructions (`GEMINI.md`)

Read `AGENTS.md` and `~/.config/ai-workflow/GLOBAL_RULES.md` before starting work.

- **Capabilities:** Full SDLC (interview, specify, implement via TDD, browser QA, and verify) under **AI-Workflow**.
- **Governance:**
  - Triage every task against `AGENTS.md` (`## High-Risk Surfaces`) into `Tier 1 | Tier 2 | Tier 3`.
  - **Tier 1 (Fast Track):** Contained local fixes (`<= 100` lines, zero high-risk surfaces) verified locally with tests and lint.
  - **Tier 2/3 (Feature / Critical):** Author `specs/<change>/{spec.md,tasks.md,handoff.md}` (`Status: Draft`), run cross-vendor Spec-Challenge for Tier 3, and wait for explicit human `Status: Approved` before implementation.
- **Author/Auditor Separation:** Never mutate files from a verifier role. Use read-only `adversarial-verifier` / `jd-judge-*` (`EnableWriteTools: false`) or `ai-delegate` (`--mode plan` / `--permission-mode plan`) for independent verification.
- **Memory & Handoff:** Keep `specs/<change>/handoff.md` (`## Delegation Sessions`, `## Prompt Versions`) and Engram memory updated across sessions.
