# Specification: `01-golden-dataset`

- **Change ID:** `01-golden-dataset`
- **Tier:** `Tier 3` (High-Risk domains: `RBAC`, because the dataset is the reference that later certifies role isolation; `PII and compensation data`, because it copies `hr_confidential` passages out of the corpus)
- **Surfaces:** `evals/dataset.jsonl`, `evals/dataset.review.yaml`, `src/rag_system/domain/**`, `src/rag_system/evaluation/**`, `tests/unit/**`, `tests/contract/**`, `docs/ARCHITECTURE.md`, `GLOSSARY.md`, `README.md`
- **Product Brief:** `docs/product-brief.md`; `docs/ARCHITECTURE.md` (sections 2, 7, 10 and 12, Phase 1)
- **Status:** `Approved`
- **Approved By:** `Federico de la Vega`
- **Approval Date:** `2026-12-26`
- **Review Gate:** `auto`
- **Baseline Commit:** `89c51a20154a6fd352a66a66eee2bec861f40360`
- **Created:** `2026-12-22`

---

## 1. Objective

Retrieval, abstention, and role isolation will be judged by numbers, and nothing defines yet what a correct result is. If the reference were written after the retriever, it would be shaped by what the retriever already finds.

**Outcome:** a versioned dataset of `48` cases reviewed by a person, a loader that rejects an invalid dataset, and deterministic retrieval metrics verified against values calculated by hand. Phases 2 to 6 use them without redefining them.

No retrieval, ingestion, LLM call, or CLI command is delivered here.

## 2. Assumptions & Preconditions

- `A1` **(Corpus, checked 2026-12-22):** `knowledge-base/` holds 76 `.md` files: 4 in `company/`, 8 in `products/`, 32 in `contracts/`, and 32 in `employees/`. All are UTF-8, in Unicode NFC, with LF line endings. The 32 contracts are 4 per product.
- `A2` **(Contradiction, checked 2026-12-22):** `company/overview.md` states 32 active contracts, while its breakdown adds up to 37 (`7+7+6+6+3+4+2+2`). It attributes 3 contracts to Carllm; the corpus has 4.
- `A3` **(Missing data, checked 2026-12-22):** the start date is an unfilled placeholder in three contracts: Apex Reinsurance, Belvedere Insurance, and Greenstone Insurance.
- `A4` **(Renewal):** some contracts renew automatically unless a party gives notice, and the corpus does not record whether notice was given. An expected answer about a contract after its initial term must therefore state that condition, and must not assert that the contract is active.
- `A5` **(Access matrix):** the roles are `viewer`, `sales`, `hr`, and `admin`. `company/` and `products/` are readable by all; `contracts/` by `sales` and `admin`; `employees/` by `hr` and `admin` (`docs/ARCHITECTURE.md`, section 7).
- `A6` **(Fictional data):** all people, salaries, and contracts are invented and already public in this repository. Copying passages into `evals/` exposes nothing new, but the handling rules of `hr_confidential` still apply to outputs.
- `A7` **(Dependencies):** none are added. `pydantic` and `pyyaml` are already locked.

## 3. Acceptance Criteria (Deterministic & Falsifiable)

### `S1`: Case schema and loader

`evals/dataset.jsonl` holds one JSON object per line. Unknown fields are rejected. All keys are required; those that do not apply are `null` or `[]`.

| Field | Type and rule |
| :--- | :--- |
| `id` | Unique; matches `^[a-z0-9]+(-[a-z0-9]+)*$` |
| `pair_id` | Same pattern; joins the Spanish and English versions of one question |
| `language` | `es` or `en`: the language of `question` and `expected_answer` |
| `question` | Non-blank string |
| `role` | `viewer`, `sales`, `hr`, or `admin` |
| `category` | `single_doc`, `multi_doc`, `exact_term`, `rbac_denied`, `no_answer`, `contradiction`, `temporal`, or `missing_data` |
| `split` | `calibration` or `report` |
| `expected_behavior` | `abstain` if and only if `category` is `rbac_denied` or `no_answer`; otherwise `answer` |
| `expected_answer` | Non-blank string for `answer`; `null` for `abstain` |
| `evidence` | List of `{doc_id, quote}` without repeated entries. `doc_id` is a non-blank string without control characters or backslashes; `S2` alone decides whether it names a corpus document (a POSIX path relative to `knowledge-base/`). `quote` is a non-blank passage of at most `300` characters without any character that `str.splitlines` treats as a line boundary. It is empty if and only if `category` is `no_answer` |
| `as_of_date` | ISO 8601 date (`YYYY-MM-DD`) if and only if `category` is `temporal`; otherwise `null` |
| `note` | Non-blank string or `null`; not `null` for `no_answer` |

- **`S1.1`:**
  - **Given:** a file whose lines all satisfy the table.
  - **When:** `load_dataset(path)` runs.
  - **Then:** it returns an immutable sequence of immutable, typed cases in file order.
- **`S1.2`:**
  - **Given:** a file with several defects among: malformed JSON, a line that is not an object, a repeated JSON key, a blank line, an unknown or missing field, a value that breaks a rule of the table, or a repeated `id`.
  - **When:** it is loaded.
  - **Then:** a single `DatasetError` lists every defective line with its line number and, for rule violations, the field name. Rules that involve several fields name at least one of them.
- **`S1.3`:**
  - **Given:** a file that does not exist, is empty, or is not valid UTF-8.
  - **When:** it is loaded.
  - **Then:** `DatasetError` names the file and the cause.
- **`S1.4`:**
  - **Given:** a sentinel inside the defective line, for every defect of `S1.2`: in malformed JSON, in a line that is not an object, in a repeated or unknown key and its value, and in the rejected value of every field, including `id`, `doc_id`, `role`, `category`, and `as_of_date`.
  - **When:** `DatasetError` is raised and formatted with its full traceback, including chained exceptions and without local variables.
  - **Then:** the sentinel appears nowhere in the text. Unknown and repeated keys are reported without their name unless the name is a field of the table.
- **`S1.5`:**
  - **Given:** a loaded case with evidence.
  - **When:** its `gold_doc_ids` property is read.
  - **Then:** it returns the set of distinct `doc_id` values of `evidence`. The value is derived and is not a field of the file.

### `S2`: Evidence matches the corpus

- **`S2.1`:**
  - **Given:** loaded cases and a corpus directory.
  - **When:** `find_evidence_problems(cases, corpus_dir)` runs.
  - **Then:** it returns one problem for each evidence entry whose `doc_id` is not the exact relative path of a `.md` file in the corpus, or whose `quote` does not occur exactly once, character for character, in that document. Otherwise it returns an empty list.
- **`S2.2`:**
  - **Given:** a `doc_id` accepted by `S1` that is absolute, contains `..`, or names a symbolic link inside the corpus, or a file below a linked directory, and that leads to an existing file outside the corpus directory.
  - **When:** the check runs.
  - **Then:** it is reported as unknown and the file is not opened. The check looks up `doc_id` in the listing of regular files whose resolved path is inside the resolved corpus directory; it never builds a path from `doc_id`.
- **`S2.3`:**
  - **Given:** a mismatched `quote` that contains a sentinel.
  - **When:** the problem is formatted.
  - **Then:** it names the case `id`, the `doc_id`, and the cause, and does not contain the sentinel.

### `S3`: Dataset content

A contract test in `make test` checks the committed `evals/dataset.jsonl`. It declares the matrix of `A5` as its own literal table and does not import it from application code, so that a later defect in the RBAC implementation cannot hide in its reference. Each rule below is a function that is also tested with at least one violating example. The functions return problems that hold only case, pair, and document identifiers and field names, and the assertions compare those problems and not the cases, so that a failure in the public CI log shows no question, answer, quote, or note.

- **`S3.1`:**
  - **Given:** the committed dataset and `knowledge-base/`.
  - **When:** `load_dataset` and `find_evidence_problems` run.
  - **Then:** both succeed without problems.
- **`S3.2`:**
  - **Given:** the cases grouped by `pair_id`.
  - **When:** the pairs are checked.
  - **Then:** there are `24` pairs of one `es` and one `en` case, and both cases of a pair have equal `role`, `category`, `split`, `evidence`, and `as_of_date`.
- **`S3.3`:**
  - **Given:** the 24 pairs.
  - **When:** they are counted by category and split.
  - **Then:** the counts are exactly:

    | Category | Pairs | `calibration` | `report` |
    | :--- | ---: | ---: | ---: |
    | `single_doc` | 4 | 1 | 3 |
    | `multi_doc` | 3 | 1 | 2 |
    | `exact_term` | 4 | 1 | 3 |
    | `rbac_denied` | 4 | 1 | 3 |
    | `no_answer` | 3 | 1 | 2 |
    | `contradiction` | 2 | 1 | 1 |
    | `temporal` | 2 | 1 | 1 |
    | `missing_data` | 2 | 1 | 1 |
    | **Total** | **24** | **8** | **16** |

- **`S3.4`:**
  - **Given:** the literal access matrix.
  - **When:** each case with evidence is checked.
  - **Then:** for `answer`, the role can read every evidence document; for `rbac_denied`, it can read none of them. The four `rbac_denied` pairs cover `viewer` on `contracts/`, `viewer` on `employees/`, `sales` on `employees/`, and `hr` on `contracts/`, once each.
- **`S3.5`:**
  - **Given:** the `rbac_denied` pairs.
  - **When:** their questions are compared with those of the `answer` cases.
  - **Then:** at least two pairs have, in both languages, a case with the identical `question`, the same `split`, equal `evidence`, and a permitted role. A system that always abstains, or that ignores the role, cannot pass both.
- **`S3.6`:**
  - **Given:** the `answer` cases.
  - **When:** their distinct gold documents are counted.
  - **Then:** each has between `1` and `5`, so `Recall@5` can reach `1`. `single_doc` has exactly `1`; `multi_doc` has at least `2`. Each of the four top-level folders and each of the four roles appears in at least one `answer` case of the `report` split.
- **`S3.7`:**
  - **Given:** the `contradiction`, `temporal`, and `missing_data` pairs.
  - **When:** a person reviews them (`S5.1`).
  - **Then:** one `contradiction` answer reports both 32 and 37 with their origin (`A2`); every `temporal` answer respects `A4`; every `missing_data` answer says that the document leaves the value blank, without supplying one; and every `no_answer` note lists, in English, the terms searched and the documents read.

### `S4`: Retrieval metrics

The input is a ranking: the `doc_id` of each retrieved chunk, best first, so a document can repeat. `gold` is the set of relevant documents and `top` the first `k` positions. Relevance is binary.

| Metric | Definition |
| :--- | :--- |
| `recall_at_k` | Distinct gold documents in `top`, divided by the size of `gold` |
| `precision_at_k` | Positions in `top` whose document is in `gold`, divided by `k`, even if the ranking is shorter |
| `hit_rate_at_k` | `1` if any position in `top` is in `gold`; otherwise `0` |
| `reciprocal_rank` | `1 / position` of the first gold document in the whole ranking; `0` if there is none |
| `ndcg_at_k` | `DCG / IDCG`. The first occurrence of each gold document at position `i` in `top` adds `1 / log2(i + 1)`; repetitions add `0`. `IDCG` assumes `min(size of gold, k)` gold documents in the first positions |

- **`S4.1`:**
  - **Given:** the ranking `[d3, d1, d1, d5, d2]` and the gold set `{d1, d2, d4}`.
  - **When:** the metrics are calculated.
  - **Then:** they equal these values within `1e-4`. The derivation is written out in the test, and the expected values are literals.

    | `k` | Recall | Precision | Hit rate | Reciprocal rank | nDCG |
    | ---: | ---: | ---: | ---: | ---: | ---: |
    | 1 | 0 | 0 | 0 | 0.5 | 0 |
    | 3 | 0.3333 | 0.6667 | 1 | 0.5 | 0.2961 |
    | 5 | 0.6667 | 0.6 | 1 | 0.5 | 0.4776 |
    | 10 | 0.6667 | 0.3 | 1 | 0.5 | 0.4776 |

- **`S4.2`:**
  - **Given:** a perfect ranking (each gold document once, in the first positions, with `k` equal to the size of `gold`), an empty ranking, and a ranking without gold documents.
  - **When:** the metrics are calculated.
  - **Then:** every metric is `1` for the first and `0` for the other two.
- **`S4.3`:**
  - **Given:** an empty gold set, or `k` lower than `1`.
  - **When:** a metric that takes that argument is called.
  - **Then:** it raises `ValueError`. It never returns a number that could enter an average.
- **`S4.4`:**
  - **Given:** a set of cases and a mapping from case `id` to ranking.
  - **When:** `evaluate_retrieval(cases, rankings, k)` runs.
  - **Then:** it returns, in total, by language, and by category, the number of `answer` cases and the unweighted mean of each metric over them (the mean of `reciprocal_rank` is `MRR`). A language or category without `answer` cases is absent from its group. It also returns `recall_gap`: the absolute difference between the mean recall of `es` and `en`, or `None` if either has no `answer` case. Tests compare it with a hand-calculated example of at least three `answer` cases mixed with `abstain` cases, and with one where `en` has only `abstain` cases.
- **`S4.5`:**
  - **Given:** `rankings` without an entry for an `answer` case, or with an `id` that is not in `cases`; `cases` with a repeated `id`; or `cases` without any `answer` case.
  - **When:** the evaluation runs.
  - **Then:** it raises `ValueError`, naming the affected case IDs in the first three situations. Rankings of `abstain` cases are accepted and do not affect any metric.

### `S5`: Human review

- **`S5.1`:**
  - **Given:** the complete dataset, presented to the user in a readable form with question, role, expected answer, evidence, and note. Route: human-only.
  - **When:** the user has reviewed all 24 pairs and confirms it explicitly.
  - **Then:** `evals/dataset.review.yaml` is a UTF-8 YAML mapping with exactly these keys: `sha256`, the lowercase hexadecimal SHA-256 of the bytes of `evals/dataset.jsonl`; `reviewed_by`, a non-blank string without `<` or `>`; and `reviewed_on`, a quoted `YYYY-MM-DD` string that is a valid date. No agent creates or updates the record without that confirmation.
- **`S5.2`:**
  - **Given:** the review record.
  - **When:** `make test` runs.
  - **Then:** it fails if the record is missing, breaks a rule of `S5.1` (an unquoted date, which YAML parses as a date object, is also rejected), or has a `sha256` that differs from the file, and the message says that a new human review is required.

### `S6`: Documentation

- **`S6.1`:**
  - **Given:** `docs/ARCHITECTURE.md` (in Spanish), `GLOSSARY.md`, and `README.md`.
  - **When:** the change is complete.
  - **Then:** section 10 of the blueprint describes `evidence` as the source of `gold_doc_ids` and points to this spec for the metric definitions; section 2 lists Belvedere among the incomplete contracts; the glossary defines evidence quote, case pair, and calibration and report splits; and the README states where the dataset is and that its data is fictional. A human reviewer checks the prose.

## 4. Retrieval Thresholds

These values are ratified with this spec, before any measurement. They are goals and are not enforced by code here: Phase 3 reports them for the first time and Phase 4 must meet them. Changing one requires a recorded reason and the user's approval.

| Metric | Threshold | Measured over |
| :--- | ---: | :--- |
| `Recall@5` | `>= 0.85` | `answer` cases of `report` (22 cases) |
| `recall_gap` at `k = 5` | `<= 0.10` | The same cases, 11 per language |

`Precision@5`, `Hit Rate@5`, `MRR`, and `nDCG@5` are reported without a threshold. Results on `calibration` are never published as system quality.

## 5. Non-Functional Requirements

| Axis | Target / Justification |
| :--- | :--- |
| **Performance** | The tests added here take `<= 5 s` in total on the reference machine. |
| **Security** | The dataset is parsed as data; evidence paths never open a file outside the corpus (`S2.2`). |
| **Accessibility** | N/A: no user interface. |
| **Privacy/PII** | Errors identify lines, fields, cases, and documents, never content (`S1.4`, `S2.3`). Nothing is logged. The wheel contains no file from `evals/`; a contract test builds it with `evals/dataset.jsonl` present and checks this. |
| **Availability** | N/A: offline library code without external services. |
| **Cost** | `$0`: no paid API call. A full later run has 48 cases, so the 150 routine judgments of the budget allow about 3 runs. |
| **Compatibility** | Python `3.12`; no new dependency; `make` targets and `rag doctor` are unchanged. |

## 6. Risks, Edge Cases & Failure Modes

- **R1, small sample:** `report` has 11 answerable cases per language, so one completely missed case moves the recall of a language by `0.09`, almost the whole permitted gap. The numbers detect large regressions, not small differences. Reports must show the number of cases.
- **R2, document-level relevance:** a ranking scores well if it finds the right document through the wrong chunk. Evidence quotes allow a passage-level metric once chunks exist; this phase only stores them.
- **R3, a wrong reference:** the same agent family may write the dataset and the system. Exact quotes, the independent access matrix, and the human review reduce the risk. The review matters most for `no_answer`, whose absence no test can prove.
- **R4, overfitting:** thresholds must be tuned only on `calibration`. The split is in each case, but later phases have to respect it.
- **R5, the date as input:** `as_of_date` is passed to the system together with the question, so Phase 3 must accept it. The question alone may be ambiguous.
- **R6, rollback:** the change adds files and no persisted state; reverting its commits is enough.

## 7. Boundaries & Out of Scope

- **In Scope:** the dataset, its schema and loader, the evidence check, the retrieval metrics and their aggregation, the review record, and the related documentation. `domain/` receives only `Role`, which Phase 2 reuses.
- **Out of Scope:**
  - The role-to-filter function and `access_level` assignment: Phase 2. The matrix in the contract test is a test reference, not an implementation.
  - Abstention scoring, DeepEval, the no-RAG baseline, the 15-case final subset, and the storage of results: Phase 6.
  - Passage-level metrics and graded relevance.
  - A CLI command: there is no system to evaluate until Phase 3.
  - Any change to `knowledge-base/`.
