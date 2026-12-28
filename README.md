# Insurellm RAG

A bilingual (Spanish/English) retrieval-augmented generation system with role-based access control, verifiable citations, honest abstention, and measured quality and cost.

> **Status:** Phase 3 (walking skeleton). `rag ask` answers Spanish and English questions with role-filtered dense search, native Anthropic citations, fail-closed abstention, and a hard USD budget cap. `rag eval-retrieval` measures deterministic IR metrics at `$0` LLM cost.

## Goals

- Answer questions in Spanish or English over an English knowledge base.
- Enforce access control during retrieval, so restricted content never reaches the model.
- Cite the exact passage behind each answer, and abstain when evidence is missing.
- Compare RAG against a no-retrieval baseline on quality, latency, and cost, and publish the results either way.

## Quickstart

You need Linux, [`uv`](https://docs.astral.sh/uv/), Docker with Compose, `git`, and `make`. `uv` installs Python 3.12 if it is missing. Set `ANTHROPIC_API_KEY` in `.env` when you want to run `rag ask`; `rag doctor`, `rag ingest`, and `rag eval-retrieval` do not need an API key. From the root of a clone:

```bash
make setup
cp .env.example .env
docker compose up -d --wait
make doctor
```

`make doctor` prints one `OK` line each for Python, the configuration, and Qdrant. If port `6333` is in use, change both `QDRANT_HOST_PORT` and `RAG_QDRANT__URL` in `.env`.

`docker compose down` stops Qdrant and keeps its data.

## Index the corpus

After the quickstart:

```bash
uv run rag download-models
uv run rag ingest
```

`rag download-models` downloads the embedding model once (about 490 MB) to `.models/` and verifies its hashes. Among the offline commands, it is the only one that contacts Hugging Face (`rag ask` contacts the Anthropic Messages API).

`rag ingest` indexes the 76 documents. The first run takes about a minute and a half on a CPU with 4 cores. Later runs process only the documents that changed, and an interrupted run is completed by the next one. The report shows the counts, the collection, and the index version.

The local Qdrant has no authentication, and the index contains the restricted documents. Keep its port on the loopback address.

## Ask questions & measure retrieval

Once indexed, ask a question in Spanish or English (defaults to least-privilege `--role viewer`):

```bash
uv run rag ask "¿Cuánto cuesta el plan básico de Carllm?"
uv run rag ask "What is the renewal term for TechDrive?" --role sales --as-of 2026-06-01
```

- **Role flag:** `--role` (`viewer`, `sales`, `hr`, `admin`) is a local operator demonstration flag, not authentication. The Phase 7 REST API will derive roles from verified server-side credentials.
- **Hard budget cap (`configs/pricing.yaml`):** `rag ask` checks cumulative spend in `.rag/cost_ledger.jsonl` (excluded by `.gitignore`) before every Anthropic call and blocks calls that exceed `budget.max_cost_per_query_usd` (`$0.05`) or `budget.max_budget_usd` (`$5.00`). Because the default ledger path is relative to the working directory, set `RAG_BUDGET__LEDGER_PATH` in `.env` to share one cap across multiple worktrees. `generation.timeout_seconds` is a per-operation `httpx` timeout, and `claude-haiku-5-5` emits default `thinking` blocks that count toward `generation.max_output_tokens` (`1024`).
- **Retrieval evaluation (`$0` LLM cost):**

```bash
uv run rag eval-retrieval --split all --k 5
```

This evaluates `calibration` and `report` separately against `evals/dataset.jsonl` and exits non-zero if any RBAC leak occurs or the index is empty.

## Development

| Command | Purpose |
| :--- | :--- |
| `make lint` | Style and strict type checks |
| `make fmt` | Format check (`make fmt-fix` applies the format) |
| `make test` | Tests that need neither Docker nor network access |
| `make test-diff` | Tests, with 90% coverage of the changed lines in `src/` |
| `make e2e` | Tests against the local Qdrant, which it starts |
| `uv run --no-sync pytest -m model` | Tests with the real model, which need its files and the local Qdrant |
| `make scan` | Secrets, security rules, and vulnerable dependencies |
| `make build` | Build the wheel |

CI runs the same targets.

## Planned stack

Python 3.12, FastAPI, Typer, Qdrant (dense and BM25 hybrid search), Anthropic API, DeepEval, React, and TypeScript.

## Documentation

- [Architecture and roadmap](docs/ARCHITECTURE.md) (Spanish)
- [Engineering rules and high-risk surfaces](AGENTS.md)
- [Glossary](GLOSSARY.md)

## Data

Insurellm is fictional, as are all people, salaries, and contracts in `knowledge-base/`. The corpus comes from Ed Donner's [LLM Engineering course repository](https://github.com/ed-donner/llm_engineering); see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

The bilingual golden evaluation dataset lives at `evals/dataset.jsonl` (48 cases / 24 ES-EN pairs). All questions, answers, and copied evidence quotes refer strictly to the fictional Insurellm data, and `evals/` is excluded from built wheels.

## License

[MIT](LICENSE)
