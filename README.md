# Insurellm RAG

A bilingual (Spanish/English) retrieval-augmented generation system with role-based access control, verifiable citations, honest abstention, and measured quality and cost.

> **Status:** Phase 0 (foundation). The environment, the configuration, a local Qdrant, and the checks work. Questions and answers arrive in later phases.

## Goals

- Answer questions in Spanish or English over an English knowledge base.
- Enforce access control during retrieval, so restricted content never reaches the model.
- Cite the exact passage behind each answer, and abstain when evidence is missing.
- Compare RAG against a no-retrieval baseline on quality, latency, and cost, and publish the results either way.

## Quickstart

You need Linux, [`uv`](https://docs.astral.sh/uv/), Docker with Compose, `git`, and `make`. `uv` installs Python 3.12 if it is missing. No API key is needed yet. From the root of a clone:

```bash
make setup
cp .env.example .env
docker compose up -d --wait
make doctor
```

`make doctor` prints one `OK` line each for Python, the configuration, and Qdrant. If port `6333` is in use, change both `QDRANT_HOST_PORT` and `RAG_QDRANT__URL` in `.env`.

`docker compose down` stops Qdrant and keeps its data.

## Development

| Command | Purpose |
| :--- | :--- |
| `make lint` | Style and strict type checks |
| `make fmt` | Format check (`make fmt-fix` applies the format) |
| `make test` | Tests that need neither Docker nor network access |
| `make test-diff` | Tests, with 90% coverage of the changed lines in `src/` |
| `make e2e` | Tests against the local Qdrant, which it starts |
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
