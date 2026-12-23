# Handoff Log: `00-foundation`

- **Spec:** `specs/00-foundation/spec.md`
- **Tasks:** `specs/00-foundation/tasks.md`
- **Current Phase:** `Complete`
- **Author Agent:** `claude`
- **Created:** `2026-12-22`

---

## 1. Handoff Status

- **Spec Status:** `Approved`
- **Completed Tasks:** `T1`–`T9`
- **Pending Tasks:** `None`

---

## 2. Spec-Challenge & Review Notes

- Pending. Tier 3 requires a cross-vendor Spec-Challenge before human approval.
- **Parent evidence (2026-12-22):** `git log` reports one commit on `main`, `9fa2fac9cdbbe80b2aa76e5665f1aa42f189f2c5` (110 files), and it has not been pushed. gitleaks reported `no leaks found` on its staged content. Files under `.git/` are not readable in reviewer mode and are not needed for this review.
- **Parent evidence, probes run by the author (2026-12-22):**
  - Versions: `uv 0.12.22`; Docker `29.1.3`; Compose `v5.5.0`; GNU Make `4.4.1`; `gh 2.46.0`; `python3.12` and `gitleaks` not on `PATH`.
  - Qdrant `v1.20.4-unprivileged`: `docker inspect` gave digest `sha256:da8c67842e3d12bf4c553f43187e5777a23eaa73a40ed9014a14f6d7198a048c` and `user=1000:1000`; `GET /` returned `"version":"1.20.4"`; `GET /readyz` returned `all shards are ready`; `which curl wget bash` found only `/usr/bin/bash`; the in-container `/dev/tcp` request returned `HTTP/1.0 200 OK`.
  - gitleaks `v8.30.1`: digest `sha256:c00b6bd0aeb3071cbcb79009cb16a60dd9e0a7c60e2be9ab65d25e6bc8abbb7f`; with a fake token on a `:ro` mount, `git --staged --redact /repo` and `git --redact /repo` each reported `leaks found: 1` and exited `1`. The container ran as root over files owned by uid `1000`.
  - Not probed: `docker compose up --wait` and volume persistence (`S3.1` and `S3.3` test them).
- **Round 1 (gemini): `NOT_READY`, addressed.** Accepted: full-history checkout, task coverage of `S1.4` and `S2.3`, dependency ownership, log allowlist and exception chains, `fmt-fix`, Python-version failure, configuration sources, telemetry key, task split and ordering, probe evidence, and the scope of `S7.1`. Not accepted: UID mapping for gitleaks, because the probe above shows that an owner mismatch does not fail.
- **Last round (gemini): `READY`.** The reviewer runs record it as round 3 because the attempt without a verdict was numbered too. Its notes were then moved into `S4.5`, `S6.1`, `T6`, and `T8`, and the baseline was recorded, so a new round is required:
  - `T3`: redact `event` for every record that was not emitted through the `rag_system` structured logger, even when its message matches the event pattern. Test `S4.5` with a sentinel that matches `^[a-z][a-z0-9_.]*$`.
  - `T6`: in a git worktree, `.git` is a file that points outside the mounted directory. `scripts/scan.sh` must also mount the git common directory read-only at its own absolute path.
  - `T8`: edit only the stub note under `## Commands` in `AGENTS.md`.
- **Final round (gemini): `READY`, receipt current.** Binding notes for the builders, not in the spec so that the receipt stays valid:
  - `T7`: every CI job installs a pinned `uv` through a SHA-pinned action and runs `make setup` before its verification target. `test_ci_workflow.py` asserts both.
  - `T4`: `docker-compose.yml` sets a fixed top-level project `name:`, so sibling worktrees and clean clones do not start a second Qdrant on the same port.
  - `T2`: float settings reject `NaN` and infinity.
  - `T3`: non-finite numbers in log fields become `[REDACTED]`, and JSON is serialized with `allow_nan=False`.
- **Build evidence (`claude`, inline, 2026-12-22):**
  - Each task was observed failing before its implementation. `make test`: 213 passed in 26 s. `make e2e`: 3 passed, twice in a row, with no collection left behind.
  - `make test` also passed in a container without network, Docker CLI, or `uv` cache (checked at `T1`).
  - `A5` is settled: uid `1000` writes to the named volume, and the data survives the replacement of the container (`S3.3`).
  - `S6.1` in a linked worktree, with the real scanners: exit `0` on a clean tree, and `FAIL gitleaks (staged changes)` with a fake token, which was not printed.
  - **Finding:** gitleaks `v8.30.1` exits `0` and reports `no leaks found` when it cannot read the repository. `scripts/scan.sh` therefore also fails on its error log and on a history scan without commits.
  - `actionlint` reports no problem in `ci.yml`. The workflow has not run on GitHub yet (`T9`).
- **Quickstart on a clean clone (`S7.2`, `S1.1`), at `dd2a946`,** with an empty `uv` Python directory. Download and package lines are omitted:

  ```text
  $ make setup
  Downloading cpython-3.12.15-linux-x86_64-gnu (download) (32.7MiB)
  Installed 60 packages in 295ms
  exit 0
  $ cp .env.example .env
  exit 0
  $ docker compose up -d --wait
   Container rag-system-qdrant-1 Healthy
  exit 0
  $ make doctor
  OK Python 3.12.15
  OK Configuration
  OK Qdrant 1.20.4
  exit 0
  ```

  `uv.lock` was unchanged. Qdrant was already running, because the fixed project name is shared between clones.
- **Audit attempts 1 and 2 (gemini):**
  - Attempt 1 gave no verdict: the reviewer CLI was denied the read of `audit-r1.impact`, a file that the runner had not created.
  - Attempt 2: `FAIL` on `S2.2`, accepted and fixed. An unknown `RAG_` variable nested under a known scalar was dropped silently, and nested unknown variables were attributed to the YAML file. Variable names are now checked against the settings model before the merge.
- **First CI runs (`S6.4`), authorized by the user on 2026-12-22:**
  - `push` to `main` at `0f0aebd`: `lint`, `test`, `scan`, `build`, and `e2e` concluded with `success`. https://github.com/fededlV/rag_system/actions/runs/51211224937
  - `pull_request` #1: the same five jobs concluded with `success`, and `make test-diff` ran. https://github.com/fededlV/rag_system/actions/runs/51211401328
- The first challenge attempt produced no verdict: the reviewer CLI denied a read of `.git/refs/heads/main`.

---

## 3. Delegation Sessions

| Task | Agent | Model | Session ID | Worktree | Updated |
| :--- | :--- | :--- | :--- | :--- | :--- |
| challenge-r1 | gemini | gemini-4-carbon-high | 6812a98d-77a6-4320-9050-a0c38f362e1d | - | 2026-12-22 |
| challenge-r2 | gemini | gemini-4-carbon-high | 30668785-7253-4c1c-8f89-d6943ac25170 | - | 2026-12-22 |
| challenge-r3 | gemini | gemini-4-carbon-high | 5d802d82-bd33-412f-ad7a-b23921d8df94 | - | 2026-12-22 |
| challenge-r4 | gemini | gemini-4-carbon-high | daaa1803-161d-45a4-8085-19463b9237ad | - | 2026-12-22 |
| audit-r1 | gemini | gemini-4-carbon-high | a590e21c-b842-4d21-b0c8-203390f1ba6b | - | 2026-12-22 |
| audit-r2 | gemini | gemini-4-carbon-high | 814344d2-9f77-4b6c-a44e-c5ba7c2205fc | - | 2026-12-22 |
| audit-r3 | gemini | gemini-4-carbon-high | c42edc85-4914-4ebf-9575-377759d0d69f | - | 2026-12-22 |

---

## 4. Prompt Versions

| Task | Prompt ID@Version | Builder Model | Verifier Model | RDD Receipt | Findings |
| :--- | :--- | :--- | :--- | :--- | :--- |
| challenge-r1 | architect/spec-challenge@v4 | - | gemini-4-carbon-high | - | - |
| challenge-r2 | architect/spec-challenge@v4 | - | gemini-4-carbon-high | - | NOT_READY |
| challenge-r3 | architect/spec-challenge@v4 | - | gemini-4-carbon-high | - | READY |
| challenge-r4 | architect/spec-challenge@v4 | - | gemini-4-carbon-high | - | READY |
| audit-r1 | reviewer/adversarial-diff-review@v5 | - | gemini-4-carbon-high | - | - |
| audit-r2 | reviewer/adversarial-diff-review@v5 | - | gemini-4-carbon-high | - | FAIL |
| audit-r3 | reviewer/adversarial-diff-review@v5 | - | gemini-4-carbon-high | - | PASS |

---

## 5. Durable Decisions & Rationale

| Date | Actor | Decision | Rationale / Tradeoff | Ref |
| :--- | :--- | :--- | :--- | :--- |
| `2026-12-22` | `claude`, accepted by the user | Defer `configs/pricing.yaml` to Phase 3 | No consumer in Phase 0; prices are checked when first used | Spec §6 |
| `2026-12-22` | `claude`, accepted by the user | Remove SBOM, signing, and deployment jobs from CI | They are placeholders with no artifact to act on | `S6.3` |
| `2026-12-22` | `claude`, accepted by the user | Allowlist log fields instead of denylisting | New fields are redacted by default | `S4.3` |
| `2026-12-22` | `claude`, accepted by the user | Pin Qdrant `v1.20.4` rather than `v1.21.0` | The newer release was one day old | `A3` |
| `2026-12-22` | `claude` | Build on the branch `feat/00-foundation` | `main` stays as it was until the user authorizes `T9` | `S6.4` |
| `2026-12-22` | `claude` | Resolve the setting layers in `config.py`, with pydantic-settings only for parsing `.env` | Unknown variables are rejected, and each error names its source | `S2` |
| `2026-12-22` | `claude` | `rag doctor` does not configure logging yet | Its output is for people; the first consumer of the logger arrives in a later phase | `S4`, `S5` |
