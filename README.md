# Insurellm RAG

A bilingual (Spanish/English) retrieval-augmented generation system with role-based access control, verifiable citations, honest abstention, and measured quality and cost.

> **Status:** Phase 8 in progress (a [web chat](#web-interface) over the local [HTTP API](#http-api); its metrics dashboard is pending). The [evaluation results](#results-rag-against-the-whole-corpus-in-the-prompt) of Phase 6 are published. `rag ask` answers Spanish and English questions using query/chunk guardrails, role-partitioned SQLite response caching (`hr_confidential` excluded), bilingual ES→EN BM25 query expansion, single-RPC Qdrant hybrid search (Dense + BM25 + RRF `k=60`, `bge-m3` INT8 by default) with single-point RBAC pre-filtering, calibrated `0.66` evidence gate, optional decoupled reranker (`mmarco-minilm`, disabled by default), versioned prompts (`v1`), unbilled-only retries + circuit breaker, native Anthropic citations, and a hard USD budget cap with `80%` warnings. `rag reindex`, `rag eval-retrieval`, `rag eval-abstention`, `rag eval-report`, `rag stats`, and `rag budget` run offline at `$0` LLM cost.

## Goals

- Answer questions in Spanish or English over an English knowledge base.
- Enforce access control during retrieval, so restricted content never reaches the model.
- Cite the exact passage behind each answer, and abstain when evidence is missing.
- Compare RAG against a no-retrieval baseline on quality, latency, and cost, and publish the results either way.

## Quickstart

You need Linux, [`uv`](https://docs.astral.sh/uv/), Node 22 (`22.23.4` or later), Docker with Compose, `git`, and `make`. `uv` installs Python 3.12 if it is missing. Set `ANTHROPIC_API_KEY` in `.env` when you want to run `rag ask`, `rag serve`, or `rag eval --confirm-paid`; the other commands do not need it. From the root of a clone:

```bash
make setup
cp .env.example .env
docker compose up -d --wait
make doctor
```

`make doctor` prints one `OK` line each for Python (`3.12`), the configuration, and Qdrant (`>= 1.16.0`, required for configurable RRF `k`). If port `6333` is in use, change both `QDRANT_HOST_PORT` and `RAG_QDRANT__URL` in `.env`.

`docker compose down` stops Qdrant and keeps its data.

## Index the corpus

After the quickstart:

```bash
uv run rag download-models --model all
uv run rag reindex --embedder bge-m3
```

`rag download-models` downloads pinned ONNX weights to `.models/<revision>/` and verifies their SHA-256 digests (`--model e5-small|bge-m3|mmarco-minilm|all`; without `--model`, it downloads `embedding.model`, plus `retrieval.reranker.model` when `retrieval.reranker.enabled` is `true`). Among the offline commands, it is the only one that contacts Hugging Face (`rag ask` contacts the Anthropic Messages API).

`rag ingest` indexes the 76 documents into the collection for `embedding.model` (`insurellm_bge_m3_1024` by default, or `insurellm_multilingual_e5_small_384` for `e5-small`). Use `rag reindex --embedder <e5-small|bge-m3> [--recreate]` to index a specific model's collection side-by-side without overwriting others (`--recreate` validates the corpus and loads the model before deleting). Later runs process only changed documents, and an interrupted run is completed by re-running `rag reindex --embedder <key>` without `--recreate`.

The local Qdrant has no authentication, and the index contains the restricted documents. Keep its port on the loopback address.

## Ask questions & measure retrieval

Once indexed, ask a question in Spanish or English (defaults to least-privilege `--role viewer`):

```bash
uv run rag ask "¿Cuánto cuesta el plan básico de Carllm?"
uv run rag ask "What is the renewal term for TechDrive?" --role sales --as-of 2026-06-01
```

- **Role flag:** `--role` (`viewer`, `sales`, `hr`, `admin`) is a local operator demonstration flag, not authentication. The [HTTP API](#http-api) takes the role from the API key of the client.
- **Hard budget cap (`configs/pricing.yaml`):** `rag ask` checks cumulative spend in `.rag/cost_ledger.jsonl` (excluded by `.gitignore`) plus the [reservations](#budget-reservations) before every Anthropic call and blocks calls that exceed `budget.max_cost_per_query_usd` (`$0.05`) or `budget.max_budget_usd` (`$5.00`). Because the default ledger path is relative to the working directory, set `RAG_BUDGET__LEDGER_PATH` in `.env` to share one cap across multiple worktrees. `generation.timeout_seconds` is a per-operation `httpx` timeout, and `claude-haiku-5-5` emits default `thinking` blocks that count toward `generation.max_output_tokens` (`4096`).
- **Retrieval evaluation (`$0` LLM cost):**

```bash
uv run rag eval-retrieval --split all --k 5
uv run rag reindex --embedder e5-small
uv run rag eval-retrieval --split calibration --k 5 --mode dense --embedder e5-small --no-rerank
uv run rag eval-retrieval --split calibration --k 5 --mode hybrid --embedder bge-m3 --no-rerank
```

This evaluates `calibration` and `report` separately against `evals/dataset.jsonl`, reports `p50_ms`/`p95_ms`/`degraded_count`, and exits non-zero if any RBAC leak occurs or the index is empty.

### Phase 4 Measured Retrieval Comparison (`k=5`, `0` RBAC leaks across all runs)

Measured on a 2-core / 4-thread Intel i3-10110U CPU against local Qdrant `1.20.4` (`$0` LLM cost):

| Configuration | Split | Recall@5 | EN | ES | `recall_gap` | MRR | nDCG@5 | p50 ms | p95 ms |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `e5-small` dense (Phase 3) | `calibration` | `0.8750` | `0.8167` | `0.9333` | `0.1167` | `0.9028` | `0.8467` | `25.1` | `34.6` |
| `e5-small` hybrid (BM25 + RRF `k=60`) | `calibration` | `0.9000` | `0.9000` | `0.9000` | `0.0000` | `0.9583` | `0.8724` | `34.3` | `43.9` |
| **`bge-m3` hybrid (default)** | `calibration` | `0.8833` | `0.8667` | `0.9000` | `0.0333` | `0.9167` | `0.8595` | `138.5` | `183.8` |
| `e5-small` hybrid + `mmarco-minilm` (2.0s, **invalid**, `degraded=16/16`) | `calibration` | `0.9000` | `0.9000` | `0.9000` | `0.0000` | `0.9167` | `0.8620` | `85.5` | `630.5` |
| `e5-small` hybrid + `mmarco-minilm` (15s quality-only) | `calibration` | `0.9167` | `0.9333` | `0.9000` | `0.0333` | `0.9028` | `0.8651` | `4729.0` | `6209.6` |
| `e5-small` dense (Phase 3) | `report` | `0.9545` | `0.9545` | `0.9545` | `0.0000` | `0.9432` | `0.9319` | `22.6` | `32.1` |
| `e5-small` hybrid (BM25 + RRF `k=60`) | `report` | `0.9318` | `1.0000` | `0.8636` | `0.1364` | `0.9318` | `0.9110` | `35.9` | `58.9` |
| **`bge-m3` hybrid (default)** | `report` | **`1.0000`** | `1.0000` | `1.0000` | **`0.0000`** | **`0.9773`** | **`0.9628`** | `145.4` | `202.9` |
| `e5-small` hybrid + `mmarco-minilm` (15s quality-only) | `report` | `1.0000` | `1.0000` | `1.0000` | `0.0000` | `1.0000` | `0.9927` | `4296.3` | `5394.5` |

`bge-m3` INT8 hybrid is the default (`configs/settings.yaml`) by explicit human override after reviewing the held-out `report` results: on `calibration`, `bge-m3` scored below `e5-small` hybrid (`Recall@5` `0.8833 < 0.9000` and `nDCG@5` `0.8595 < 0.8724`, missing the pre-registered `+0.02` `calibration` upgrade rule), whereas on `report`, `e5-small` hybrid missed the `recall_gap <= 0.10` gate (`0.1364`, `es=0.8636` vs `en=1.0000`) while `bge-m3` hybrid achieved `Recall@5=1.0000`, `recall_gap=0.0000`, `MRR=0.9773`, `nDCG@5=0.9628` at `p95=202.9 ms` (`0` RBAC leaks). The cross-encoder reranker (`mmarco-minilm`, measured on the `e5-small` hybrid base only) stays disabled by default because its CPU latency (`4.3–6.2 s`) exceeds the `2.0 s` interactive timeout.

### Hybrid Retrieval Settings (`configs/settings.yaml`)

| Key | Default | Env Override |
| :--- | :--- | :--- |
| `embedding.model` | `bge-m3` | `RAG_EMBEDDING__MODEL` (`e5-small` \| `bge-m3`) |
| `retrieval.mode` | `hybrid` | `RAG_RETRIEVAL__MODE` (`dense` \| `hybrid`) |
| `retrieval.rrf_k` | `60` | `RAG_RETRIEVAL__RRF_K` |
| `retrieval.prefetch_limit` | `20` | `RAG_RETRIEVAL__PREFETCH_LIMIT` |
| `retrieval.min_score` | `0.80` | `RAG_RETRIEVAL__MIN_SCORE` (`e5-small` dense gate) |
| `retrieval.bge_m3_min_score` | `0.66` | `RAG_RETRIEVAL__BGE_M3_MIN_SCORE` (`bge-m3` calibrated dense gate) |
| `retrieval.reranker.enabled` | `false` | `RAG_RETRIEVAL__RERANKER__ENABLED` (`true` \| `false`) |
| `retrieval.reranker.model` | `mmarco-minilm` | `RAG_RETRIEVAL__RERANKER__MODEL` |
| `retrieval.reranker.candidates` | `15` | `RAG_RETRIEVAL__RERANKER__CANDIDATES` |
| `retrieval.reranker.timeout_seconds` | `2.0` | `RAG_RETRIEVAL__RERANKER__TIMEOUT_SECONDS` |
| `retrieval.reranker.min_score` | `0.50` | `RAG_RETRIEVAL__RERANKER__MIN_SCORE` |

### Phase 5 Resilience, Guardrails, Response Cache, & Calibrated Abstention

Phase 5 hardens generation and operations ([ADR-0005](docs/adr/0005-resilience-cache-guardrails-and-prompt-versioning.md)):

- **Commands:**
  - `uv run rag eval-abstention [--split all|calibration|report] [--threshold FLOAT] [--json]` — offline (`$0`) evidence-gate abstention accuracy, false-abstention rate, score ranges, and RBAC leak verification.
  - `uv run rag budget [--json] [--release-stale]` — inspect cumulative spend, [reservations](#budget-reservations), remaining budget, warning threshold (`80%` default), and call counts without requiring `ANTHROPIC_API_KEY`.
  - `uv run rag ask "<question>" [--no-cache]` — runs query sanitization (`security.max_query_chars=2000` default) and ES/EN prompt-injection blocking before Qdrant/LLM calls, looks up the SQLite cache before loading ONNX weights on hits, and shows `cached=true` / `WARNING budget>=80%` when applicable.
- **Retry & Circuit Breaker Policy:** retries with exponential backoff + jitter (respecting `Retry-After`) only on `429`, `500`, `503`, `529`, `ConnectError`, and `ConnectTimeout`. Ambiguous gateway/post-send faults (`502`, `504`, any other unlisted `5xx`, `ReadTimeout`, `WriteTimeout`, `ReadError`, `RemoteProtocolError`) are never retried and record `estimated: true` in the cost ledger. An in-process thread-safe `CircuitBreaker` fails fast when open and releases half-open slots on neutral/local errors.
- **Role-Partitioned SQLite Cache (`.rag/response_cache.sqlite3`, `0o600`):** keyed by SHA-256 across 17 dimensions (`role`, NFC `query_hash`, `model_id`, `prompt_version`, `prompt_sha256`, `index_state_hash`, retrieval/reranker settings, `as_of_date`). Raw queries are never stored. **Responses backed by `hr_confidential` chunks, `degraded=true` results, and post-LLM abstentions are never persisted to disk.** Cache I/O errors fail open with `degraded=true`.

#### Phase 5 Measured Evidence-Gate Abstention (`bge-m3` hybrid, `threshold=0.66`, `$0` LLM cost)

| Split | Cases | `abstention_accuracy` | `false_abstentions` | `false_abstention_rate` | `overall_gate_accuracy` | `rbac_leaks` | Answerable Scores | Abstain Scores |
|---|---:|---:|---:|---:|---:|---:|---|---|
| `calibration` | 16 | `1.0000` (4/4) | `0/12` | `0.0000` | `1.0000` | `0` | `[0.6897, 0.7543]` | `[0.5952, 0.6386]` |
| `report` | 32 | `1.0000` (10/10) | `2/22` | `0.0909` | `0.9375` | `0` | `[0.6087, 0.7713]` | `[0.3601, 0.6227]` |

All 3 literal off-topic `admin` queries are also rejected by the `0.66` gate (`model`-marked integration test).

#### Phase 5 Settings (`configs/settings.yaml`)

| Key | Default | Env Override |
| :--- | :--- | :--- |
| `generation.prompt_version` | `v1` | `RAG_GENERATION__PROMPT_VERSION` |
| `budget.warn_threshold_ratio` | `0.80` | `RAG_BUDGET__WARN_THRESHOLD_RATIO` |
| `resilience.retry.max_attempts` | `3` | `RAG_RESILIENCE__RETRY__MAX_ATTEMPTS` |
| `resilience.retry.base_delay_seconds` | `0.5` | `RAG_RESILIENCE__RETRY__BASE_DELAY_SECONDS` |
| `resilience.retry.max_delay_seconds` | `8.0` | `RAG_RESILIENCE__RETRY__MAX_DELAY_SECONDS` |
| `resilience.retry.jitter_ratio` | `0.25` | `RAG_RESILIENCE__RETRY__JITTER_RATIO` |
| `resilience.circuit_breaker.failure_threshold` | `3` | `RAG_RESILIENCE__CIRCUIT_BREAKER__FAILURE_THRESHOLD` |
| `resilience.circuit_breaker.recovery_timeout_seconds` | `30.0` | `RAG_RESILIENCE__CIRCUIT_BREAKER__RECOVERY_TIMEOUT_SECONDS` |
| `resilience.circuit_breaker.half_open_max_calls` | `1` | `RAG_RESILIENCE__CIRCUIT_BREAKER__HALF_OPEN_MAX_CALLS` |
| `resilience.cache.enabled` | `true` | `RAG_RESILIENCE__CACHE__ENABLED` |
| `resilience.cache.path` | `.rag/response_cache.sqlite3` | `RAG_RESILIENCE__CACHE__PATH` |
| `resilience.cache.ttl_seconds` | `86400` | `RAG_RESILIENCE__CACHE__TTL_SECONDS` |
| `resilience.cache.max_entries` | `1000` | `RAG_RESILIENCE__CACHE__MAX_ENTRIES` |
| `security.max_query_chars` | `2000` | `RAG_SECURITY__MAX_QUERY_CHARS` |
| `security.rate_limit.enabled` | `true` | `RAG_SECURITY__RATE_LIMIT__ENABLED` *(HTTP API only)* |
| `security.rate_limit.max_requests` | `30` | `RAG_SECURITY__RATE_LIMIT__MAX_REQUESTS` *(HTTP API only)* |
| `security.rate_limit.window_seconds` | `60.0` | `RAG_SECURITY__RATE_LIMIT__WINDOW_SECONDS` *(HTTP API only)* |

### Phase 6 Evaluation of Generated Answers

`rag eval` generates and judges the answers of the golden dataset for one system: `rag`, or `baseline`, which sends every document that the role can read and does not retrieve. **It makes paid calls**, so without `--confirm-paid` it only prints the plan with an upper cost estimate, sends nothing, and exits `2`.

```bash
uv run rag eval --system rag --cases pilot --judge final            # Plan only: $0
uv run rag eval --system rag --cases pilot --judge final --confirm-paid
uv run rag eval --resume <run_id> --confirm-paid                    # Continue an unfinished run
uv run rag eval-report --rag <run_id> --baseline <run_id>           # Writes evals/reports/: $0
uv run rag stats --days 7                                           # Latency, cost, and rates of the questions: $0
```

- **Cost control:** each call has a cap (`budget.max_cost_per_query_usd` for the answers of `rag`, and `evaluation.max_cost_per_call_usd` for the baseline and the judge), each run has another one (`evaluation.max_run_cost_usd`), and the project cap of `rag ask` also applies. The cost of a call is reserved before it is sent, so an interrupted run cannot spend its cap twice. No cap can be higher than `budget.max_budget_usd`: if you lower that budget, lower the caps too, or every command rejects the configuration.
- **Judge:** DeepEval metrics over Claude, `claude-haiku-5-5` for routine runs and `claude-sonnet-5-6` for the final ones. DeepEval is in the `eval` dependency group, which `uv sync` installs, with its telemetry disabled. A failure of the judge is reported as `scored/eligible` and never counts as a score.
- **Store:** `.rag/eval.sqlite3` keeps runs and one trace for each valid question of `rag ask` or the HTTP API that was not rejected as `overloaded`, with IDs, numbers, and static codes. It never holds questions, answers, passages, or document names. Set `evaluation.trace_enabled` to `false` to store no traces.
- **Exit codes of `rag eval-report`:** `1` if a blocking threshold fails (an unauthorized chunk, or a citation outside the context), and `2` if the runs cannot be compared.

| Key | Default | Environment Override |
| :--- | :--- | :--- |
| `evaluation.store_path` | `.rag/eval.sqlite3` | `RAG_EVALUATION__STORE_PATH` |
| `evaluation.trace_enabled` | `true` | `RAG_EVALUATION__TRACE_ENABLED` |
| `evaluation.reports_dir` | `evals/reports` | `RAG_EVALUATION__REPORTS_DIR` |
| `evaluation.final_subset` | `evals/final_subset.json` | `RAG_EVALUATION__FINAL_SUBSET` |
| `evaluation.routine_judge_model` | `claude-haiku-5-5` | `RAG_EVALUATION__ROUTINE_JUDGE_MODEL` |
| `evaluation.final_judge_model` | `claude-sonnet-5-6` | `RAG_EVALUATION__FINAL_JUDGE_MODEL` |
| `evaluation.judge_effort` | `low` | `RAG_EVALUATION__JUDGE_EFFORT` |
| `evaluation.judge_max_output_tokens` | `4096` | `RAG_EVALUATION__JUDGE_MAX_OUTPUT_TOKENS` |
| `evaluation.timeout_seconds` | `120` | `RAG_EVALUATION__TIMEOUT_SECONDS` |
| `evaluation.max_cost_per_call_usd` | `0.15` | `RAG_EVALUATION__MAX_COST_PER_CALL_USD` |
| `evaluation.max_run_cost_usd` | `1.00` | `RAG_EVALUATION__MAX_RUN_COST_USD` |

### Results: RAG against the whole corpus in the prompt

**On this corpus, which fits in the context of the model, the baseline without retrieval answers better, and RAG costs much less.** Measured on 2026-12-31 over the `report` split, with `claude-haiku-5-5` for the answers of both systems. The full report is [`evals/reports/rag-20261231T224013Z-175e32.md`](evals/reports/rag-20261231T224013Z-175e32.md).

| Metric | RAG | Baseline | Better |
| :--- | ---: | ---: | :--- |
| Answer correctness, 22 cases, Haiku judge | 0.718 | 0.941 | baseline |
| Answer correctness of the answered cases only, Haiku judge | 0.878 (18) | 0.941 (22) | baseline |
| Answer correctness, 15 cases, Sonnet judge | 0.827 | 0.960 | baseline |
| Answer correctness, the same 15 cases, Haiku judge | 0.800 | 0.907 | baseline |
| The same 15 cases, answered only, Sonnet judge | 0.886 (14) | 0.960 (15) | baseline |
| The same 15 cases, answered only, Haiku judge | 0.857 (14) | 0.907 (15) | baseline |
| False abstentions | 4 of 22 | 0 of 22 | baseline |
| Answer relevancy, 22 cases, Haiku judge | 0.970 (18) | 0.936 (22) | RAG |
| Answer relevancy, the same 15 cases, Haiku judge | 0.924 (14) | 0.958 (15) | baseline |
| Correct abstentions | 10 of 10 | 10 of 10 | tie |
| Generation errors | 0 of 32 | 0 of 32 | tie |
| Mean generation cost for each query | `$0.00045` | `$0.01088` | RAG |
| The same, without the first call of each role, which writes the cache | `$0.00038` | `$0.00472` | RAG |
| Total latency, p50 / p95 | 3.2 s / 5.8 s | 3.5 s / 6.4 s | RAG |

- **Safety:** both blocking thresholds pass. No system received an unauthorized chunk or document, and every citation points to the supplied context.
- **Retrieval is not the main cause of the lower correctness:** `Recall@5` is 1.0 in the main run. RAG loses on 4 false abstentions, on the temporal questions, and on one question that needs several documents. In 2 of those abstentions the evidence gate stopped the question before any generation call.
- **Missed goal:** the faithfulness of RAG is 0.817 with the routine judge, below the goal of 0.85. The final judge gives 0.884 on the 14 answered cases of its 15, but it does not decide.
- **Growth:** at 10 times the current size, the documents of `sales` and `admin` no longer fit in the context of 1,000,000 tokens. This is a projection, not a measurement.

Limits of these numbers:

- Neither system is better in relevancy: the order is reversed between the 22 cases and the 15 cases.
- The cost of the baseline includes a resume, which repeated 2 cases after the cache had expired and wrote 2 prefixes again. Without those 2 repeated generations, its mean cost is `$0.0105`; without any cache write, it is `$0.0045`. RAG, at `$0.00045`, still costs about 10 times less than that.
- The sample is small: 32 cases, 22 of them with an expected answer. The results are descriptive and support no claim of statistical significance.
- The routine judge is the model that writes the answers, so it can favor its own style. The faithfulness of the baseline was not measured.
- The latency and cost of RAG include the questions that the evidence gate stops without a generation call. For generated answers only, the p50 of generation is 3.7 s for RAG and 3.5 s for the baseline.
- Answers change between runs: 3 of the 15 cases in both RAG runs were answered in one and abstained in the other.
- Retrieval is not fully deterministic: when two chunks tie in the last position of RRF, either one can enter the context. This happens in 1 of the 22 questions, and lowers `Recall@5` to 0.967 in the run of the final judge.

## HTTP API

`rag serve` exposes the same query pipeline over HTTP, for one process on a loopback address. It needs the [indexed corpus](#index-the-corpus), `ANTHROPIC_API_KEY`, and an API key for each client. The full contract is [`docs/openapi.json`](docs/openapi.json), which the service also publishes at `/openapi.json`; it has no interactive documentation page.

```bash
API_KEY="$(uv run rag api-key create --client demo --role viewer)"   # Shown only once
uv run rag serve                                                     # In another terminal
curl -s http://127.0.0.1:8000/v1/query \
  -H "Authorization: Bearer $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"question": "How much does the basic Carllm plan cost?"}'
```

A question makes a paid call unless its answer is in the cache or the evidence gate stops it. The budget is the same as for `rag ask`.

### API keys

| Command | Effect |
| :--- | :--- |
| `uv run rag api-key create --client <name> --role <role>` | Prints the key once. The name has 1 to 40 characters of `a-z`, `0-9`, and `-`, and does not start with `-`. |
| `uv run rag api-key list` | Shows the ID, client, role, creation time, and state of each key. |
| `uv run rag api-key revoke <key_id>` | Revokes the key for good. |

- **Role:** each key has one role (`viewer`, `sales`, `hr`, or `admin`), and the service takes the role only from the key. A `role` field in the body or the URL gets `422`, and a header such as `X-Role` has no effect.
- **Storage:** `.rag/api_keys.json` holds SHA-256 digests, never the keys, with the mode `0600`. If the file is damaged, or its group or others have any permission, every `/v1` request gets `503`.
- **No restart:** a running service accepts a new key and rejects a revoked one on its next request. Keys do not expire.

### Routes

| Route | Access | Purpose |
| :--- | :--- | :--- |
| `GET /health` | Public | The process answers. It checks no dependency. |
| `GET /ready` | Public | `200`, or `503` if a check fails: `qdrant`, `index`, `model`, `ledger`, or `keys`. |
| `GET /openapi.json` | Public | The contract. |
| `GET /`, `GET /assets/{name}` | Public | The [web interface](#web-interface), or `404` without its build. |
| `GET /v1/me` | Any key | The key ID, client, and role of the key. It is free. |
| `POST /v1/query` | Any key | Answers `question`, with an optional `as_of_date` (`YYYY-MM-DD`). An abstention is also `200`. |
| `POST /v1/ingest` | `admin` | Starts the ingestion of `rag ingest` in the background and answers `202`. It takes no body. |
| `GET /v1/ingest` | `admin` | State of the last ingestion since the service started. |
| `GET /v1/metrics` | `admin` | The values of `rag stats --json`, with an optional `days`. |
| `GET /v1/evals`, `GET /v1/evals/{run_id}` | `admin` | Evaluation runs, and the aggregates of one. No route starts a run. |
| `GET /v1/traces` | `admin` | Traces, filtered by `role`, `language`, `model`, `abstained`, or `failed`. |

`/v1/evals` and `/v1/traces` return pages from newest to oldest: `limit` is `1` to `100` (default `50`), and `next_cursor` is the `cursor` of the next page, or `null` on the last one.

### Limits and errors

| Limit | Default | Answer when it is exceeded |
| :--- | :--- | :--- |
| Requests of each key, over all `/v1` routes | 30 in 60 s | `429` with `Retry-After` |
| Failed authentications of each address | 30 in 60 s | `429` with `Retry-After`. A valid key from that address still works. |
| Queries at the same time | 4 | `503` `overloaded` with `Retry-After`. There is no queue. |
| Ingestions at the same time | 1 | `409` `ingestion_running` |
| Request body | 65,536 bytes | `413` |
| Question | 2,000 characters, and the token limit of the embedding model | `422` |
| Cost of a query, and of the project | `$0.05` and `$5.00` | `503` `budget_exhausted` |

- **Errors:** they are `application/problem+json` (RFC 9457) with a stable `code` and the `request_id`, which is also in the `X-Request-ID` header and in the log lines. They never repeat the submitted values. There are two exceptions: the `503` of `/ready` has the same body as its `200`, and bytes that are not valid HTTP get a plain-text `400` from Uvicorn, before the application.
- **Lost clients:** closing the connection does not cancel a paid call, and a repeated request can be paid again if its answer was not cached.
- **Ingestion:** an answer that overlaps with an ingestion of the service has `degraded: true` and is not cached. The service does not detect a `rag ingest` of another process.
- **Shutdown:** after `SIGINT` or `SIGTERM`, the service waits at most 8 s for the running work, and exits `0` within 10 s.
- **Loopback only:** `api.host` accepts no other address, because the keys travel without TLS. The service sends no CORS headers. The rate limits and the ingestion state live in memory, so they start again with the process.

| Key | Default | Environment Override |
| :--- | :--- | :--- |
| `api.host` | `127.0.0.1` | `RAG_API__HOST` (`127.0.0.1` \| `::1` \| `localhost`) |
| `api.port` | `8000` | `RAG_API__PORT` |
| `api.keys_path` | `.rag/api_keys.json` | `RAG_API__KEYS_PATH` |
| `api.max_concurrent_queries` | `4` | `RAG_API__MAX_CONCURRENT_QUERIES` (`1` to `32`) |
| `api.max_body_bytes` | `65536` | `RAG_API__MAX_BODY_BYTES` (`1024` to `1048576`) |
| `api.web_dir` | `web/dist` | `RAG_API__WEB_DIR` |

### Budget reservations

Every paid call of the service, `rag ask`, and `rag eval` first reserves its estimated cost in `<ledger_path>.reservations.sqlite3`, next to the ledger. The reservation is removed when the real cost is recorded, or when nothing was billed. So calls that run at the same time, also in several processes, cannot all pass the same check of the cap.

A reservation stays if the process dies during a call, or if its cost cannot be recorded. It keeps reducing `remaining_usd`, because the call may have been billed. `rag budget` shows these reservations as `reserved`, and this command closes the ones older than one hour:

```bash
uv run rag budget --release-stale
```

**`--release-stale` records the estimates as spend in the ledger. It does not restore the budget.**

## Web interface

`rag serve` also serves a chat in Spanish and English, which shows the cited passage next to each answer:

```bash
make build
uv run rag api-key create --client demo --role viewer   # Shown only once
uv run rag serve
```

Open `http://127.0.0.1:8000`, and paste the key. Add one key for each role that you want to compare, and switch between them.

- **Roles:** the service decides the role from the key. Each key has its own conversation, and nothing of it stays on the page while another is active.
- **Keys:** they live only in the memory of the tab, so a reload forgets the keys and the conversations. The browser can still offer to save a key as a password: decline it on a shared computer.
- **Cost:** a question costs the same as with the API. The interface never repeats one by itself, and says when a failed question may have been billed.
- **Independent questions:** the model does not see the previous ones.
- **New build:** the service reads the files when it starts, so restart it after `make build`. Without a build, it logs `api.web_missing` and the API still works.
- **Browsers:** the two latest versions of Chrome, Edge, Firefox, and Safari. Only Chromium is tested.

## Development

| Command | Purpose |
| :--- | :--- |
| `make lint` | Style and strict type checks |
| `make fmt` | Format check (`make fmt-fix` applies the format) |
| `make test` | Tests that need neither Docker nor network access |
| `make test-diff` | Tests, with 90% coverage of the changed lines in `src/`, and of each file in `web/src` |
| `make e2e` | Tests against the local Qdrant, which it starts, and of the web interface in Chromium |
| `uv run --no-sync pytest -m model` | Tests with the real model, which need its files and the local Qdrant |
| `make scan` | Secrets, security rules, and vulnerable dependencies |
| `make build` | Build the wheel and the web interface, which is not in the wheel |

`make e2e` needs the Chromium of the locked Playwright version: run `npx playwright install chromium` once in `web/`. For changes to the interface, `npm --prefix web run dev` reloads the page and sends the API requests to port `8000`.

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
