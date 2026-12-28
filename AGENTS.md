# Project Agent Rules (`AGENTS.md`)

> Single source of project-specific commands, high-risk surfaces, architecture layout, and agent boundaries for **AI-Workflow**.

## Project

Bilingual (ES/EN) RAG system over the fictional Insurellm knowledge base, with role-based retrieval, verifiable citations, honest abstention, and continuous evaluation. `docs/ARCHITECTURE.md` is the source of truth for scope, decisions, budget, and phases; specs derive from it.

- **Stack:** Python 3.12 (`uv`), FastAPI, Typer, Qdrant (Docker), Anthropic API; React + Vite + TypeScript + Tailwind in `web/`.
- **Language:** Code, comments, specs, ADRs, README, and commits in English. `docs/ARCHITECTURE.md` stays in Spanish.

## Commands

Unified 10-verb Command Contract (local, hooks, and CI run the exact same `make` targets). They are defined in the `Makefile`:

| Verb | Purpose | Command |
| :--- | :--- | :--- |
| `setup` | Install deps / bootstrap local dev env | `make setup` |
| `lint` | Static analysis & style checks | `make lint` |
| `fmt` | Format check (`fmt-fix` to auto-format) | `make fmt` |
| `test` | Full automated test suite | `make test` |
| `test-diff` | Fast targeted tests + diff coverage/mutation | `make test-diff` |
| `build` | Compile / bundle / build artifacts | `make build` |
| `scan` | Local DevSecOps checks (secrets, SAST, SCA) | `make scan` |
| `e2e` | End-to-end / browser / integration suite | `make e2e` |
| `release` | Dry-run / package release (human-authorized) | `make release` |
| `doctor` | Project-level environment & contract check | `make doctor` |

## High-Risk Surfaces

Touching **any** path or domain below automatically classifies the change as **Tier 3 (Critical)**:

```globs
src/rag_system/security/**
src/rag_system/ingestion/metadata.py
src/rag_system/retrieval/dense.py
src/rag_system/retrieval/sparse.py
src/rag_system/retrieval/hybrid.py
src/rag_system/retrieval/qdrant_store.py
src/rag_system/domain/ports.py
src/rag_system/generation/anthropic_client.py
src/rag_system/resilience/cache.py
src/rag_system/observability/**
src/rag_system/api/**
configs/pricing.yaml
docker/**
docker-compose*.yml
**/auth/**
**/migrations/**
**/db/*.sql
**/db/schema.*
**/*schema*.sql
**/seed.sql
**/wrangler.toml
**/wrangler.json
**/wrangler.jsonc
**/serverless.*
**/vercel.json
**/sst.config.*
**/samconfig.toml
.github/workflows/**
.gitlab-ci.yml
Dockerfile*
infra/**
terraform/**
k8s/**
helm/**
```

- **RBAC:** role-to-filter translation, `access_level` assignment, and any code path that queries Qdrant or returns chunks, citations, or traces
- **PII and compensation data:** logging, telemetry, trace storage, caching, or display of `hr_confidential` content
- **Cost control:** budget limits, pricing data, cost calculation, retries, or any new path that calls a paid API
- **Untrusted content:** prompt-injection defenses and how retrieved text enters prompts
- Authentication, authorization, permissions, credentials, and secrets handling
- Database migrations, schema changes, or destructive data transformations
- Public API contracts, external webhooks, or shared configuration schemas
- CI/CD pipelines, deployment manifests, installers, and runtime environment scripts

## Structure

Target layout (created phase by phase; see `docs/ARCHITECTURE.md`, section 6):

- `knowledge-base/`: Source corpus, read-only
- `src/rag_system/`: Application code (ports and adapters; `domain/` never imports SDKs)
- `web/`: Chat and metrics UI
- `configs/`: Settings and pricing
- `evals/`: Golden dataset and evaluation reports
- `tests/`: `unit/`, `integration/`, `contract/`
- `specs/`: Change specifications (`specs/<change>/{spec.md,tasks.md,handoff.md}`)
- `docs/adr/`: Architectural Decision Records (`NNNN-<slug>.md`)
- `GLOSSARY.md`: Project ubiquitous domain language

## Boundaries

- **Always:**
  - Triage every change into `Tier 1 | Tier 2 | Tier 3` using `## High-Risk Surfaces`.
  - Require `specs/<change>/spec.md` with `Status: Approved` before executing Tier 2/3 implementation tasks.
  - Keep work-unit commits reviewable (`<= 400` authored changed lines) with Conventional Commits.
  - When this repo tracks `docs/error-log.md` (or `ERRORES.md`), append an entry after resolving any non-trivial build, pipeline, infra, or runtime failure (root cause, fix, prevention; omit secrets/PII).
  - Apply the RBAC filter inside retrieval, through the single role-to-filter function. Every search requires a role.
  - Include the role in cache keys for any retrieved or generated content.
  - Use fakes for LLM calls in unit tests and CI; paid calls run only through explicit evaluation commands.
  - Report evaluation results as measured, including those that do not favor RAG.
- **Ask First:**
  - Paid API runs over the full golden dataset, any Sonnet evaluation run, or raising a budget limit.
  - Lowering an acceptance threshold or changing golden dataset answers.
  - Destructive database operations, production deployments, or external publishing (`git push`, PR creation, releases).
  - Modifying security/permission configs or shared environment state.
- **Never:**
  - Allow a reviewer/verifier subagent (`adversarial-verifier`) to edit source files.
  - Pass `--dangerously-skip-permissions` or `--yolo` to delegated CLI runs.
  - Modify files in `knowledge-base/`; its inconsistencies are intentional test cases.
  - Rely on prompts or the UI to enforce access control, or trust a role sent by the client.
  - Write `hr_confidential` content or raw queries to logs in plain text.
  - Commit secrets, tokens, or unverified test claims.
