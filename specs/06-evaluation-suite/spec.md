# Specification: `06-evaluation-suite`

- **Change ID:** `06-evaluation-suite`
- **Tier:** `Tier 3` (High-Risk Surfaces: `src/rag_system/observability/**`, `src/rag_system/generation/anthropic_client.py`, `configs/pricing.yaml`; domains: `RBAC`, `PII and compensation data`, `Cost control`, `Untrusted content`, shared configuration schemas)
- **Surfaces:** `pyproject.toml`, `uv.lock`, `configs/settings.yaml`, `configs/pricing.yaml`, `src/rag_system/config.py`, `src/rag_system/domain/errors.py`, `src/rag_system/domain/models.py`, `src/rag_system/generation/anthropic_client.py`, `src/rag_system/generation/anthropic_transport.py`, `src/rag_system/generation/prompts.py`, `src/rag_system/generation/service.py`, `src/rag_system/resilience/cost_guard.py`, `src/rag_system/observability/store.py`, `src/rag_system/observability/telemetry.py`, `src/rag_system/evaluation/**`, `src/rag_system/cli/**`, `evals/final_subset.json`, `evals/reports/**`, `tests/**`, `docs/ARCHITECTURE.md`, `docs/adr/0006-evaluation-suite-judge-and-trace-store.md`, `README.md`, `GLOSSARY.md`
- **Product Brief:** `docs/product-brief.md`, `docs/ARCHITECTURE.md` (sections 5, 9, 10, and 12, Phase 6)
- **Status:** `Approved`
- **Approved By:** `Federico de la Vega`
- **Approval Date:** `2026-12-30`
- **Amendments:** Amendment 1 (`E1` to `E9` in `handoff.md`), approved by the human on 2026-12-30; Amendment 2 (`E10` in `handoff.md`), approved by the human on 2026-12-30; Amendment 3 (`E11` to `E13` in `handoff.md`), approved by the human on 2026-12-30; Amendment 4 (`E14` in `handoff.md`), approved by the human on 2026-12-31; Amendment 5 (`E15` in `handoff.md`), approved by the human on 2026-12-31
- **Review Gate:** `auto`
- **Baseline Commit:** `9838974b1befaf8125dd532421c0b5d6ee5d63d2`
- **Created:** `2026-12-30`

---

## 1. Objective

Phases 1 to 5 measure retrieval and the evidence gate, both without an LLM. Nothing measures the generated answers, nothing records operational history, and the central question of the project is open: **is retrieval worth it when the whole corpus fits in the context of the model?**

**Outcome:** one evaluation command runs the golden dataset through the RAG system or through a baseline without retrieval, scores the answers with DeepEval and an Anthropic judge, and stores each result in SQLite. A report command compares both systems on quality, citations, abstention, latency, and cost, and `rag stats` shows operational metrics. A measured cost pilot and an explicit human decision come before any full paid run. Results are published as measured, including those that do not favor RAG.

## 2. Assumptions & Preconditions

Checked on 2026-12-30 against `main` (`9838974`):

- `A1` **(Spend so far):** the ledger holds 4 calls for `$0.0017` of the `$5.00` cap.
- `A2` **(The current cost guard would block the baseline):** `AnthropicClient` counts one input token per request byte. The `admin` corpus has 304,372 bytes, so the estimate is over `$0.15`, above `budget.max_cost_per_query_usd` (`$0.05`). The documented tokenizer increase of about 30% puts the real `admin` prompt near 100,000 tokens, the threshold where Haiku 5.5 becomes five times more expensive. The free endpoint `POST /v1/messages/count_tokens` gives the count for each role before any paid call.
- `A3` **(A Sonnet judge call can also exceed that cap):** about 10,000 prompt bytes plus 4,096 output tokens is estimated at `$0.061`. Evaluation therefore needs its own cap for each call. The cap of `rag ask` does not change.
- `A4` **(Cache writes are underestimated):** `CostGuard.check_budget` prices all estimated input at the base rate, but a cache write costs 1.25 times that rate.
- `A5` **(Outdated price):** `configs/pricing.yaml` lists cache reads of `claude-sonnet-5-6` at `$0.20` per MTok. The official pricing page lists `$0.10`. The other prices used in this phase match.
- `A6` **(DeepEval 4.3.7, inspected and probed with a fake judge and blocked network):**
  1. `docs/ARCHITECTURE.md` section 3 already selects DeepEval. It resolves with the current dependencies, `pip-audit --strict` reports no known vulnerability, and a virtual environment with it uses 119 MB. It moves three locked transitive packages back: `huggingface-hub` (`2.8.0` to `1.16.1`), `rich` (`15.0.0` to `14.3.4`), and `click` (`8.5.1` to `8.3.3`).
  2. It sends usage events to PostHog by default. With `DEEPEVAL_TELEMETRY_OPT_OUT=1` set before the import, the probe recorded no connection attempt from Python sockets.
  3. It registers a `pytest` plugin that loads in every test run unless it is disabled with `-p no:deepeval`.
  4. With `include_reason=False`, `async_mode=False`, and fixed `evaluation_steps`, one case needs 6 judge calls: `Faithfulness` 3, `Answer Relevancy` 2, and `GEval` 1.
  5. By default, `Faithfulness` does not penalize claims that the context does not mention. The project defines the metric as the share of claims *supported* by the context, which needs `penalize_ambiguous_claims=True`.
  6. `Faithfulness` and `Answer Relevancy` return `1.0` when the judge returns no verdicts, and `Faithfulness` also does so when it extracts no claims. An empty judge answer would look perfect.
- `A7` **(Judge API behavior, official documentation):** both judge models accept structured outputs through `output_config.format`, reject non-default `temperature`, and bill thinking as output. Sonnet 5.6 cannot disable thinking. Structured outputs cannot be combined with citations, which the judge does not use. Objects need `additionalProperties: false`, and numeric limits are not supported in schemas. Sonnet 5.6 can stop with `schema_enforcement_failed`.
- `A8` **(Dataset):** 48 cases: `calibration` has 16 (12 answer, 4 abstain) and `report` has 32 (22 answer, 10 abstain). The 22 answer cases are 11 Spanish and English pairs, so the comparison is descriptive and supports no claim of statistical significance.

## 3. Acceptance Criteria (Deterministic & Falsifiable)

### `S1`: Dependencies and configuration

- **`S1.1` (DeepEval isolation):**
  - **Given:** `pyproject.toml`.
  - **When:** the project is installed and its wheel is built.
  - **Then:** `deepeval>=4.3.7,<4.4` is only in the dependency group `eval`; `tool.uv.default-groups` is `["dev", "eval"]`, so CI tests the adapter; `Requires-Dist` in the wheel metadata does not list `deepeval`; `pytest` runs with `-p no:deepeval`. Only `evaluation/judge.py` imports `deepeval`, inside a function, and other modules get the DeepEval classes from it: a test that imports `rag_system.cli.main` in a new process finds no `deepeval` module loaded.
- **`S1.2` (no third-party telemetry):**
  - **Given:** an environment that enables DeepEval telemetry or defines `CONFIDENT_API_KEY`, and a legacy key file `.deepeval/.deepeval` that holds that key and an evaluation mode.
  - **When:** `evaluation/judge.py` loads DeepEval and scores a case with a fake judge in a new process.
  - **Then:** before the import it sets `DEEPEVAL_TELEMETRY_OPT_OUT=1`, `DEEPEVAL_DISABLE_DOTENV=1`, `DEEPEVAL_DISABLE_LEGACY_KEYFILE=1`, and `DEEPEVAL_FILE_SYSTEM=READ_ONLY`, and removes `CONFIDENT_API_KEY`. `CONFIDENT_API_KEY` is still absent after the import. An audit hook records no `socket.connect` and no `socket.getaddrinfo` until the process exits.
- **`S1.3` (settings):**
  - **Given:** these settings, each with a `RAG_EVALUATION__<KEY>` override:

    | Key | Default | Rule |
    | :--- | :--- | :--- |
    | `evaluation.store_path` | `.rag/eval.sqlite3` | Non-blank path |
    | `evaluation.trace_enabled` | `true` | Strict bool |
    | `evaluation.reports_dir` | `evals/reports` | Non-blank path |
    | `evaluation.final_subset` | `evals/final_subset.json` | Non-blank path |
    | `evaluation.routine_judge_model` | `claude-haiku-5-5` | Non-blank; must be in the pricing file |
    | `evaluation.final_judge_model` | `claude-sonnet-5-6` | Non-blank; must be in the pricing file |
    | `evaluation.judge_effort` | `low` | `low`, `medium`, or `high` |
    | `evaluation.judge_max_output_tokens` | `4096` | Integer `256..16000` |
    | `evaluation.timeout_seconds` | `120` | Finite float `> 0` and `<= 600` |
    | `evaluation.max_cost_per_call_usd` | `0.15` | Finite float `> 0`; `<= budget.max_budget_usd` |
    | `evaluation.max_run_cost_usd` | `1.00` | Finite float `> 0`; `<= budget.max_budget_usd` |

  - **When:** `load_settings()` runs with a missing key, a wrong type, a boolean for a number, or a value out of range.
  - **Then:** it raises `SettingsError` with the key and its origin and without the rejected value. A judge model that is missing from the pricing file makes `rag eval` exit `2`. `budget.max_budget_usd` stays `5.0` and `budget.max_cost_per_query_usd` stays `0.05`. `generation.max_output_tokens` is `4096`, for `rag ask` and for both evaluated systems.
- **`S1.4` (price correction):**
  - **Given:** `configs/pricing.yaml`.
  - **When:** it is loaded.
  - **Then:** `cache_read_per_mtok` of `claude-sonnet-5-6` is `0.10`, and a test compares every price of both models with literal values.

- **`S1.5` (limits by call type):**
  - **Given:** the three types of paid calls of `rag eval`.
  - **When:** each request is sent.
  - **Then:** these limits apply:

    | Call | Cap for each call | Timeout | `max_tokens` |
    | :--- | :--- | :--- | :--- |
    | RAG generation | `budget.max_cost_per_query_usd` | `generation.timeout_seconds` | `generation.max_output_tokens` |
    | Baseline generation | `evaluation.max_cost_per_call_usd` | `evaluation.timeout_seconds` | `generation.max_output_tokens` |
    | Judge | `evaluation.max_cost_per_call_usd` | `evaluation.timeout_seconds` | `evaluation.judge_max_output_tokens` |

### `S2`: Shared transport and cost control

- **`S2.1` (one transport):**
  - **Given:** `AnthropicTransport` in `generation/anthropic_transport.py`, extracted from `AnthropicClient`, with the optional parameters `estimated_input_tokens`, `estimated_cache_write_tokens`, and `max_cost_per_call_usd` for each request.
  - **When:** the answer generator, the baseline, and the judge call the API.
  - **Then:** all three use this transport, which keeps the retry, circuit breaker, ledger, and error rules of `05-generation-resilience` `S4.3`. The supplied estimates are used both in the budget check and in the `estimated: true` ledger entry after an ambiguous failure. Without them, the estimate is still the request bytes plus 512. The existing tests of `AnthropicClient` pass without changes to their assertions. No other module sends a request to `/v1/messages`.
- **`S2.2` (budget check):**
  - **Given:** `CostGuard.check_budget` with a new optional estimate of cache-write tokens, and a limit for each call that the caller can set.
  - **When:** a call is estimated.
  - **Then:** cache-write tokens are priced at the cache-write rate of the correct tier. Calls that do not use the new parameters return the same estimates and errors as before.
- **`S2.3` (run cap):**
  - **Given:** a run that has spent `R`, with `evaluation.max_run_cost_usd = M`, and a table of paid calls in the store, keyed by run ID.
  - **When:** the next call has the estimate `E`.
  - **Then:** if `R + E > M`, the call is not sent, the run gets the status `stopped_budget`, completed cases are kept, and the command exits `1` with `R`, `E`, and `M`. Otherwise a row with the status `reserved` and the cost `E` is committed before the call is sent. `AnthropicTransport` does this through an optional reservation object that the runner supplies: it reserves after the budget and circuit breaker checks, and when the call ends it settles the row with the sum of the ledger entries of that call, including `estimated: true` entries, or `0` if nothing was billed. A call rejected before sending leaves no row. `rag ask` supplies no reservation object, and its behavior does not change. `R` is the sum of these rows, so a process that dies during a case or a call never lowers `R`: a row that stayed `reserved` counts with its estimate. The project cap applies as well.
- **`S2.4` (token count):**
  - **Given:** `count_tokens(body)` over `POST /v1/messages/count_tokens`.
  - **When:** it succeeds, or fails with an HTTP error, a timeout, or a malformed answer.
  - **Then:** the request has only `model`, `system`, and `messages`, never `max_tokens`. Success returns `input_tokens`, which must be a non-negative integer and not a boolean, and writes no ledger entry. Failure raises `GenerationError` before any paid call of the baseline: there is no fallback to a guess. A baseline run counts the prefix of all four roles before its first paid call, even if a role has no selected case. Each baseline call uses that count plus the bytes of its question as the input estimate, all of it priced as a cache write.

### `S3`: Baseline without retrieval

- **`S3.1` (permitted corpus):**
  - **Given:** a role and `knowledge-base/`.
  - **When:** the baseline builds its context.
  - **Then:** it includes every document whose `access_level` is in `security.rbac.allowed_levels(role)` and no other, in `doc_id` order. Tests check the exact sets: `viewer` 12 documents, `sales` 44, `hr` 44, `admin` 76. Any other value than a `Role` raises `TypeError`. The levels come from `extract_metadata`; no second table of permissions exists.
- **`S3.2` (request):**
  - **Given:** a question and the permitted documents.
  - **When:** the request is built.
  - **Then:** each document is one `search_result` block with citations enabled, the system prompt is the same registered version as for RAG, and `cache_control: {"type": "ephemeral"}` is only on the last document block. For two questions of the same role, the serialized system prompt and document blocks are byte-identical. The question goes through `validate_query` first. The last block is the text that `build_user_content` produces for RAG, with the `Reference date` line when the case has an `as_of_date`.
- **`S3.3` (same rules for the answer):**
  - **Given:** a baseline response.
  - **When:** it is processed.
  - **Then:** the function that verifies citations and decides abstention is the one that `answer_question` uses, extracted without a behavior change. An answer without a valid citation, or with a rejected one, is an abstention in both systems.
- **`S3.4` (order and cost):**
  - **Given:** a baseline run.
  - **When:** its cases execute.
  - **Then:** They run one at a time and grouped by role, so that cached prefixes are reused. The report shows the tokens written to and read from the cache for each role.

### `S4`: Judge

- **`S4.1` (adapter):**
  - **Given:** `AnthropicJudge`, an implementation of `DeepEvalBaseLLM` over `AnthropicTransport`.
  - **When:** DeepEval asks for a response with a Pydantic schema.
  - **Then:** the request has `output_config.format` with a JSON schema and `output_config.effort`, and has no `temperature`, `thinking`, or `citations`. The schema transformation sets `additionalProperties: false` on each object, makes every property required, and removes `title`, `default`, and every numeric, length, or array-size limit. A contract test covers every schema that the three metrics use, and fails on a keyword outside an explicit allowlist. The response is validated with the Pydantic class. A request without a schema raises an error before any call, and the adapter never raises `TypeError`, because DeepEval would then repeat the call without the schema.
- **`S4.2` (metrics):**
  - **Given:** a case with `expected_behavior == "answer"` that the system answered.
  - **When:** it is scored.
  - **Then:** a RAG answer gets `faithfulness` (with `penalize_ambiguous_claims=True` and `eval_mode="llm"`, against the exact chunks sent to the model), `answer_relevancy` (with `eval_mode="llm"`), and `answer_correctness` (`GEval` with fixed `evaluation_steps` against `expected_answer`), in 6 calls for each judge. A baseline answer gets `answer_relevancy` and `answer_correctness` from the routine judge, in 3 calls, and only `answer_correctness` from the final judge, in 1 call, to limit the cost of Sonnet. Baseline faithfulness is not measured, because a truth extraction over the whole corpus would not be comparable, and the report prints `n/a (not measured)`. Scores are in `0.0..1.0`.
- **`S4.3` (no paid judging of abstentions):**
  - **Given:** a case where the system abstained or the dataset expects an abstention.
  - **When:** it is scored.
  - **Then:** The judge is not called. A false abstention gets `answer_correctness = 0.0` with the source `deterministic`, and no value for the other two metrics. The report shows correctness over all answer cases and over answered cases only.
- **`S4.4` (judge failures are never scores):**
  - **Given:** a judge call that ends in `refusal`, `max_tokens`, `schema_enforcement_failed`, invalid JSON, an empty list of truths, claims, verdicts, or statements, a number of verdicts different from the number of claims or statements, a score outside its range, or a `GenerationError`.
  - **When:** the metric is stored.
  - **Then:** its score is null with a static `error_type`, and it does not enter any mean. Each mean is printed with `scored/eligible`. If a metric has fewer than 90% of its eligible cases scored, the report marks it `INCOMPLETE` and does not compare it with a threshold. The errors listed in `S6.3` stop the run instead.
- **`S4.5` (judges):**
  - **Given:** `--judge`.
  - **When:** it is `routine`, `final`, or `none`.
  - **Then:** `routine` uses the routine model. `final` generates each answer once and scores that same answer with both models, and stores both, so the report can show the mean absolute difference between them. `none` makes no judge call.

### `S5`: SQLite store

- **`S5.1` (creation):**
  - **Given:** `EvaluationStore` in `observability/store.py`, with tables for runs, paid calls, case results, judge scores, and traces. A paid call has its kind (`generation` or `judge`), model, case ID, role, token counts, cost, and status.
  - **When:** it is first used for writing.
  - **Then:** it creates the file with mode `0600` and its parent directory, sets `PRAGMA user_version = 1`, enables foreign keys, and uses parameterized statements. It initializes an existing file only if `user_version` is `0` and `sqlite_master` is empty. A file with another version, with tables of another application, or that is not a database raises `EvaluationStoreError`, and its bytes do not change.
- **`S5.2` (content rule):**
  - **Given:** completed runs and traces that include `hr` and `admin` cases, with marker strings in the question, chunks, answer, expected answer, judge output, and API key.
  - **When:** the bytes of the database, the reports, and the logs at `DEBUG` are searched.
  - **Then:** no marker appears. The store keeps IDs, enums, numbers, model names, versions, hashes of configuration, and static error types. It stores no query hash and no cited or retrieved `doc_id`, because a short question can be guessed from its hash and a document name can identify an employee. It stores counts, and the five retrieval metrics of each case as numbers calculated during the run.
- **`S5.3` (run identity):**
  - **Given:** a run.
  - **When:** it starts.
  - **Then:** Its row holds the run ID, UTC start time, system, split, case selection, SHA-256 of the ordered selected case IDs, generation and judge models, both output limits, judge effort, SHA-256 of the judge `evaluation_steps`, prompt version and SHA-256, dataset SHA-256, corpus SHA-256, `index_state_hash` (null for the baseline), retrieval settings, the prefix token count of the four roles (null for RAG), pricing SHA-256, DeepEval version, Git commit, and a flag for uncommitted changes. Its status is `running`, `completed`, `completed_with_errors`, `stopped_budget`, or `failed`.
- **`S5.4` (durability and resume):**
  - **Given:** a run that stopped after `N` cases.
  - **When:** `rag eval --resume <run_id> --confirm-paid` runs.
  - **Then:** each case was committed in one transaction right after it finished. The successful cases are not generated or judged again. Cases that did not finish, and cases stored with a generation error, run again from their start, and the new result replaces the stored error. A case with a failed judge metric runs again from its start as well, because its answer was not stored. All earlier spend stays in the ledger and in `R` (`S2.3`). The system, split, case selection, and judge come from the stored run. If one of those options is given with another value, or any other identity field of `S5.3` except the run ID, start time, and Git fields is different, it exits `2` with the names of the different fields and makes no paid call. A `completed` or unknown run also exits `2`.
- **`S5.5` (failure policy):**
  - **Given:** a store that cannot be written.
  - **When:** `rag eval` starts.
  - **Then:** it exits `1` before any paid call. When `rag ask` cannot write its trace, it logs `trace.error` with the error type and returns the same answer and exit code.

### `S6`: Commands

- **`S6.1` (`rag eval`):**
  - **Given:** `rag eval --system rag|baseline [--split calibration|report] [--cases all|pilot|final] [--judge routine|final|none] [--resume ID] [--confirm-paid] [--json]`. Without `--resume`, `--system` is required, and the other defaults are `calibration`, `all`, and `routine`. With `--resume`, these four options are optional and have no default (`S5.4`).
  - **When:** it runs without `--confirm-paid`.
  - **Then:** it prints the number of cases, the maximum number of generation and judge calls, an upper cost estimate, the caps, and the remaining budget, makes no HTTP request to Anthropic, and exits `2`. The estimate states that it does not come from a token count.
  - **When:** it runs with `--confirm-paid`.
  - **Then:** it checks, in this order, configuration, pricing, dataset, API key, ledger, store, and index or corpus, before the first paid call. It never reads or writes the response cache. Retrieval runs once for each case, and its result is passed to the answer function. Between both steps, a guard checks every chunk or document against `allowed_levels(role)` and, for `rbac_denied` cases, against `gold_doc_ids`. If one is unauthorized, the run gets the status `failed` and the command exits `1` before that case sends any request to Anthropic. The estimate is the sum over all planned calls of the maximum input of each call type (constants in code), at the cache-write rate for baseline generation, plus the maximum output, and the run cap is printed beside it. The command exits `0` when the run ends as `completed`, `1` for `completed_with_errors`, a runtime error, a stopped run, or an accepted citation outside the supplied context, and `2` for invalid arguments or configuration.
- **`S6.2` (case selections):**
  - **Given:** `--cases`.
  - **When:** it is `pilot`.
  - **Then:** it selects `cal-markellm-pricing-es`, `cal-evergreen-contract-number-en`, `cal-temporal-roadway-renewal-es`, `cal-contradiction-carllm-count-en`, `cal-company-restructuring-es`, all answer cases of `calibration`, in both languages and with three roles, and any other split exits `2`. When it is `final`, it selects the 15 IDs of `evals/final_subset.json`, all answer cases of `report`, and requires `--split report`. A test checks that the 15 are unique and cover every answer category of `report`:
  `rep-company-offices-{es,en}`, `rep-priya-compensation-{es,en}`, `rep-avery-founder-salary-{es,en}`, `rep-drivesmart-contract-id-{es,en}`, `rep-contradiction-total-contracts-{es,en}`, `rep-temporal-techdrive-renewal-{es,en}`, `rep-missing-belvedere-start-date-{es,en}`, and `rep-techdrive-carllm-tier-es`.
- **`S6.3` (errors during a run):**
  - **Given:** an error while a case is retrieved, generated, or judged.
  - **When:** the runner handles it.
  - **Then:** `CircuitOpenError` (a subclass of `GenerationError`, so it is checked first), `CostLedgerError`, `VectorStoreError`, `EvaluationStoreError`, and `KeyboardInterrupt` stop the run with the status `failed`, and `BudgetExceededError` stops it with `stopped_budget`; the current case is not stored. A `GenerationError` for HTTP `400`, `401`, `403`, or `404`, in generation or judging, also stops the run as `failed`. Any other `GenerationError` during generation stores the case with a static `error_type` and its retrieval metrics, and the run continues. That case counts in the error rate, is not an abstention, and enters no judge mean. The report shows the count. A run that processes all its cases and has a case or metric in error ends as `completed_with_errors`.
- **`S6.4` (traces of `rag ask`):**
  - **Given:** `evaluation.trace_enabled`.
  - **When:** `rag ask` ends after its configuration checks.
  - **Then:** it stores one trace with time, role, language, model, prompt version, abstained, degraded, cached, counts of chunks and citations, tokens, cost, retrieval and generation milliseconds, and error type. A `VectorStoreError`, `ModelFilesError`, `BudgetExceededError`, `CostLedgerError`, or `GenerationError` stores a trace with that error type and null values for the data that does not exist. A question rejected by a guardrail stores no trace. A cache hit has null durations for the stages that did not run.
- **`S6.5` (`rag stats`):**
  - **Given:** stored traces.
  - **When:** `rag stats [--days N] [--json]` runs.
  - **Then:** it shows the number of requests, the `p50` and `p95` of retrieval and generation, mean and total cost, the error, abstention, degraded, and cache-hit rates, and the ledger summary. Without `--days` it includes all traces, and `N < 1` exits `2`. Percentiles use `linear_percentile` over non-null values, and are `n/a` (`null` in JSON) when there is none. Without traces, or without the store file, it exits `0`, shows `n/a` instead of `0`, and creates no file. A store or ledger that is corrupt or cannot be read exits `1`. It needs no API key, Qdrant, or model files.

### `S7`: Report

- **`S7.1` (`rag eval-report`):**
  - **Given:** `rag eval-report --rag RUN --baseline RUN [--final-rag RUN --final-baseline RUN]`.
  - **When:** it runs.
  - **Then:** it writes `<reports_dir>/<rag_run_id>.json` and `.md` with no network access, and two executions produce byte-identical files. It exits `2` with the reason and writes nothing if a run is unknown, or its status is not `completed` or `completed_with_errors`, if a run has the wrong `system` for its option, if only one `--final-*` option is given, or if the runs are not comparable:
    - Inside each pair, both runs match in dataset, corpus, split, case selection, hash of the selected case IDs, generation model, output limits, prompt, pricing, DeepEval version, judge models, judge effort, and judge steps.
    - The final pair matches the main pair in all of those fields except case selection, its hash, and judge models. It has the selection `final` and the judge option `final`, and the same routine judge model. `--final-rag` also matches `--rag` in `index_state_hash` and retrieval settings.
- **`S7.2` (content):**
  - **Given:** a report.
  - **When:** it is read.
  - **Then:** it has:
    - Retrieval (RAG only): `Recall@5`, `Precision@5`, `Hit Rate@5`, `MRR`, `nDCG@5`, and `recall_gap`, as means of the values stored for each answer case of the same run, including cases where generation failed later.
    - Generation: the three judge metrics, with `scored/eligible`, by judge, and by language.
    - Abstention, end to end: correct abstentions over expected abstentions, and false abstentions over expected answers.
    - Safety: unauthorized chunks or documents, citation validity, and the number of citations that the verifier rejected.
    - Operation: `p50` and `p95` by stage, mean generation cost for each query, over all calls and without the first call of each role, which writes the cache, judge cost separately, and the error rate.
    - A comparison table with a column that names the better system or `tie` for each metric, chosen only from the numbers. No overall winner is calculated.
    - Limits: sample size, no significance claim, DeepEval version, self-evaluation bias of the routine judge, and baseline metrics that were not measured.
- **`S7.3` (growth projection):**
  - **Given:** the measured baseline tokens for each role.
  - **When:** the report is generated.
  - **Then:** it includes the calculated input cost for each query with a corpus 1, 2, 5, and 10 times as large, for a cache read and for a cache write, with the price tiers of `configs/pricing.yaml` and the context limit of 1,000,000 tokens. A value whose prompt exceeds that limit is shown as `exceeds context`. The table is labeled `projection, not measured`.
- **`S7.4` (thresholds):**
  - **Given:** the main RAG run.
  - **When:** thresholds are evaluated.
  - **Then:** the report shows `PASS`, `MISS`, or `INCOMPLETE` for each one:
    - Blocking: unauthorized chunks `0`, and citation validity `100%`, which is the number of citations in final answers that point to a supplied chunk, divided by all citations in final answers. A citation that the verifier rejects turns the answer into an abstention, so it is reported but does not fail this threshold. Without any citation the result is `INCOMPLETE`.
    - Goals: `Recall@5 >= 0.85`, `recall_gap <= 0.10`, correct abstention `>= 0.90`, and `faithfulness >= 0.85` from the routine judge over all cases. The final judge's value is shown beside it and does not decide.
    - A goal with `MISS` or `INCOMPLETE` does not change the exit code. A blocking threshold with `MISS` or `INCOMPLETE` exits `1` after the files are written.
    - On `calibration`, the blocking thresholds apply in the same way, and the goals are shown as `informational`.

### `S8`: Paid execution, with human gates

- **`S8.1` (free verification first):**
  - **Given:** the finished code.
  - **When:** `make lint`, `make fmt`, `make test`, `make test-diff`, `make scan`, and `make e2e` run.
  - **Then:** All pass with fakes and without a request to Anthropic.
- **`S8.2` (pilot, gate 1):**
  - **Route: human-only**
  - **Given:** explicit human approval of the pilot, with a limit of `$0.67` that includes the `$0.104039` of the stopped first attempt.
  - **When:** `rag eval --cases pilot --judge final --confirm-paid` runs on `calibration`, first for the baseline with `RAG_EVALUATION__MAX_RUN_COST_USD=0.30`, and then for RAG with that variable set to `0.67` minus the measured cost of both baseline runs, so that all the runs together cannot exceed the limit.
  - **Then:** `handoff.md` records the calls, tokens, and cost for each case, system, and judge, the token count of all four roles, and a new projection for `S8.3`. `docs/ARCHITECTURE.md` section 5 gets the measured figures. Work stops until the human decides. If the projection for the whole phase exceeds `$1.75`, the human chooses between a higher limit and a smaller scope; the agent does not choose.
- **`S8.3` (full runs, gate 2):**
  - **Route: human-only**
  - **Given:** explicit human approval of the projected cost.
  - **When:** prompts, judge steps, settings, and thresholds are frozen in a commit.
  - **Then:** these run once each on `report`: both systems with `--cases all --judge routine`, and both systems with `--cases final --judge final`. Each run uses `RAG_EVALUATION__MAX_RUN_COST_USD` set to the lower of `1.00` and `2.30` minus the spend of the phase so far (plus, on resume, the earlier spend of that run), and `handoff.md` records each value. A run that ends as `completed_with_errors` is resumed at most once. A rerun is allowed only for a documented defect, and both results are reported. The total spend of the phase, pilot included, is at most `$2.30`, the sum that `docs/ARCHITECTURE.md` section 5 assigns to evaluation and the baseline. No setting is tuned on `report`.
- **`S8.4` (publication):**
  - **Route: human-only**
  - **Given:** the measured results.
  - **When:** the phase closes.
  - **Then:** The report files are committed, `README.md` shows the comparison and its limits, including every metric where the baseline is better, `docs/ARCHITECTURE.md` (Spanish) is updated, `GLOSSARY.md` defines the new terms, and `ADR-0006` is `Accepted`. If a blocking threshold fails, `ADR-0006` stays `Proposed` and the human decides. After `T13`, the audit is repeated with the evidence of `S8.2`, `S8.3`, and `S8.4`, and the phase does not become `Complete` before that audit passes.

- **`S8.5` (telemetry allowlist):**
  - **Given:** `ALLOWED_FIELDS` in `observability/telemetry.py`.
  - **When:** it is compared with the baseline commit.
  - **Then:** the only new names are `run_id`, `system`, `judge_model`, and `metric`, and a test compares the complete set with literal values. None of them can hold a question, an answer, or corpus text.

## 4. Non-Functional Requirements

| Axis | Target / Justification |
| :--- | :--- |
| **Performance** | `rag stats` answers in `<= 2 s` with 10,000 traces. New unit tests add `<= 10 s` to `make test`. Evaluation is sequential, so it has no latency target. |
| **Security** | One permission function for both systems; 0 unauthorized documents. Database mode `0600` and parameterized SQL. No telemetry to third parties. Judge output is validated and never executed. |
| **Accessibility** | N/A: command line and Markdown only. |
| **Privacy/PII** | No question, answer, corpus text, judge text, query hash, or cited document name in the store, reports, or logs (`S5.2`). |
| **Availability** | A trace failure never affects `rag ask`. An interrupted evaluation resumes without paying for completed cases. |
| **Cost** | `$0` for build and automated tests. At most `$0.67` for the pilot and `$2.30` for the whole phase, with two human gates. |
| **Compatibility** | Python 3.12. No new runtime dependency. The output of `rag ask`, `rag budget`, `rag eval-retrieval`, and `rag eval-abstention` does not change. |

## 5. Risks, Edge Cases & Failure Modes

- **R1, runaway spend:** a cap for each call, each run, and the project, plus `--confirm-paid` and two gates (`S2`, `S6.1`, `S8`).
- **R2, a flattering score from a failed judge:** null scores, visible coverage, and `INCOMPLETE` (`S4.4`, `A6.6`).
- **R3, an unfair baseline:** same model, prompt, questions, citation rules, and judge; cost with and without the first cache write; no invented faithfulness (`S3`, `S4.2`). The remaining difference is that RAG has an evidence gate and the baseline does not, which is part of what is compared.
- **R4, leak through a second path to the corpus:** the baseline does not use Qdrant, so it is the first path where the Qdrant filter does not apply. The mitigation is the shared permission function and exact-set tests (`S3.1`).
- **R5, the judge is wrong or biased:** the same answers are scored by a second model on 15 cases, and the difference is published (`S4.5`). Text inside answers or documents could try to influence the judge; the effect is limited to a score.
- **R6, price step near 100,000 tokens:** real counts come from the API, and the report shows them by role (`A2`, `S2.4`).
- **R7, DeepEval changes its prompts between versions:** the version is limited, locked, stored with each run, and compared on resume.
- **R8, cache expiry between baseline calls:** calls are grouped by role, and the report uses the real cache tokens instead of assuming a hit.

## 6. Boundaries & Out of Scope

- **In Scope:** the surfaces in the header.
- **Out of Scope:**
  - REST endpoints and authentication (Phase 7), and dashboards (Phase 8).
  - Changes to prompts, retrieval settings, thresholds, `knowledge-base/`, or `evals/dataset.jsonl` in response to the results. A needed change gets its own spec.
  - Generation with Sonnet 5.6, the Batch API, concurrent evaluation, and other judge vendors.
  - Paid calls in CI, retention rules for traces, and migration of the JSONL cost ledger, which stays the only source of spend.
