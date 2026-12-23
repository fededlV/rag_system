# ADR-0001: Initial Technology Stack & Runtime Boundaries

- **Status:** Accepted
- **Date:** 2026-12-22
- **Related Spec:** `specs/00-foundation/spec.md`

## Context

The system needs hybrid search with access control inside the query, typed contracts, and reproducible evaluation. It must run on a laptop with 4 cores, 14 GB of RAM, and no GPU, within a total budget of $5.00 for paid APIs. `docs/ARCHITECTURE.md` (sections 3 and 4) explains each choice in detail.

## Decision

- **Language / Runtime:** Python 3.12 only, managed with `uv` and a committed lock file.
- **Interfaces:** FastAPI for the REST API and Typer for the `rag` command. React, Vite, TypeScript, and Tailwind CSS for the web interface.
- **Persistence:** Qdrant in Docker for dense and BM25 sparse vectors. SQLite for evaluation history and traces.
- **Models:** the Anthropic API for generation and judging, and a local embedding model behind a port.
- **Configuration and logs:** Pydantic settings from YAML, `.env`, and the environment, and JSON logs from the standard library.
- **Quality:** `pytest`, `ruff`, `mypy --strict`, `gitleaks`, `pip-audit`, and GitHub Actions.
- **Task Runner (10-Verb Command Contract):** `make`. Local runs and CI use the same targets.
- **Boundaries:** ports and adapters. `domain/` never imports an SDK.

Each component arrives with its first consumer, so FastAPI, SQLite, the models, and the web interface are decided here but not installed yet.

## Alternatives Considered

1. **BM25 inside Qdrant (chosen) or a separate lexical index:** a second index would need its own synchronization and its own access filter, and two filters can diverge.
2. **Python 3.12 only (chosen) or several versions:** machine learning packages are slow to support new versions, and nothing here has to run on more than one.
3. **Local embeddings first (chosen) or a hosted service:** Anthropic has no embeddings endpoint, and a local model costs nothing while retrieval quality is still unknown. A hosted model can be compared later behind the same port.
4. **Standard library logging (chosen) or `structlog`:** the redaction rules must also cover third-party records, which already use the standard library.

## Consequences

- **Positive:** one store and one access filter for both searches, the same commands locally and in CI, and providers that can be replaced behind ports.
- **Negative / Risks:**
  - Docker is required for integration tests and local use.
  - The local Qdrant has no authentication, so it is published on loopback only. Any other deployment needs an API key and TLS under its own spec.
  - Embeddings on a CPU limit the size of the model. The larger model is adopted only if it measurably improves retrieval.
  - Linux is the only supported development platform.
