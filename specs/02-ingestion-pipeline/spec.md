# Specification: `02-ingestion-pipeline`

- **Change ID:** `02-ingestion-pipeline`
- **Tier:** `Tier 3` (High-Risk Surfaces: `src/rag_system/security/**`, `src/rag_system/ingestion/metadata.py`, `src/rag_system/retrieval/dense.py`, `src/rag_system/domain/ports.py`; domains: `RBAC`, `PII and compensation data`, shared configuration schemas)
- **Surfaces:** `src/rag_system/domain/**`, `src/rag_system/security/**`, `src/rag_system/ingestion/**`, `src/rag_system/retrieval/**`, `src/rag_system/cli/**`, `src/rag_system/config.py`, `configs/settings.yaml`, `pyproject.toml`, `uv.lock`, `.env.example`, `.gitignore`, `Makefile`, `tests/**`, `docs/ARCHITECTURE.md`, `docs/adr/0002-ingestion-state-and-embedding-runtime.md`, `AGENTS.md`, `GLOSSARY.md`, `README.md`
- **Product Brief:** `docs/product-brief.md`; `docs/ARCHITECTURE.md` (sections 3, 7, 8 and 12, Phase 2)
- **Status:** `Approved`
- **Approved By:** `Federico de la Vega`
- **Approval Date:** `2026-12-27`
- **Review Gate:** `auto`
- **Baseline Commit:** `d9e7a0aed85f0054579caaf2489b49969a7f2627`
- **Created:** `2026-12-26`

---

## 1. Objective

Nothing can be retrieved yet. The corpus mixes public pages, contract terms, and salaries, so it must not enter an index before access control exists in the same query that reads it.

**Outcome:** `rag ingest` indexes the 76 documents in Qdrant as chunks with an access level, a dense vector, and a sparse vector. A second run embeds nothing. The only way to read chunk content is a search that requires a role, and that restriction is proven against a real Qdrant for all four roles.

No question is answered here: there is no query processing, fusion, LLM call, or retrieval measurement.

## 2. Assumptions & Preconditions

All were checked on 2026-12-26.

- `A1` **(Corpus):** the 76 files are UTF-8 with LF endings. Every file starts with a `#` heading, no path is a symbolic link, headings go no deeper than `###`, and there are no fenced code blocks. 38 files have two `#` headings, such as `# HR Record` followed by `# Alex Chen`.
- `A2` **(Sizes, tokens of the E5 tokenizer):** splitting at headings gives 521 sections, median 89, maximum 1369; 25 exceed 400. The longest line has 141.
- `A3` **(Contract dates):** 29 contracts state a date, under `Contract Date`, `Effective Date`, `Agreement Effective Date`, or in a sentence (Pinnacle, Stellar). Apex Reinsurance, Belvedere Insurance, and Greenstone Insurance hold placeholders.
- `A4` **(Evidence):** 4 of the 43 distinct evidence quotes of the golden dataset are heading lines.
- `A5` **(Access matrix):** `viewer` reads `public`; `sales` reads `public` and `sales`; `hr` reads `public` and `hr_confidential`; `admin` reads all three. `company/` and `products/` are `public`, `contracts/` is `sales`, `employees/` is `hr_confidential`.
- `A6` **(Dense model):** `intfloat/multilingual-e5-small` publishes an ONNX file at revision `614241f622f53c4eeff9890bdc4f31cfecc418b3` (MIT, 465 MB). `onnxruntime` and `tokenizers` run it without network access and without PyTorch.
- `A7` **(Speed):** on the reference machine (4 cores, no GPU), an unsorted sixth of the sections took 39 s to embed with a peak of 1.3 GB of memory.
- `A8` **(Sparse model):** the pinned Qdrant `1.20.4` calculates BM25 vectors itself: it accepts a text with the model `qdrant/bm25`, for points and for queries, and applies the payload filter to them. No client library or model file is needed.
- `A9` **(Vulnerabilities):** FastEmbed, the library first considered, requires `pillow`, whose newest version has an advisory without a fix (`GHSA-rr9w-vmjp-9cg9`) and would fail `make scan`. `pip-audit` finds nothing in `qdrant-client`, `onnxruntime`, `tokenizers`, `numpy`, and their dependencies.
- `A10` **(Shared Qdrant):** every worktree and clone uses the same local Qdrant (`docker-compose.yml`), and its volume can be deleted by hand.

## 3. Acceptance Criteria (Deterministic & Falsifiable)

"The literal matrix" is `A5` written as a table in the tests, never imported from application code.

### `S1`: Loader

- **`S1.1`:**
  - **Given:** `knowledge-base/`.
  - **When:** `load_corpus(corpus_dir)` runs.
  - **Then:** it returns 76 immutable documents ordered by `doc_id`, each with its POSIX path relative to the corpus as `doc_id`, its text, and the SHA-256 of its bytes as `content_hash`. The set of `doc_id` values equals the one that the golden dataset check accepts.
- **`S1.2`:**
  - **Given:** a corpus directory that does not exist, is itself a symbolic link, or holds no `.md` file; or that contains a symbolic link to a file or directory, an entry that cannot be read, or a `.md` file that is not valid UTF-8, does not start with a `# ` line, has a `#`, `##`, or `###` heading without text, or has only headings and blank lines.
  - **When:** it is loaded.
  - **Then:** `CorpusError` names every offending path and its cause, and never the content. The walk does not follow links, so nothing outside the directory is read or named. An empty directory is an error so that a wrong path cannot purge the index.

### `S2`: Metadata and access level

- **`S2.1`:**
  - **Given:** the corpus.
  - **When:** `extract_metadata(document)` runs on each document.
  - **Then:** the access level of all 76 equals the literal matrix.
- **`S2.2`:**
  - **Given:** a document outside the four known top-level folders: in the root, in an unknown folder, or in one that differs only in case.
  - **When:** its metadata is extracted.
  - **Then:** it raises `CorpusError` with the `doc_id`. No default access level exists.
- **`S2.3`:**
  - **Given:** the corpus.
  - **When:** the other fields are extracted.
  - **Then:** they follow this table, and a field that cannot be extracted is `None`, never a guess or a placeholder.

    | Field | `company` | `product` | `contract` | `employee` |
    | :--- | :--- | :--- | :--- | :--- |
    | `doc_type` (one per folder) | `company` | `product` | `contract` | `employee` |
    | `entity` | `None` | product name | client name | person's name |
    | `product` | `None` | product name | one of the 8 product names, without a suffix | `None` |
    | `contract_date` | `None` | `None` | ISO 8601 date or `None` | `None` |

- **`S2.4`:**
  - **Given:** a literal table in the tests with the client, product, and date of the 32 contracts.
  - **When:** it is compared with the extracted metadata.
  - **Then:** all match: 32 clients, 4 contracts for each of the 8 products, 29 dates, and `None` for the three contracts of `A3`. ConnectInsure has `2025-02-28`, its contract date, and not `2025-03-01`, when its service starts.

### `S3`: Chunker

A section starts at a `#`, `##`, or `###` line and ends before the next one. `max_tokens` (`400`) and `overlap_tokens` (`40`) come from the settings, and tokens are counted with the tokenizer of the embedding model.

- **`S3.1`:**
  - **Given:** a document.
  - **When:** it is split.
  - **Then:** no chunk holds body text of two sections. A section without a body creates no chunk of its own: before any division by size, its heading line is added to the start of the next section with a body or, if none follows, to the end of the last one. The chunk belongs to the section with the body.
  - **And:** `section` is the path of `##` and `###` headings of that section, joined with ` > `, such as `Terms > Duration`. A heading replaces any previous one of the same or a deeper level. For a body directly under a `#` heading, `section` is the text of that heading. It is therefore never empty.
- **`S3.2`:**
  - **Given:** a section whose text exceeds `max_tokens`.
  - **When:** it is split.
  - **Then:** it is divided between lines, no chunk exceeds `max_tokens`, and each chunk after the first of a section starts with the longest run of whole final lines of the previous one that fits in `overlap_tokens` and leaves room for at least one new line. Only a line that alone exceeds `max_tokens` is divided, between words, and a word that alone exceeds it raises `CorpusError`, which names the `doc_id` and the limit but not the word.
- **`S3.3`:**
  - **Given:** the corpus.
  - **When:** it is split.
  - **Then:** every non-blank line of each document appears verbatim in at least one of its chunks, and every evidence quote of `evals/dataset.jsonl` lies entirely inside a single chunk of its document.
- **`S3.4`:**
  - **Given:** a chunk.
  - **When:** its indexed text is built.
  - **Then:** it is one context line followed by the unmodified chunk text. The line is `[type=contract | product=Carllm | client=TechDrive Insurance | section=Renewal]`, where the entity label is `client` for contracts, `employee` for employees, and absent for the other types, and fields that are `None` are omitted. The stored `text` does not contain this line, so a citation can quote the source exactly.
- **`S3.5`:**
  - **Given:** a chunk whose complete dense input (E5 prefix, context line, text, and special tokens) exceeds 512 tokens.
  - **When:** ingestion prepares it.
  - **Then:** `CorpusError` names the `doc_id` and the limit, and nothing is written, because every document is checked before the first write (`S7.6`). The model never truncates silently. No chunk of the corpus triggers this with the committed settings.
- **`S3.6`:**
  - **Given:** the same document and settings.
  - **When:** it is split twice.
  - **Then:** the chunks are equal, including their identifiers.

### `S4`: Embeddings

- **`S4.1`:**
  - **Given:** the port `Embedder` and its local adapter.
  - **When:** documents or queries are embedded, each with its own method.
  - **Then:** the adapter adds `passage: ` or `query: ` itself and returns 384 values with an L2 norm of `1` within `1e-3`. The vector of a text is the same within `1e-4` alone and in a batch with longer texts.
- **`S4.2`:**
  - **Given:** the command `rag download-models`.
  - **When:** it runs with network access.
  - **Then:** it stores these files, from the `onnx/` directory of the revision in `A6`, in `<embedding.cache_dir>/<revision>/`, and exits `0`. A second run verifies the hashes and downloads nothing. If a file is missing or its hash differs, the command replaces the whole directory. It is the only command that contacts Hugging Face.

    | File | SHA-256 |
    | :--- | :--- |
    | `model.onnx` | `ca456c06b3a9505ddfd9131408916dd79290368331e7d76bb621f1cba6bc8665` |
    | `tokenizer.json` | `0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39` |

- **`S4.3`:**
  - **Given:** an invalid configuration; or a network failure, an interruption, a disk error, or a file whose hash differs.
  - **When:** `rag download-models` runs.
  - **Then:** it exits `2` for the first, before any request, and `1` for the others, with the cause and without a traceback. Files are downloaded to a temporary directory inside `cache_dir`, verified, and then installed with one rename of the directory, after removing a damaged one, so a partial download is never used. Logs and warnings follow the stderr rule of `S8.2`.
- **`S4.4`:**
  - **Given:** model files that are missing, or that cannot be loaded because they are damaged.
  - **When:** `rag ingest` runs.
  - **Then:** it exits `1`, names `rag download-models`, without a traceback, and does not attempt a download or write to Qdrant. The model is loaded before the first write of a run that has something to embed.
- **`S4.5`:**
  - **Given:** the real model and the Spanish question `¿Cuánto cuesta el plan básico de Carllm?`.
  - **When:** it is compared with the passages `Carllm Basic Tier: $1,000/month` and `Core Values: innovation and integrity`.
  - **Then:** the similarity with the first is higher by at least `0.05` (measured: `0.86` and `0.74`). This checks the prefixes, pooling, and tokenizer, not retrieval quality.

### `S5`: Role filter and search

- **`S5.1`:**
  - **Given:** `role_filter(role)` in `security/rbac.py`, the only function that translates a role into a Qdrant filter.
  - **When:** it is called with each role, and with a value that is not a `Role`, including the string `"admin"` and `None`.
  - **Then:** each role gives a condition that requires `access_level` to be one of its levels in the literal matrix, `admin` included, so that a point without a level matches no role. Any other value raises `TypeError`.
- **`S5.2`:**
  - **Given:** the `VectorStore` port.
  - **When:** its public methods are inspected.
  - **Then:** the only one that returns chunk content is `search(query, role, limit)`, where `role` is required and has no default. The query is a dense vector or a text for BM25, and both use the same filter. The state method that ingestion needs returns only the set of point IDs stored for each `doc_id`.
- **`S5.3`:**
  - **Given:** a real Qdrant with the 76 documents, indexed with a fake dense encoder, plus one point without `access_level`.
  - **When:** each role searches with a dense vector, and with a BM25 text whose terms occur in the context line of every chunk, with a `limit` above the number of points.
  - **Then:** the set of `doc_id` values returned is exactly the set that the literal matrix allows: 12 documents for `viewer`, 44 for `sales`, 44 for `hr`, and 76 for `admin`. The point without a level is never returned.
- **`S5.4`:**
  - **Given:** a search with `limit` 5 as `viewer`, where the best 20 matches are `hr_confidential`.
  - **When:** it runs with each type of query.
  - **Then:** it returns 5 `public` chunks, which proves that the filter acts before the limit.
- **`S5.5`:**
  - **Given:** `limit` lower than `1`, or a collection that does not exist.
  - **When:** a search runs.
  - **Then:** it raises `ValueError` for the first and `VectorStoreError` for the second. It never returns an empty result that looks like missing evidence.

### `S6`: Collection and stored points

- **`S6.1`:**
  - **Given:** the default settings and no collection.
  - **When:** ingestion runs.
  - **Then:** it creates `insurellm_multilingual_e5_small_384` with a vector named `dense` of size 384 and cosine distance, a sparse vector named `sparse` with the `IDF` modifier, and keyword indexes on `access_level` and `doc_id`. If a previous run stopped before creating an index, the next one creates it.
- **`S6.2`:**
  - **Given:** a collection of that name with other vector names, size, distance, or modifier.
  - **When:** ingestion runs.
  - **Then:** it exits `1`, names the collection and the difference, and changes nothing. No command deletes a collection.
- **`S6.3`:**
  - **Given:** an indexed chunk.
  - **When:** its point is read directly from Qdrant.
  - **Then:** its payload has exactly these keys: `chunk_id`, `doc_id`, `doc_type`, `entity`, `product`, `contract_date`, `section`, `language` (`en`), `access_level`, `content_hash`, `fingerprint`, `chunk_index`, `token_count`, `embedding_model`, and `text`. Fields without a value are `null`.
  - **And:** `token_count` counts the tokens of `text` without special tokens; `embedding_model` is the string `<name>@<revision>`; `chunk_index` starts at `0` in each document; and `chunk_id` equals the point ID, the UUIDv5 with namespace `uuid.NAMESPACE_URL` of `rag-system:<doc_id>:<fingerprint>:<chunk_index>`.
- **`S6.4`:**
  - **Given:** the texts sent to the encoders for a chunk.
  - **When:** they are compared.
  - **Then:** both the dense encoder and `qdrant/bm25` receive the indexed text of `S3.4`; only the dense one receives the prefix. The BM25 options (`language=english`, `k=1.2`, `b=0.75`, `avg_len=256`) are sent explicitly, and a BM25 search sends the same ones, from a single definition.

### `S7`: Idempotent ingestion

The `fingerprint` of a document is a SHA-256 over everything that determines its points: for each chunk, the indexed text and the payload (without `fingerprint` and `chunk_id`), plus the identity of the dense model (name and revision) and of BM25 (name and options). Because each point ID derives from the fingerprint and the index, a document is **current** if and only if the set of point IDs stored for its `doc_id` equals the expected set. The state is read from Qdrant; there is no local manifest (`docs/adr/0002-ingestion-state-and-embedding-runtime.md`).

- **`S7.1`:**
  - **Given:** an empty collection.
  - **When:** ingestion runs on the corpus.
  - **Then:** the 76 documents are current, and the report says `added=76 updated=0 removed=0 unchanged=0` with the number of chunks and of embedded chunks, which are equal.
- **`S7.2`:**
  - **Given:** the result of `S7.1`.
  - **When:** ingestion runs again.
  - **Then:** the report says `unchanged=76` and `embedded=0`, the dense encoder receives no text, the ONNX session is not created, and no write reaches Qdrant.
- **`S7.3`:**
  - **Given:** an indexed copy of the corpus in which one document is modified, one is added, and one is deleted.
  - **When:** ingestion runs.
  - **Then:** the report says `added=1 updated=1 removed=1 unchanged=74`, only the chunks of the first two are embedded, and no point of the old version or of the deleted document remains.
- **`S7.4`:**
  - **Given:** an indexed corpus and a change in only one of: `max_tokens`, the access level assigned to a document, the revision of the dense model, or a BM25 option.
  - **When:** ingestion runs.
  - **Then:** every document whose fingerprint changes is updated, without a version number that a person must remember to increase.
- **`S7.5`:**
  - **Given:** a run interrupted after any single write to Qdrant.
  - **When:** ingestion runs again.
  - **Then:** the stored points and `index_version` equal those of an uninterrupted run. The counts of the report describe only the work of the second run.
- **`S7.6`:**
  - **Given:** a run that removes, updates, and adds documents.
  - **When:** the order of operations is recorded.
  - **Then:** all documents are loaded, split, and checked against the limit of `S3.5` before the first write. Removals come first. For an updated document, its new vectors are calculated, its old points are deleted, and the new ones are inserted. A document can therefore be missing for a moment, but text with an outdated access level is never searchable next to its replacement.

### `S8`: Command `rag ingest`

- **`S8.1`:**
  - **Given:** valid settings, downloaded models, and a healthy Qdrant.
  - **When:** `rag ingest` runs.
  - **Then:** it exits `0` and prints to stdout the counts of `S7`, the metadata coverage of the contracts (`entity=32/32 product=32/32 contract_date=29/32`), the collection name, and `index_version`: a SHA-256 over the sorted pairs of `doc_id` and fingerprint, equal for equal indexes.
- **`S8.2`:**
  - **Given:** an invalid configuration, including each limit of `S8.5`; a corpus error; or a Qdrant that is stopped, does not answer in time, or fails.
  - **When:** it runs.
  - **Then:** it exits `2` for the first and `1` for the others, with the cause and a suggested command on stderr, without a traceback. A corpus error writes nothing.
  - **And:** the command configures the redacting JSON logs of Phase 0 with `log_level` and sends the warnings of libraries to them, so stderr never holds the raw text of a library. Below `WARNING`, records of other libraries are written only if `log_level` is `DEBUG`. A successful run with the committed settings writes nothing to stderr.
- **`S8.3`:**
  - **Given:** a corpus with a sentinel in a salary line, and each failure of `S8.2`, plus a rejection by Qdrant whose response repeats the sentinel.
  - **When:** the command runs with `RAG_LOG_LEVEL=DEBUG`.
  - **Then:** the sentinel is absent from stdout and stderr, including the logs of `httpx` and the Qdrant client.
- **`S8.4`:**
  - **Given:** `HTTP_PROXY`, `HTTPS_PROXY`, and `ALL_PROXY` pointing to a local listener.
  - **When:** ingestion and search run.
  - **Then:** the listener receives no connection, and the process connects only to the configured Qdrant.

- **`S8.5`:**
  - **Given:** these new settings, with their value in `configs/settings.yaml`. Each can be changed with its `RAG_` variable, such as `RAG_CHUNKING__MAX_TOKENS`.

    | Key | Value | Rule |
    | :--- | :--- | :--- |
    | `corpus_dir` | `knowledge-base` | Path, not blank; `S1.2` checks that it exists |
    | `chunking.max_tokens` | `400` | Integer from `1` to `512` |
    | `chunking.overlap_tokens` | `40` | Integer from `0`, lower than `max_tokens` |
    | `embedding.cache_dir` | `.models` | Path, not blank; `.gitignore` excludes `.models/` |
    | `qdrant.collection_prefix` | `insurellm` | Matches `^[a-z][a-z0-9_]*$` |

  - **When:** settings are loaded with a missing key or a value that breaks a rule.
  - **Then:** `SettingsError` names the key and its origin, and not the value, as in Phase 0. If `overlap_tokens` is not lower than `max_tokens`, it names both keys, each with its own origin.

### `S9`: Checks and documentation

- **`S9.1`:**
  - **Given:** `make test` and `make e2e` on a machine without the model files, such as CI.
  - **When:** they run.
  - **Then:** both pass with a fake dense encoder and a fake tokenizer, without downloading a model. Every integration test not marked `model` gets an empty temporary `embedding.cache_dir` by default, so a test that needs the real files also fails on a machine that has them. `make e2e` creates its own collections with a unique prefix, deletes only those, and leaves the development collection unchanged.
- **`S9.2`:**
  - **Given:** the tests that need the real model (`S3.3`, `S3.5`, `S4.1`, `S4.5`, and the time limits of `rag ingest`), marked `model`.
  - **When:** `make test`, `make test-diff`, and `make e2e` run.
  - **Then:** they are deselected, not reported as skipped. `uv run --no-sync pytest -m model` runs them and fails if the files are missing. The time limits use a temporary collection that the test deletes, never the development one. Its output is part of the audit evidence.
- **`S9.3`:**
  - **Given:** `docs/ARCHITECTURE.md` (in Spanish), `AGENTS.md`, `GLOSSARY.md`, `README.md`, and ADR-0002.
  - **When:** the change is complete.
  - **Then:** the blueprint replaces the local manifest with the state in Qdrant, removes the `SparseEncoder` port and `retrieval/sparse.py` in favor of BM25 in the server, says that long sections are divided between lines, describes the payload of `S6.3`, and moves `reindex` to Phase 4; `AGENTS.md` lists `src/rag_system/retrieval/qdrant_store.py` as a high-risk surface; the glossary defines fingerprint and index version; and the README explains `rag download-models` and `rag ingest`. A human reviewer checks the prose.

## 4. Non-Functional Requirements

| Axis | Target / Justification |
| :--- | :--- |
| **Performance** | On the reference machine, a full `rag ingest` takes `<= 6 min` and a run without changes `<= 20 s`. The tests added to `make test` take `<= 10 s`, and those added to `make e2e` `<= 60 s`. |
| **Memory** | The peak resident memory of a full ingestion is `<= 2 GB`. |
| **Security** | One role filter for every search (`S5`); unknown folders and missing levels fail closed (`S2.2`, `S5.1`); model files are pinned by revision and hash (`S4.2`). |
| **Accessibility** | N/A: no user interface beyond plain text output. |
| **Privacy/PII** | No corpus text in output or logs (`S8.3`). Embedding is local, and content is sent only to the configured Qdrant (`S8.4`). File names, including those of employees, may appear in errors, as in Phase 1. |
| **Availability** | Every Qdrant request uses `qdrant.timeout_seconds`. It limits each network operation, not the whole command, and the client may round it up to a whole second. There are no automatic retries: running the command again is safe (`S7.5`). |
| **Cost** | `$0`: no paid API. About 200 MB of packages and 465 MB of model files. |
| **Compatibility** | Python `3.12`. New dependencies: `qdrant-client`, `onnxruntime`, `tokenizers`, and `numpy`; `make scan` passes without new exceptions. `rag doctor`, the `make` verbs, and the CI workflow keep their contract. |

## 5. Risks, Edge Cases & Failure Modes

- **R1, unauthenticated Qdrant:** a process on the same machine can read the collection without a role. The port is published on loopback only, and the data is fictional. A deployment needs credentials under its own spec.
- **R2, role as an argument:** `search` trusts the `Role` it receives. Deriving it from a verified credential belongs to Phase 7.
- **R3, concurrent runs:** two simultaneous ingestions of different corpora or settings (`A10`) can overwrite each other. The next run repairs the index, so there is no lock.
- **R4, wrong corpus path:** a directory with other valid documents would replace the index. The report shows the number removed, and the index can be rebuilt from the repository.
- **R5, short chunks:** many sections are short and may rank poorly. Merging them would be tuning without a measurement; Phase 3 measures first.
- **R6, English terms:** BM25 uses English stemming, because the corpus is in English. Spanish queries depend on the dense vector until Phase 4.
- **R7, BM25 in the server:** another Qdrant version could divide text into terms differently, and the fingerprint does not include the server version. The image is pinned; a change of image must rebuild the collection.
- **R8, BM25 scores:** Qdrant calculates the frequency of terms over the whole collection, so documents that a role cannot read change the scores, and possibly the order, of those that it can (verified on `1.20.4`). No restricted content is returned, but a score could hint that a term exists in it. Raw BM25 scores must not be shown to users; the specs of Phases 4, 7, and 8 must respect this. One collection per access level would avoid it, at the cost of the single filter.
- **R9, rollback:** reverting the commits is enough for the code. The collection can remain or be deleted by hand.

## 6. Boundaries & Out of Scope

- **In Scope:** loader, metadata, chunker, the local dense encoder, BM25 vectors, the role filter, the Qdrant adapter with a filtered dense or BM25 search, idempotent ingestion, and the commands `rag ingest` and `rag download-models`.
- **Out of Scope:**
  - The `ask` command, abstention, and the first retrieval measurement: Phase 3.
  - RRF fusion, query expansion, `bge-m3`, `--embedder`, `rag reindex`, and BM25 tuning: Phase 4. With one model, the fingerprint already covers reindexing.
  - Retries and circuit breaker: Phase 5. Authentication: Phase 7.
  - Defenses against instructions inside documents: they belong to the prompt, in Phase 3.
  - Any change to `knowledge-base/` or `evals/`.
