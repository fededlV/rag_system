# Unified 10-verb command contract: local runs, hooks, and CI use these same targets.
# Only `setup` changes the environment. The other targets use it as it is, and only `scan` needs
# the network, for its lists of vulnerabilities.

SHELL := /usr/bin/env bash
.SHELLFLAGS := -euo pipefail -c

RUN := uv run --no-sync
WEB := npm --prefix web
PYTHON_PATHS := src tests

.PHONY: help setup lint fmt fmt-fix test test-diff build scan e2e release doctor

help:
	@echo 'Available targets: setup lint fmt fmt-fix test test-diff build scan e2e release doctor'

setup:
	uv sync --locked
	$(WEB) ci --ignore-scripts

lint:
	$(RUN) ruff check $(PYTHON_PATHS)
	$(RUN) mypy --strict $(PYTHON_PATHS)
	$(WEB) run lint

fmt:
	$(RUN) ruff format --check $(PYTHON_PATHS)
	$(WEB) run fmt

fmt-fix:
	$(RUN) ruff format $(PYTHON_PATHS)
	$(WEB) run fmt-fix

test:
	$(RUN) pytest -m "not e2e and not model"
	$(WEB) run test

# The minimum for `web/` is for each file, and not for the changed lines. `src/` is
# compared with origin/main, or with main if that ref does not exist. Override: DIFF_BASE=<ref>.
test-diff:
	@base="$${DIFF_BASE:-}"; \
	if [[ -z "$$base" ]]; then \
	  base=main; \
	  if git rev-parse --quiet --verify origin/main >/dev/null; then base=origin/main; fi; \
	fi; \
	if ! git rev-parse --quiet --verify "$$base^{commit}" >/dev/null; then \
	  echo "DIFF_BASE '$$base' is not a known commit" >&2; exit 1; \
	fi; \
	$(RUN) pytest -m "not e2e and not model" --cov=src --cov-report=xml:build/coverage.xml; \
	$(RUN) diff-cover build/coverage.xml --compare-branch "$$base" --include-untracked \
	  --include 'src/**' --show-uncovered --fail-under 90
	$(WEB) run test:coverage

build:
	uv build --wheel --clear
	$(WEB) run build
	$(WEB) run check-bundle

scan:
	@scripts/scan.sh

# Tests marked `model` need the real model files: `uv run --no-sync pytest -m model`.
# Leaves Qdrant running, for `make doctor` and for local work.
e2e:
	$(WEB) run build
	docker compose up -d --wait --wait-timeout 60
	$(RUN) pytest -m "e2e and not model" tests/integration

release: build
	@echo "DRY_RUN: built $$(ls dist/*.whl); no tag, upload, or push was made"

doctor:
	$(RUN) rag doctor
