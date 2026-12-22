# Insurellm RAG

A bilingual (Spanish/English) retrieval-augmented generation system with role-based access control, verifiable citations, honest abstention, and measured quality and cost.

> **Status:** Design complete; implementation has not started. There is nothing to run yet.

## Goals

- Answer questions in Spanish or English over an English knowledge base.
- Enforce access control during retrieval, so restricted content never reaches the model.
- Cite the exact passage behind each answer, and abstain when evidence is missing.
- Compare RAG against a no-retrieval baseline on quality, latency, and cost, and publish the results either way.

## Planned stack

Python 3.12, FastAPI, Typer, Qdrant (dense and BM25 hybrid search), Anthropic API, DeepEval, React, and TypeScript.

## Documentation

- [Architecture and roadmap](docs/ARCHITECTURE.md) (Spanish)
- [Engineering rules and high-risk surfaces](AGENTS.md)
- [Glossary](GLOSSARY.md)

## Data

Insurellm is fictional, as are all people, salaries, and contracts in `knowledge-base/`. The corpus comes from Ed Donner's [LLM Engineering course repository](https://github.com/ed-donner/llm_engineering); see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## License

[MIT](LICENSE)
