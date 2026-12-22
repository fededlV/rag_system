# Specification: `00-foundation`

- **Change ID:** `00-foundation`
- **Tier:** `Tier 3` (Touches High-Risk Surfaces: `docker-compose*.yml`, `.github/workflows/**`, `src/rag_system/observability/**`)
- **Surfaces:** `pyproject.toml`, `uv.lock`, `.python-version`, `.env.example`, `Makefile`, `scripts/**`, `docker-compose.yml`, `configs/settings.yaml`, `src/rag_system/__init__.py`, `src/rag_system/config.py`, `src/rag_system/observability/**`, `src/rag_system/cli/**`, `tests/**`, `.github/workflows/ci.yml`, `AGENTS.md`, `README.md`, `GLOSSARY.md`, `docs/product-brief.md`, `docs/adr/0001-stack.md`
- **Product Brief:** `docs/ARCHITECTURE.md` (sections 3, 6, 9 and 12, Phase 0)
- **Status:** `Approved`
- **Approved By:** `Federico de la Vega`
- **Approval Date:** `2026-12-22`
- **Review Gate:** `auto`
- **Baseline Commit:** `9fa2fac9cdbbe80b2aa76e5665f1aa42f189f2c5`
- **Created:** `2026-12-22`

---

## 1. Objective

The repository has a design and a corpus, but nothing runs: every `make` target is a failing stub, and the generated CI workflow calls targets that do not exist (`sbom`, `sign`) and contains placeholder deployment jobs.

**Outcome:** a contributor with `uv`, Docker, and `make` can clone the repository, run `make setup`, start a healthy local Qdrant, and get the same lint, test, scan, build, and e2e results locally and in CI. Later phases inherit validated configuration and a logger that does not leak sensitive fields by default.

No retrieval, ingestion, or LLM behavior is delivered here.

## 2. Assumptions & Preconditions

- `A1` **(Baseline):** `9fa2fac` is the first commit on `main` and holds the scaffold, the corpus, and the draft of this spec. It exists only locally and must not be pushed before `T7`, since the current workflow would fail.
- `A2` **(Toolchain, checked 2026-12-22):** the reference machine has `uv 0.12.22`, Docker `29.1.3`, Compose `v5.5.0`, and GNU Make `4.4.1`. Python 3.12 is absent and is installed by `uv`. `gitleaks` is absent and runs from its container image.
- `A3` **(Qdrant image, probed 2026-12-22):** `qdrant/qdrant:v1.20.4-unprivileged` (`sha256:da8c67842e3d12bf4c553f43187e5777a23eaa73a40ed9014a14f6d7198a048c`) runs as uid `1000`, reports version `1.20.4`, and answers `200` on `/readyz`. It has `bash` but neither `curl` nor `wget`, so the healthcheck uses bash `/dev/tcp`, which was verified. It satisfies the blueprint minimum of `v1.15.3`. `v1.21.0` is not used because it was published one day before this draft.
- `A4` **(gitleaks image, probed 2026-12-22):** `ghcr.io/gitleaks/gitleaks:v8.30.1` (`sha256:c00b6bd0aeb3071cbcb79009cb16a60dd9e0a7c60e2be9ab65d25e6bc8abbb7f`) exits `1` on a fake GitHub token, both staged (`git --staged`) and committed (`git`), with the repository mounted read-only. The probe ran as container root over a repository owned by uid `1000`, so an owner mismatch does not trigger Git's `dubious ownership` error with this image.
- `A5` **(Unverified):** writes by uid `1000` to a named volume, and their survival when the container is recreated, were not probed. `S3.3` tests them.
- `A6`: No task needs `ANTHROPIC_API_KEY`. The first consumer is Phase 3.
- `A7` **(Dependencies):** `T1` declares and locks every Phase 0 dependency. Runtime: `pydantic`, `pydantic-settings`, `pyyaml`, `typer`, `httpx`. Development: `pytest`, `pytest-cov`, `diff-cover`, `ruff`, `mypy`, `types-PyYAML`, `pip-audit`. Logging uses the standard library. Qdrant is called over REST with `httpx`; `qdrant-client` arrives with its first consumer in Phase 2.

## 3. Acceptance Criteria (Deterministic & Falsifiable)

### `S1`: Reproducible environment and command contract

- **`S1.1`:**
  - **Given:** a clean clone on Linux with `uv`, Docker, and `make`, and without Python 3.12.
  - **When:** `make setup` runs.
  - **Then:** it exits `0`, `.venv/bin/python --version` reports `3.12.x`, and `uv.lock` is unchanged. If `uv.lock` does not match `pyproject.toml`, it exits non-zero without rewriting the lock.
- **`S1.2`:**
  - **Given:** a completed setup and a tree without defects.
  - **When:** `make lint`, `make fmt`, `make test`, and `make build` run.
  - **Then:** each exits `0`. `lint` runs `ruff check` and `mypy --strict` over `src` and `tests`; `fmt` modifies no file; `test` runs without a Docker CLI, a Docker daemon, or network access; `build` produces one wheel in `dist/` that contains `rag_system` and no file from `knowledge-base/`.
- **`S1.3`:**
  - **Given:** a temporary copy of the project with one injected defect: an unused import, a type error, a misformatted file, or a failing test.
  - **When:** the matching target runs (`lint`, `lint`, `fmt`, `test`).
  - **Then:** it exits non-zero and its output names the defective file.
- **`S1.4`:**
  - **Given:** a change against `DIFF_BASE` (default `origin/main`, or `main` when that ref does not exist).
  - **When:** `make test-diff` runs.
  - **Then:** it exits `0` when at least `90%` of changed executable lines in `src/` are covered or when no such line changed, and non-zero below `90%`. An unresolvable explicit `DIFF_BASE` exits non-zero and names the ref.
- **`S1.5`:**
  - **Given:** a clean tree.
  - **When:** `make release` runs.
  - **Then:** it builds the wheel, prints a line starting with `DRY_RUN`, and exits `0` without creating a tag, uploading, or pushing.
- **`S1.6`:**
  - **Given:** a temporary copy of the project with a misformatted Python file.
  - **When:** `make fmt-fix` and then `make fmt` run.
  - **Then:** both exit `0`, and only the misformatted file changed.

### `S2`: Validated configuration

**Sources:** the YAML path is `configs/settings.yaml` relative to the working directory, unless the process environment sets `RAG_CONFIG_FILE`. `.env` is read from the working directory. Settings consume `RAG_`-prefixed variables (nested with `__`) and `ANTHROPIC_API_KEY`; every other variable, such as the Compose-only `QDRANT_HOST_PORT`, is ignored. `RAG_CONFIG_FILE` is rejected as unknown when it appears in `.env`.

- **`S2.1`:**
  - **Given:** the same key set in `configs/settings.yaml`, `.env`, and the process environment (for example `qdrant.url` and `RAG_QDRANT__URL`).
  - **When:** settings load.
  - **Then:** the process environment wins over `.env`, and `.env` wins over YAML.
- **`S2.2`:**
  - **Given:** an invalid configuration: an unknown YAML key, an unknown `RAG_` variable in the environment or `.env`, a non-HTTP(S) `qdrant.url`, a `qdrant.timeout_seconds` that is not greater than `0`, an unknown `log_level`, or a missing or malformed YAML file.
  - **When:** `rag doctor` runs.
  - **Then:** it exits `2`, stderr names the offending key or file without echoing the rejected value, and no network call is made.
- **`S2.3`:**
  - **Given:** `ANTHROPIC_API_KEY` set to a sentinel value.
  - **When:** the settings object is passed to `repr`, `str`, and `model_dump_json`, and `rag doctor` runs.
  - **Then:** the sentinel appears in none of the outputs. With the variable unset, settings still load.
- **`S2.4`:**
  - **Given:** `.env.example`.
  - **When:** it is loaded as the `.env` file.
  - **Then:** settings validate, it holds no real credential, `git check-ignore .env` exits `0`, and `git check-ignore .env.example` exits `1`.

### `S3`: Local Qdrant

- **`S3.1`:**
  - **Given:** Docker is running and the configured ports are free.
  - **When:** `docker compose up -d --wait` runs.
  - **Then:** it exits `0` within `60` seconds after the image is present, the service is `healthy`, and `GET /` reports version `1.20.4`.
- **`S3.2`:**
  - **Given:** `docker-compose.yml`.
  - **When:** the contract test parses it as YAML, without the Docker CLI.
  - **Then:** the image is the digest from `A3`; every published port binds to `127.0.0.1`; the environment sets `QDRANT__TELEMETRY_DISABLED` (double underscore) to `true`; `no-new-privileges` is set and all capabilities are dropped; a memory limit is set; and storage uses a named volume.
- **`S3.3`:**
  - **Given:** a healthy Qdrant with a uniquely named test collection that has one dense and one sparse vector (`IDF` modifier) and one point.
  - **When:** the container is replaced with `docker compose up -d --force-recreate --wait`.
  - **Then:** the collection and its point are still readable. The test then deletes only its own collection and never removes the volume.
- **`S3.4`:**
  - **Given:** a developer machine or CI runner with Docker.
  - **When:** `make e2e` runs.
  - **Then:** it starts Qdrant, runs the tests marked `e2e`, and exits `0`. If Docker is unavailable it exits non-zero and does not report skipped tests as success.

### `S4`: Logging base

**Initial allowlist:** `component`, `operation`, `duration_ms`, `status`, `status_code`, `attempt`, `error_type`, `qdrant_version`. The envelope keys of `S4.1` and the exception metadata of `S4.4` are produced by the formatter and cannot be overridden by a field. An allowlisted value is emitted only if it is a string, number, boolean, or null; any other type becomes `[REDACTED]`. `event` is a static name matching `^[a-z][a-z0-9_.]*$`; any other value becomes `[REDACTED]`.

- **`S4.1`:**
  - **Given:** configured logging and a bound correlation ID.
  - **When:** an event is logged.
  - **Then:** stderr receives exactly one line of valid JSON with `timestamp` (UTC, ISO 8601), `level`, `event`, `logger`, and `correlation_id`, which is `null` when none is bound. Values that contain newlines do not produce extra lines.
- **`S4.2`:**
  - **Given:** two concurrent `asyncio` tasks with different correlation IDs.
  - **When:** both log.
  - **Then:** each line carries the ID of its own task.
- **`S4.3`:**
  - **Given:** an event with a field outside the allowlist (for example `query`, `text`, or `salary`), or an allowlisted field holding a dict or list, whose value contains a sentinel.
  - **When:** it is logged at any level.
  - **Then:** the field name appears with the value `[REDACTED]`, and the sentinel appears nowhere in the output.
- **`S4.4`:**
  - **Given:** an exception whose message contains a sentinel, including through an explicit cause (`__cause__`), an implicit context (`__context__`), and the members of a nested `BaseExceptionGroup`.
  - **When:** it is logged with exception information.
  - **Then:** the output holds the exception type and the file, line, and function of each frame for every exception that Python would display, and does not contain the sentinel.
- **`S4.5`:**
  - **Given:** a third-party library that logs through the standard `logging` module with a sentinel in its message, including a sentinel that matches the `event` pattern.
  - **When:** the record reaches the root handler.
  - **Then:** the line is valid JSON with the library's logger name and level, and its message is always replaced by `[REDACTED]`: only records emitted through the `rag_system` structured logger can show an `event`.

### `S5`: Diagnosis

- **`S5.1`:**
  - **Given:** valid configuration and a healthy Qdrant.
  - **When:** `make doctor` runs (it calls `rag doctor`).
  - **Then:** it exits `0` and prints one `OK` line each for Python version, configuration, and Qdrant, including the server version.
- **`S5.2`:**
  - **Given:** valid configuration and a Qdrant that is stopped, not ready, unresponsive, or older than `1.15.3`.
  - **When:** `rag doctor` runs.
  - **Then:** it exits `1` within `qdrant.timeout_seconds + 2` seconds, prints a `FAIL` line for Qdrant with the cause and a suggested command, and shows no traceback.
- **`S5.3`:**
  - **Given:** a reported Python version other than `3.12.x`, simulated in the test.
  - **When:** `rag doctor` runs.
  - **Then:** it exits `1` and prints a `FAIL` line for Python with the found and required versions. If the configuration is also invalid, the exit code is `2`.

### `S6`: Security scan and CI

- **`S6.1`:**
  - **Given:** a clean tree, in the primary checkout or in a linked git worktree.
  - **When:** `make scan` runs.
  - **Then:** it runs gitleaks (image from `A4`, over history and staged changes, with `--redact`), the `ruff` `S` security rules, and `pip-audit` over the locked dependencies, and exits `0`.
- **`S6.2`:**
  - **Given:** one of the three scanners reports a finding or cannot run.
  - **When:** `make scan` runs.
  - **Then:** the remaining scanners still run, the output names the failing scanner, and the target exits non-zero.
- **`S6.3`:**
  - **Given:** `.github/workflows/ci.yml`.
  - **When:** the workflow contract test parses it.
  - **Then:** it triggers on pull requests to and pushes on `main`; the jobs are exactly `lint` (with `fmt`), `test`, `scan`, `build`, and `e2e`; pull requests also run `make test-diff`; every `run` step that calls `make` names an existing target; permissions are only `contents: read`; every `actions/checkout` step sets `fetch-depth: 0` and `persist-credentials: false`; every action is pinned to a 40-character commit SHA; every job has a timeout; and no secret is referenced.
- **`S6.4`:**
  - **Given:** the user's authorization to push `main` and to open one pull request. Route: human-only.
  - **When:** the first `push` run and the first `pull_request` run on GitHub finish.
  - **Then:** all jobs of both runs conclude with `success`, `make test-diff` ran in the pull request run, and both run URLs are recorded in `handoff.md`.

### `S7`: Project documentation

- **`S7.1`:**
  - **Given:** `docs/product-brief.md`, `docs/adr/0001-stack.md`, and `GLOSSARY.md`.
  - **When:** the documentation test searches them for template placeholders (`<...>`).
  - **Then:** none remain, and ADR-0001 contains the literals `Python 3.12`, `FastAPI`, `Qdrant`, and `make`, and does not name `just` as a task runner. Consistency of the prose with `docs/ARCHITECTURE.md` is checked by the human reviewer, not by this test.
- **`S7.2`:**
  - **Given:** the README quickstart.
  - **When:** its commands run in order on a clean clone.
  - **Then:** each exits `0`, the last one is `make doctor`, and the output is recorded in `handoff.md`. `README.md` and `AGENTS.md` no longer say that there is nothing to run or that the targets are stubs.

## 4. Non-Functional Requirements

| Axis | Target / Justification |
| :--- | :--- |
| **Performance** | `make lint`, `make fmt`, and `make test` each finish in `<= 60 s` on the reference machine (4 cores, 14 GB RAM) with a warm cache. |
| **Security** | Loopback-only Qdrant, non-root container, digest-pinned images, SHA-pinned actions, locked dependencies, read-only CI token, no CI secrets. |
| **Accessibility** | N/A: no user interface. CLI status uses the words `OK` and `FAIL`, not color alone. |
| **Privacy/PII** | Log fields are redacted unless allowlisted (`S4.3`–`S4.5`). Qdrant telemetry is disabled. |
| **Availability** | Qdrant calls have an explicit timeout; `rag doctor` never hangs (`S5.2`). |
| **Cost** | `$0`: no paid API call is possible from this change. |
| **Compatibility** | Python `3.12` only; Qdrant server `>= 1.15.3`. Linux is the supported development platform. |

## 5. Risks, Edge Cases & Failure Modes

- **R1, unauthenticated Qdrant:** any local process can read it, and Phase 2 will store fictional salary data there. Accepted for local development because the port is loopback-only. Any non-local deployment must add an API key and TLS under its own spec.
- **R2, port conflict:** `docker compose up` fails if `6333` is in use. `QDRANT_HOST_PORT` changes the host port; `.env.example` documents that `RAG_QDRANT__URL` must be changed with it.
- **R3, new advisories:** `pip-audit` can fail an unchanged tree when an advisory is published. This is intended; exceptions name the advisory ID, reason, and expiry date in the repository.
- **R4, over-redaction:** the allowlist can hide useful diagnostic data. Adding a field is an explicit, reviewed change on a high-risk surface.
- **R5, data loss:** no target removes the Qdrant volume. Deleting it is a manual action.

## 6. Boundaries & Out of Scope

- **In Scope:** Packaging, command contract, configuration, local Qdrant, logging base, `rag doctor`, CI verification jobs, and the unfilled project documents.
- **Out of Scope:**
  - `configs/pricing.yaml` and budget limits: they arrive with their first consumer in Phase 3, where prices are checked again. This narrows the Phase 0 description of `configs/`.
  - Domain models, ports, and RBAC: Phases 1 and 2. No empty packages are created for them.
  - `web/` and its tooling: Phase 8.
  - Application container images: the generated files in `docker/` stay unused and unmodified until Phases 7 and 8 replace them.
  - SBOM, signing, deployment, and promotion jobs: removed from CI until there is an artifact to publish (Phase 9).
