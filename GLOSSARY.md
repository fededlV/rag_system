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

- **Insurellm:** The fictional insurance technology company that the corpus describes. Its people, salaries, and contracts are invented.
- **Knowledge base (corpus):** The 76 English Markdown documents in `knowledge-base/`. They are read-only, and their inconsistencies are intentional test cases.
- **Document:** One file of the corpus, identified by its path (`doc_id`).
- **Chunk:** A fragment of a document that is indexed and retrieved as a unit. It inherits the access level of its document.
- **Fingerprint:** A hash of everything that determines the indexed points of a document: the texts of its chunks, its metadata with the access level, and the dense and sparse models. A different fingerprint means that the document must be indexed again.
- **Index version:** A hash of the fingerprints of all documents. Two indexes with the same version have the same content.
- **Access level:** The sensitivity of a document: `public`, `sales`, or `hr_confidential`.
- **Role:** What a user may read: `viewer`, `sales`, `hr`, or `admin`. In the HTTP API, the API key determines it, never the client. In the CLI, `--role` is a demonstration flag.
- **Role filter:** The Qdrant filter that a single function derives from the role. Every search requires it.
- **Dense search:** Search by the similarity of embeddings. It connects Spanish questions with English text.
- **Sparse search (BM25):** Search by exact terms, such as names, products, and amounts.
- **Hybrid search:** Dense and sparse search combined with RRF (Reciprocal Rank Fusion), which uses positions and not scores.
- **Reranker:** An optional model that reorders the retrieved chunks. It is off unless it measurably improves the results.
- **Citation:** A reference from an answer to the exact retrieved passage that supports it.
- **Abstention:** The explicit answer that there is not enough evidence. It does not reveal whether restricted content exists.
- **False abstention:** An abstention on a question that has an expected answer. It scores `0` in `answer_correctness`.
- **Evidence gate:** The check that decides, before any paid call, whether the retrieved evidence is enough to answer.
- **Golden dataset:** The reviewed questions with their expected documents, answers, and abstentions, used to measure the system.
- **Evidence quote:** A single-line verbatim passage (`<= 300` characters) copied from a corpus document (`{doc_id, quote}`) in the golden dataset; `gold_doc_ids` is derived from its distinct `doc_id` values.
- **Case pair:** Two golden dataset cases sharing a `pair_id` — one in Spanish (`es`) and one in English (`en`) — with identical `role`, `category`, `split`, `evidence`, and `as_of_date`, so language gaps compare the exact same questions.
- **Calibration and report splits:** The two disjoint partitions of the golden dataset. Thresholds and retrieval parameters may only be tuned on `calibration`; system quality metrics are reported exclusively on `report`.
- **Baseline without RAG:** The same questions answered with every permitted document in the prompt and no retrieval.
- **Cache write and cache read:** The first call with the documents of a role stores that prompt prefix in the cache of the API at a higher price. Later calls read it at a lower one.
- **Growth projection:** The calculated input cost of the baseline if the corpus were 2, 5, or 10 times as large. It is not a measurement.
- **Judge:** The model that scores generated answers. The *routine* judge is the model that generates the answers, and the *final* judge is a more capable one.
- **Judge metrics:** `faithfulness` (share of claims that the supplied passages support), `answer_relevancy` (share of statements that address the question), and `answer_correctness` (agreement with the expected answer).
- **Run (evaluation):** One execution of a selection of cases with one system. Its identity holds everything that must be equal to resume it or to compare it.
- **Scored/eligible:** The cases that a judge scored, out of those that it had to score. Below 90%, the metric is `INCOMPLETE`.
- **API key:** The credential of one client of the HTTP API, tied to one role. It is shown once, and only its digest is stored.
- **Key ID:** The public part of an API key. It identifies the key in the logs and in the command that revokes it.
- **Citation chip:** The numbered button under an answer of the web interface that opens one citation.
- **Evidence panel:** The part of the web interface that shows the document, section, access level, and exact passage of one citation.
- **Rejected key:** A key that the service stopped accepting while the web interface held it. Its conversation stays, but it cannot ask.
- **Query slot:** The right to run one query in the HTTP API. Without a free slot, a query is rejected and does not wait.
- **Problem details:** The JSON format of the errors of the HTTP API (RFC 9457). Its `code` identifies the error.
- **Reservation:** The estimated cost of a call, stored before it is sent. It is removed when the real cost is recorded, or when nothing was billed.
- **Stale reservation:** A reservation older than one hour, whose call may have been billed. Releasing it records its estimate as spend and does not restore the budget.
- **Trace:** The stored measurements of one question of `rag ask` or the HTTP API, without any text of it.
- **Cost guard:** The component that calculates the cost of each call and blocks calls that would exceed the budget.
- **`as_of_date`:** The reference date of a question whose answer depends on time, such as which contracts are active.
- **Correlation ID:** The identifier shared by every log line of one operation. In the HTTP API, it is the `request_id` of the answer.
