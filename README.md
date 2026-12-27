# Insurellm RAG

A bilingual (Spanish/English) retrieval-augmented generation system with role-based access control, verifiable citations, honest abstention, and measured quality and cost.

> **Status:** Phase 2 (ingestion). The corpus is indexed in a local Qdrant, and every search requires a role. Questions and answers on the command line arrive in Phase 3.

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

## Index the corpus

After the quickstart:

```bash
uv run rag download-models
uv run rag ingest
```

`rag download-models` downloads the embedding model once (about 490 MB) to `.models/` and verifies its hashes. It is the only `rag` command that needs internet access.

`rag ingest` indexes the 76 documents. The first run takes about a minute and a half on a CPU with 4 cores. Later runs process only the documents that changed, and an interrupted run is completed by the next one. The report shows the counts, the collection, and the index version.

The local Qdrant has no authentication, and the index contains the restricted documents. Keep its port on the loopback address.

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
