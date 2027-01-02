# Specification: `07-api-service`

- **Change ID:** `07-api-service`
- **Tier:** `Tier 3` (High-Risk Surfaces: `src/rag_system/api/**`, `src/rag_system/security/**`, `src/rag_system/observability/**`; domains: authentication and authorization, `RBAC`, `PII and compensation data`, `Cost control`, public API contracts, shared configuration schemas)
- **Surfaces:** `pyproject.toml`, `uv.lock`, `configs/settings.yaml`, `.env.example`, `src/rag_system/config.py`, `src/rag_system/domain/errors.py`, `src/rag_system/security/**`, `src/rag_system/resilience/cost_guard.py`, `src/rag_system/resilience/reservations.py`, `src/rag_system/resilience/cache.py`, `src/rag_system/resilience/policies.py`, `src/rag_system/generation/anthropic_transport.py`, `src/rag_system/retrieval/reranker.py`, `src/rag_system/observability/store.py`, `src/rag_system/observability/telemetry.py`, `src/rag_system/evaluation/**`, `src/rag_system/application/**`, `src/rag_system/cli/**`, `src/rag_system/api/**`, `tests/**`, `docs/openapi.json`, `docs/ARCHITECTURE.md`, `docs/adr/0007-rest-api-keys-and-budget-reservations.md`, `README.md`, `GLOSSARY.md`
- **Product Brief:** `docs/product-brief.md`, `docs/ARCHITECTURE.md` (sections 4, 7, 9, and 12, Phase 7)
- **Status:** `Approved`
- **Approved By:** `Federico de la Vega`
- **Approval Date:** `2027-01-01`
- **Review Gate:** `auto`
- **Review Effort:** `high`
- **Baseline Commit:** `e059d80`
- **Created:** `2027-01-01`

---

## 1. Objective

The system is only usable from the command line, where `--role` is a demonstration flag that any operator can set. The web interface of Phase 8 needs an HTTP service in which the server decides the role.

**Outcome:** a local FastAPI service answers questions, starts ingestion, and exposes metrics, evaluation runs, and traces. Each client has an API key tied to one role. The service applies the same retrieval, citation, cache, and cost rules as `rag ask`, and the project budget holds under concurrent requests.

## 2. Assumptions & Preconditions

Checked on 2027-01-01 against `main` (`e059d80`):

- `A1` **(Spend so far):** the ledger holds 652 calls for `$2.2338` of the `$5.00` cap.
- `A2` **(The budget cap does not hold under concurrency):** `CostGuard.check_budget` reads the ledger, and the cost is written only after the response. Reproduced with a mock transport, a cap of `$0.01`, and 8 threads: all 8 calls were sent and `$0.024` was recorded. Separate processes have the same problem.
- `A3` **(FastAPI echoes the input):** the default `422` response of FastAPI 0.170.9 includes the rejected value in `input`, which would return and possibly log a question.
- `A4` **(Dependencies):** `fastapi` 0.170.9, `uvicorn` 0.58.0, and `schemathesis` 4.36.5 (development only) resolve without changing the version of any locked package. `pip-audit --strict` on all groups reports no known vulnerability.
- `A5` **(Composition lives in the CLI):** `cli/main.py` builds the whole query pipeline inside `ask_question`, loads the model on each cache miss, and creates one circuit breaker for each process. A service needs the same steps with resources that live as long as the process.
- `A6` **(Existing parts):** `SlidingWindowRateLimiter` is thread-safe but never removes the keys that it has seen. `bind_correlation_id` uses a `ContextVar`. The trace store holds no text, and its reads do not return `trace_id` or `created_at`.
- `A7` **(Human decision, 2027-01-01):** clients authenticate with API keys tied to a role. Users, passwords, and JWT are out of scope.

## 3. Acceptance Criteria (Deterministic & Falsifiable)

### `S1`: Configuration, dependencies, and process

- **`S1.1` (settings):**
  - **Given:** these settings, each with a `RAG_API__<KEY>` override:

    | Key | Default | Rule |
    | :--- | :--- | :--- |
    | `api.host` | `127.0.0.1` | `127.0.0.1`, `::1`, or `localhost` |
    | `api.port` | `8000` | Integer `1..65535` |
    | `api.keys_path` | `.rag/api_keys.json` | Non-blank path |
    | `api.max_concurrent_queries` | `4` | Integer `1..32` |
    | `api.max_body_bytes` | `65536` | Integer `1024..1048576` |

  - **When:** `load_settings()` runs with a missing key, a wrong type, a boolean for a number, or a value out of range.
  - **Then:** it raises `SettingsError` with the key and its origin and without the rejected value.
- **`S1.2` (dependencies):**
  - **Given:** `pyproject.toml`.
  - **When:** the wheel is built.
  - **Then:** `fastapi` and `uvicorn` are runtime dependencies and `schemathesis` is only in the group `dev`. Importing `rag_system.cli.main` or `rag_system.api.app` in a new process loads no `deepeval` module, and importing `rag_system.cli.main` loads no `fastapi` module. No module outside `api/` imports `fastapi` or `starlette`, and `uvicorn` is imported only inside the `serve` command.
- **`S1.3` (`rag serve`):**
  - **Given:** a valid configuration.
  - **When:** `rag serve` runs.
  - **Then:** one Uvicorn process with one worker listens on `api.host:api.port`, with proxy headers, the access log, and the `Server` header disabled, and with `log_config=None`, so that every record of Uvicorn goes through the redacted JSON handler. Before it listens, it loads the embedding model (and the reranker, if enabled; its failure degrades as in `rag ask`). It exits `2` for an invalid configuration, pricing table, or unpriced model, and `1` for a missing `ANTHROPIC_API_KEY`, a missing or damaged model file, an unusable ledger or reservation store (the `ledger` check of `S9.1`), or a key file that fails any check of `S2.4`. Qdrant being down does not prevent the start. Without any active key it starts and logs the warning `api.no_active_keys`. Once it listens, it prints one line with its address to stdout. If it cannot bind the address, it exits `1` with a static `FAIL` message on stderr that names `api.host` and `api.port`.

### `S2`: API keys

- **`S2.1` (creation):**
  - **Given:** `rag api-key create --client <name> --role <role>`, where the name matches `[a-z0-9][a-z0-9-]{0,39}`.
  - **When:** it runs.
  - **Then:** it prints the key once to stdout, in the form `rag_<key_id>_<secret>`, with 8 random hexadecimal characters for the ID and `secrets.token_urlsafe(32)` for the secret. The file `api.keys_path` stores only `key_id`, `client`, `role`, `sha256` of the full key, `created_at`, and `revoked_at`. The file has mode `0600`, is replaced atomically, and concurrent commands lose no entry. The `key_id` is unique, checked under the same lock. An invalid name or role exits `2`. The key never appears in logs, and no command can show it again.
- **`S2.2` (listing and revocation):**
  - **Given:** stored keys.
  - **When:** `rag api-key list` or `rag api-key revoke <key_id>` runs.
  - **Then:** the list shows ID, client, role, creation time, and state, without hashes. Revocation is permanent and idempotent; an unknown ID exits `1`. A running service rejects a revoked key and accepts a new one on its next request, without a restart. `create`, `list`, and `revoke` exit `1` for a file that fails any check of `S2.4`, and never rewrite it.
- **`S2.3` (authentication):**
  - **Given:** a protected route.
  - **When:** the `Authorization` header is absent, repeated, not `Bearer`, malformed, over 256 bytes, or holds an unknown, altered, or revoked key.
  - **Then:** the answer is `401` with `WWW-Authenticate: Bearer` and a body that is identical in every case except for the request ID. Digests are compared with `hmac.compare_digest`. Authentication happens before the body is parsed: an invalid body without a valid key gets `401`, not `422`.
- **`S2.4` (fail closed):**
  - **Given:** a key file that is unreadable, malformed, has an unknown role or a duplicate ID, or belongs to a group or others with any permission.
  - **When:** a protected route is called.
  - **Then:** the answer is `503` with the code `auth_unavailable`, and `/ready` is not ready. A missing file means that no key exists, so the answer is `401`.

### `S3`: Authorization and RBAC

- **`S3.1` (route matrix):**
  - **Given:** one key for each role.
  - **When:** each route is called.
  - **Then:** the result matches this table, and a test walks every registered route, so that a new route without an entry fails:

    | Route | Without key | `viewer`, `sales`, `hr` | `admin` |
    | :--- | :---: | :---: | :---: |
    | `GET /health`, `GET /ready`, `GET /openapi.json` | Yes | Yes | Yes |
    | `POST /v1/query` | `401` | Yes | Yes |
    | `POST /v1/ingest`, `GET /v1/ingest` | `401` | `403` | Yes |
    | `GET /v1/metrics` | `401` | `403` | Yes |
    | `GET /v1/evals`, `GET /v1/evals/{run_id}` | `401` | `403` | Yes |
    | `GET /v1/traces` | `401` | `403` | Yes |

- **`S3.2` (the client never sets the role):**
  - **Given:** a `viewer` key.
  - **When:** the request adds `role` to the body, the query string, or a header such as `X-Role`.
  - **Then:** an unknown body field or query parameter gets `422`, and headers have no effect. An unknown query parameter gets `422` on every `/v1` route. The role passed to retrieval, the cache key, and the trace is the role of the key.
- **`S3.3` (no leak):**
  - **Given:** the real corpus in Qdrant, a fake LLM, and each of the four roles.
  - **When:** the RBAC cases of the golden dataset go through `POST /v1/query`.
  - **Then:** the fake LLM receives `0` unauthorized chunks, no response cites a document outside `allowed_levels(role)`, and an answer cached for one role is never returned to another. For a `viewer`, an abstention about a document that exists and one about a document that does not exist have the same status and the same value in every field except `request_id`, `retrieval_ms`, `generation_ms`, `cost_usd`, `cached`, and the token counts.

### `S4`: `POST /v1/query`

- **`S4.1` (contract):**
  - **Given:** the body `{"question": string, "as_of_date"?: "YYYY-MM-DD"}`, with no other field allowed.
  - **When:** the request succeeds.
  - **Then:** the answer is `200` with `answer`, `abstained`, `citations` (`chunk_id`, `doc_id`, `section`, `cited_text`), `role`, `model`, `prompt_version`, `language`, `cost_usd`, `input_tokens`, `output_tokens`, `retrieval_ms`, `generation_ms`, `degraded`, `cached`, and `request_id`. An abstention is also `200`. `language` is always `es` or `en`; for a cached answer it comes from `detect_language`, as in the trace of the CLI. `as_of_date` accepts only a string in that format: a number, a date with a time, and an impossible date get `422`. Budget totals, scores, and the number of retrieved chunks are not included. The header `Cache-Control: no-store` is present on every response of the service.
- **`S4.2` (one pipeline):**
  - **Given:** a shared pipeline in `application/`, extracted from `ask_question`.
  - **When:** the CLI and the API answer the same question for the same role and state.
  - **Then:** both use the same guardrails, cache key, retrieval, evidence gate, citation check, and trace. A cached answer from one is a hit in the other. The existing tests of `rag ask` pass without changes to their assertions, and `rag ask` still does not load the model on a cache hit. The pipeline raises domain errors instead of Typer exits. A blank question, one over `security.max_query_chars`, one over the token limit of the model, and one that cannot be encoded as UTF-8 (such as a lone surrogate) raise an error that is distinct from a blocked injection: the CLI still exits `2`, and the API answers `422 invalid_request` with a static reason. Both limits are tested at the limit and at the limit plus one.
- **`S4.3` (shared resources and concurrency):**
  - **Given:** a running service.
  - **When:** several queries run at the same time.
  - **Then:** they share one loaded model, one Qdrant client, and one circuit breaker, and blocking work does not run on the event loop: `/health` answers in under `1 s` while every query slot is blocked. Above `api.max_concurrent_queries`, a query is rejected at once with `503`, the code `overloaded`, and `Retry-After: 1`. The slot is released only when the work ends, with success or error. A disconnected client neither cancels a paid call nor frees its slot: with a limit of 1 and a blocked LLM, a second query still gets `overloaded` after the first client disconnects, and succeeds once the first call ends and its cost is recorded. If the reranker is enabled, its calls are serialized: a query waits at most `retrieval.reranker.timeout_seconds` for its turn and then degrades as it does today.
- **`S4.4` (trace):**
  - **Given:** `evaluation.trace_enabled` is `true`.
  - **When:** a query that passed validation finishes, with or without an error.
  - **Then:** one trace is stored with the same rules as for `rag ask`. Parallel first writes to a missing store lose none: the schema is created in an immediate transaction that checks again whether the store is empty, the ownership check reads the application ID, the version, and the schema in one read transaction, and 8 parallel writes store 8 traces. In the API, an unexpected exception also stores a trace with its `error_type` (`rag ask` keeps its behavior), and an `overloaded` rejection stores none. A failure to store it is logged and does not change the response.

### `S5`: Budget reservations

- **`S5.1` (atomic reservation):**
  - **Given:** a ledger with the spend `S`, unresolved reservations `P`, the cap `B`, and a call with the estimate `E`.
  - **When:** `AnthropicTransport` is about to send any paid call, from the API, `rag ask`, or `rag eval`.
  - **Then:** in one exclusive transaction that works across threads and processes, the call is rejected with `BudgetExceededError` if `S + P + E > B`; otherwise the reservation `E` is committed before sending. The scenario of `A2` sends only the calls that fit. At the moment of each reservation, `S + P + E <= B`; a real cost above its estimate can exceed it later, as it can today. Every read of the ledger by `CostGuard` takes the same lock if the reservation store exists, so a half-written line is never seen. The same holds for two processes that share a ledger. The caps for each query and each call do not change.
- **`S5.2` (settlement):**
  - **Given:** a reserved call.
  - **When:** an attempt ends.
  - **Then:** if it was billed, or possibly billed, the ledger entry is appended and then the reservation is removed, in the same exclusive section. If nothing was billed, the reservation is removed without an entry, also before a retry delay. If that removal fails, the failure is logged, the reservation stays, and the original error, interruption, or retry continues unchanged. If the entry cannot be written, the lock is not obtained within `5 s`, or the process dies, the reservation stays and counts with its estimate; in the first two cases the call raises `CostLedgerError`, as a failed ledger write does today. If the removal fails after the entry was written, the failure is logged, the paid answer is returned, and the reservation stays. No failure can lower `S + P` below the possible spend.
- **`S5.3` (storage):**
  - **Given:** `<ledger_path>.reservations.sqlite3`, derived from the ledger path after resolving symbolic links, so that checkouts that share a ledger also share the reservations.
  - **When:** it is missing, locked for more than `5 s`, corrupt, or not writable.
  - **Then:** the first reservation creates a missing file with mode `0600`. Reads never create it: a missing file means no reservations. The other cases raise `CostLedgerError` and nothing is sent. It stores an ID, a time, a model, and an estimate. The format and role of the JSONL ledger do not change: it stays the only record of spend.
- **`S5.4` (visibility):**
  - **Given:** unresolved reservations.
  - **When:** `rag budget` or `GET /v1/metrics` reports the budget.
  - **Then:** both show `reserved_usd` and `reserved_call_count`, as does `rag stats`. `remaining_usd` and `warning` include the reservations, and `spent_usd` does not. `rag budget --release-stale` removes only those older than one hour, prints how many and their total, and writes their estimates to the ledger as `estimated: true` entries, so that the possible spend is not lost. Each entry keeps every field of the format, with zero tokens and the estimate as `cost_usd`, and is written before its reservation is removed, in one exclusive section. With `--json` it prints `released_call_count` and `released_usd`. It exits `1` on `CostLedgerError`.

### `S6`: Ingestion

- **`S6.1` (one at a time):**
  - **Given:** an `admin` key.
  - **When:** `POST /v1/ingest` is called without a body.
  - **Then:** it answers `202` and runs the same incremental ingestion as `rag ingest` in the background. A second call while it runs gets `409` with the code `ingestion_running`. A non-empty body or any query parameter gets `422`, so neither a path, a model, nor `recreate` can be sent.
- **`S6.2` (status):**
  - **Given:** the service.
  - **When:** `GET /v1/ingest` is called.
  - **Then:** it returns `state` (`idle`, `running`, `succeeded`, or `failed`), `started_at`, `finished_at`, the counters and `index_version` of `IngestionReport`, or one of these error codes, without corpus text: `corpus_invalid`, `index_unavailable`, `model_unavailable`, or `internal_error`. The state lives in memory and returns to `idle` on restart; another ingestion completes an interrupted one.
- **`S6.3` (no stale cache):**
  - **Given:** an ingestion of this service that overlaps with any part of a query.
  - **When:** the query finishes.
  - **Then:** its answer is not written to the cache, and its response has `degraded: true`. After `SIGINT` or `SIGTERM`, the service accepts no new request, waits at most `10 s` for running queries and ingestion, and exits `0` within that limit, also if a worker thread is still blocked. A test sends each signal to a real process with a blocked query and a blocked ingestion. An interrupted paid call keeps its reservation.

### `S7`: Read-only operations data

- **`S7.1` (metrics):**
  - **Given:** stored traces.
  - **When:** `GET /v1/metrics?days=N` is called, with `N` in `1..36500` or absent.
  - **Then:** it returns the values of `rag stats --json` for the same data: `p50` and `p95` for retrieval and for generation, costs, rates, and the budget with its reservations. A value without data is `null`.
- **`S7.2` (evaluation runs):**
  - **Given:** the evaluation store.
  - **When:** `GET /v1/evals` or `GET /v1/evals/{run_id}` is called.
  - **Then:** the list returns the runs from newest to oldest with ID, start, status, system, split, case selection, generation model, and judge models. The detail adds the aggregates of `summarize_run`, in the same JSON shape as in the report files, if the status is `completed` or `completed_with_errors`. With `running`, `stopped_budget`, or `failed`, `metrics` is `null`. The order is `started_at`, and `run_id` for equal times. An unknown ID gets `404`. No route starts a run or calls a judge: paid evaluation stays in `rag eval --confirm-paid`.
- **`S7.3` (traces):**
  - **Given:** stored traces.
  - **When:** `GET /v1/traces` is called with the optional filters `role` (one of the four roles), `language` (`es` or `en`), `model` (a string of `1..100` characters, compared exactly), and `abstained` and `failed` (`true` or `false`).
  - **Then:** it returns the stored fields with `trace_id` and `created_at`, ordered by `trace_id` from newest to oldest. `failed=true` selects the traces that have an `error_type`. Any other value of a filter gets `422`.
- **`S7.4` (pagination and storage):**
  - **Given:** the lists of `S7.2` and `S7.3`.
  - **When:** they are requested with `limit` (`1..100`, default `50`) and an opaque `cursor`.
  - **Then:** the pages have no duplicates and no gaps, also when rows are added between requests, and `next_cursor` is `null` on the last page. An invalid cursor gets `422`. Filtering and limits run in SQL with parameters. The schema version of the store stays `1`. A missing store returns empty results and is not created.

### `S8`: Errors, limits, and privacy

- **`S8.1` (problem details):**
  - **Given:** any `4xx` or `5xx` answer, including unknown routes, wrong methods, and unexpected exceptions.
  - **When:** it is returned.
  - **Then:** it is `application/problem+json` (RFC 9457) with `type`, `title`, `status`, `code`, and `request_id`, and these codes:

    | Status | Codes |
    | :--- | :--- |
    | `400` | `query_blocked` (prompt-injection guardrail) |
    | `401`, `403` | `unauthorized`, `forbidden` |
    | `404`, `405`, `409`, `413`, `415` | `not_found`, `method_not_allowed`, `ingestion_running`, `body_too_large`, `unsupported_media_type` |
    | `422` | `invalid_request`, with `errors` that hold only a location and a static reason |
    | `429` | `rate_limited`, with `Retry-After` |
    | `500` | `internal_error` |
    | `502` | `generation_failed` |
    | `503` | `overloaded`, `auth_unavailable`, `circuit_open`, `budget_exhausted`, `ledger_unavailable`, `index_unavailable`, `store_unavailable`, `model_unavailable` |

    The only exceptions are the `503` of `GET /ready` (`S9.1`) and the plain-text `400` of Uvicorn to bytes that are not valid HTTP, which never reach the application. The checks of a request run in this order: request ID, route and method, authentication, rate limit, authorization, and validation of the body and parameters. `circuit_open` has a `Retry-After` with the remaining recovery time of the breaker, rounded up, and at least `1`. `model_unavailable` is the answer to a `ModelFilesError` during a query. In `errors`, a field or parameter name that the contract does not define is replaced with `<unknown>`. No answer includes the submitted values, an exception message, a path, or a stack trace.
- **`S8.2` (rate limits):**
  - **Given:** `security.rate_limit`.
  - **When:** a key exceeds the limit over all its `/v1` requests, or an address exceeds it with failed authentications.
  - **Then:** the answer is `429` with `Retry-After` in whole seconds, rounded up. Limits of one key do not affect another, and failures from an address never block a valid key. The address is that of the connection; `X-Forwarded-For` is ignored. The limiter drops expired entries and tracks at most `1024` addresses; the next one replaces the address with the oldest last failure.
- **`S8.3` (body):**
  - **Given:** `api.max_body_bytes`.
  - **When:** a larger body arrives, with a true, false, or absent `Content-Length`.
  - **Then:** the answer is `413`, and the service reads at most the limit plus one chunk. On `POST /v1/query`, a missing content type or one other than `application/json` gets `415`; parameters such as `charset=utf-8` are accepted. Authentication comes first, so an oversized body without a valid key gets `401` and is not read.
- **`S8.4` (privacy):**
  - **Given:** requests that put a marker in the path, the method, the question, the key, a header, the value and the name of a query parameter, and the value and the name of an invalid field.
  - **When:** they succeed or fail, including an unexpected exception that holds the marker.
  - **Then:** the marker is in no log line, trace, or error answer. The test also runs against a real server process started through the code of `rag serve`, and covers its complete stdout and stderr; its launcher injects a fake encoder, vector store, and LLM, so it needs neither Docker nor model files. The application handles unexpected exceptions itself and does not pass them to Uvicorn. Each request logs one `api.request` event with the route template, method, status, duration, role, and key ID, never the raw URL. A request without a matching route logs the constant `<unmatched>` as its route, and a method outside the standard HTTP methods logs `<other>`. The only new names in `ALLOWED_FIELDS` are `route`, `method`, and `key_id`.
- **`S8.5` (request ID):**
  - **Given:** any request, with or without its own `X-Request-ID`.
  - **When:** it is answered.
  - **Then:** the service generates a UUID, returns it in `X-Request-ID`, and uses it as the `correlation_id` of every log line of that request, also from worker threads. Concurrent requests never mix their IDs. The value sent by the client is ignored.

### `S9`: Health and contract

- **`S9.1` (health and readiness):**
  - **Given:** the service.
  - **When:** `GET /health` or `GET /ready` is called.
  - **Then:** `/health` answers `200` without touching any dependency. `/ready` answers `200`, or `503` if any check fails, in both cases as `application/json` with one schema: `ready` and `checks`, with `true` or `false` for `qdrant`, `index`, `model`, `ledger`, and `keys`, and no other detail. `index` is `false` for a missing or empty collection, `model` is `false` if the model is not loaded, and `ledger` is `false` if the ledger cannot be read or written, or if an existing reservation store cannot be opened and written. The check creates no file. It makes no paid call, and the result is reused for `2 s`, so that repeated calls do not load Qdrant.
- **`S9.2` (OpenAPI):**
  - **Given:** `docs/openapi.json`, in OpenAPI 3.1.
  - **When:** `make test` runs.
  - **Then:** it equals the schema of the application and the answer of `/openapi.json`. Every protected operation declares the Bearer scheme, and every operation lists its error answers. Interactive documentation pages are disabled. Schemathesis, with a fixed seed and fakes, finds no answer that breaks the schema and no `5xx` from valid or invalid input.
- **`S9.3` (end to end, without cost):**
  - **Given:** Qdrant with the real corpus, a local fake of the Messages API, and a real Uvicorn process. The launcher of `S8.4` starts that process: here it injects only the fake encoder of the integration tests and a matching evidence threshold, and then calls the same function as `rag serve`. No model file is needed.
  - **When:** `make e2e` runs.
  - **Then:** a key is created, a question is answered with valid citations, `p50` and `p95` of both stages appear in `/v1/metrics`, the trace appears in `/v1/traces`, and the revoked key gets `401`.
- **`S9.4` (live check):**
  - **Route: human-only**
  - **Given:** explicit human approval of a limit of `$0.05`.
  - **When:** `rag serve` runs with the real key and receives, with `RAG_BUDGET__MAX_BUDGET_USD` set to the current spend plus `0.05`, one answerable question in each language, one RBAC abstention, and one repeated question.
  - **Then:** `handoff.md` records the status, latencies, cost, and whether the repetition was cached.

## 4. Non-Functional Requirements

| Axis | Target / Justification |
| :--- | :--- |
| **Performance** | With a fake LLM and the indexed corpus, 50 sequential cache hits have a `p95 <= 300 ms`, with the rate limit disabled for the measurement. `GET /v1/traces` with 10,000 traces has a `p95 <= 300 ms`. New unit tests add `<= 45 s` to `make test`. |
| **Security** | Secure by default: every `/v1` route needs a key. 256-bit secrets, stored as SHA-256 digests. Loopback only, because keys would travel without TLS. No CORS headers. |
| **Accessibility** | N/A: no user interface. |
| **Privacy/PII** | No question, answer, key, or corpus text in logs, traces, or errors (`S8.4`). Answers are `no-store`. |
| **Availability** | Explicit rejection instead of queues. A failed dependency gives a specific `503`, and the process keeps running. |
| **Cost** | `$0` for build and automated tests. At most `$0.05` for `S9.4`. The project cap stays `$5.00`. |
| **Compatibility** | The commands and JSON output of the CLI do not change, except for the additions of `S5.4`. The API has the prefix `/v1`; a breaking change needs a new prefix. |

## 5. Risks, Edge Cases & Failure Modes

- **R1, overspending through concurrency:** atomic reservations (`S5`). One client can still use the whole remaining budget within its rate limit; the hard cap bounds the loss, and budgets for each client are out of scope.
- **R2, role escalation:** the role comes only from the key file, the route matrix is tested for every route, and retrieval applies the filter (`S3`).
- **R3, a leaked key:** it is random, revocable at once, and never logged. A key used by a browser is visible to its user, so Phase 9 must decide which roles a public demo exposes.
- **R4, a stale reservation blocks the budget:** it fails on the safe side, is visible, and has a release command that keeps the possible cost (`S5.4`).
- **R5, queries during ingestion:** a document can be missing for a moment. The answer is marked as degraded and not cached (`S6.3`). `rag ingest` in another process is not detected; its effect is bounded because the cache key includes the index state.
- **R6, regression of `rag ask` during the extraction:** the extraction is a separate commit without behavior changes, under the existing tests (`S4.2`).
- **R7, idempotency:** `POST /v1/query` has no idempotency key. A repeated question can be paid twice if its answer cannot be cached, which is bounded by the cap for each query. Ingestion is idempotent by design.
- **R8, limits in memory:** the rate limiter, the breaker, and the ingestion state belong to one process, so the service runs one worker.

## 6. Boundaries & Out of Scope

- **In Scope:** the surfaces in the header.
- **Out of Scope:**
  - Users, passwords, sessions, JWT, OAuth, key expiration, and budgets for each client.
  - The web interface, CORS, and streaming (SSE) (Phase 8), and containers, TLS, and public exposure (Phase 9).
  - Starting evaluations over HTTP, and showing questions or answers in traces.
  - Changes to prompts, retrieval settings, thresholds, `knowledge-base/`, the golden dataset, or the schema of the evaluation store.
