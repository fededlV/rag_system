# Product Brief

- **Project:** Insurellm RAG
- **Owner:** Federico de la Vega
- **Date:** 2026-12-22
- **Source:** [`ARCHITECTURE.md`](ARCHITECTURE.md) (Spanish) holds the full design. If the two disagree, that document wins.

## 1. Problem Statement & Target Users

- **Who:** employees of the fictional company Insurellm (general staff, sales, and human resources), who ask in Spanish or English. The project is also a public portfolio piece, so its second audience is the engineers who review it.
- **Problem:** the answers are spread over 76 English Markdown documents. Some hold salaries or contract terms that not everyone may read, and some contradict each other. A plain chatbot can leak restricted data, invent figures, or answer without a source.
- **Why Now:** the whole corpus fits in the context of a current low-cost model. Whether retrieval is still worth its complexity is an open question, and this project measures it.

## 2. Jobs To Be Done (JTBD)

- When I need a fact about a product or a contract, I want to ask in my own language, so I can get an answer without searching English documents.
- When I receive an answer, I want to see the exact passage behind it, so I can check it before I use it.
- When the evidence is missing or I may not read it, I want the system to abstain, so I do not act on an invented answer.
- When I maintain the system, I want quality, latency, and cost measured on every version, so I can tell whether a change is an improvement.

## 3. Success Metrics (Measurable)

There is no baseline yet: the first measurement comes with Phase 3, and the comparison without retrieval with Phase 6. The targets are provisional until the spec of each phase ratifies them.

| Metric | Target | Type |
| :--- | :--- | :--- |
| Unauthorized chunks retrieved | `0` | Blocking |
| Citations that point to a retrieved chunk | `100%` | Blocking |
| `Recall@5` | `>= 0.85` | Goal |
| Difference in `Recall@5` between Spanish and English | `<= 0.10` | Goal |
| Correct abstention | `>= 0.90` | Goal |
| Faithfulness | `>= 0.85` | Goal |

## 4. Scope (MVP vs Non-Goals)

- **In Scope (MVP):** the walking skeleton of Phase 3. A question in Spanish or English on the command line gets an answer with valid citations, role-based retrieval, basic abstention, and a hard spending limit.
- **After the MVP:** hybrid retrieval, full resilience and cost control, the evaluation suite, the REST API, and the web interface.
- **Non-Goals:** real personal data, changes to the source corpus, model training or fine-tuning, and a production deployment with real users.

## 5. Prioritization (MoSCoW)

There are no RICE scores, because reach and effort have not been estimated.

| Capability | MoSCoW | Phase |
| :--- | :---: | :---: |
| Golden dataset and retrieval metrics | Must | 1 |
| Ingestion with role-based access control | Must | 2 |
| Cited answers, abstention, and a hard spending limit | Must | 3 |
| Hybrid retrieval in both languages | Should | 4 |
| Retries, circuit breaker, cache, and calibrated abstention | Should | 5 |
| Evaluation suite and comparison without retrieval | Must | 6 |
| REST API with authentication | Should | 7 |
| Web chat and metrics dashboard | Should | 8 |
| Reranker | Could | 4 |

## 6. Key Risks & Non-Functional Requirements (NFRs)

- **Leak of restricted content:** the role filter is applied inside retrieval, by a single function. Prompts and the interface never enforce access.
- **Prompt injection through documents:** retrieved text is handled as untrusted data.
- **Overspending:** the total budget is `$5.00`, with `$2.50` planned. The estimate is provisional until a measured pilot replaces it.
- **Retrieval may not beat the baseline:** the comparison is published either way.
- **Privacy:** log fields are redacted unless they are explicitly allowed.
- **Latency:** `p50` and `p95` are recorded per stage. No target is set before the first measurement.
