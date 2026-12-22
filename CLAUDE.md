# Claude Code Project Instructions (`CLAUDE.md`)

Read `AGENTS.md` and `~/.config/ai-workflow/GLOBAL_RULES.md` before making changes.

- **Capabilities:** Full SDLC (specify, build via TDD, test, and verify) under **AI-Workflow**.
- **Governance:** Triage changes via `AGENTS.md` (`## High-Risk Surfaces`) into `Tier 1 | Tier 2 | Tier 3`. Require `specs/<change>/spec.md` (`Status: Approved`) for Tier 2/3 implementation.
- **Verification:** Maintain strict Author/Auditor separation — run verification commands as Builder/Parent and hand evidence + diff to read-only `adversarial-verifier` or `ai-delegate`.
- **Memory & Handoff:** Record delegation sessions and prompt versions in `specs/<change>/handoff.md` and persist durable decisions in Engram.
