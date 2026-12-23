# Unified 10-verb command contract: local runs, hooks, and CI use these same targets.
# Only `setup` changes the environment. The other targets use it as it is, without network access.

SHELL := /usr/bin/env bash
.SHELLFLAGS := -euo pipefail -c

RUN := uv run --no-sync
PYTHON_PATHS := src tests

.PHONY: help setup lint fmt fmt-fix test test-diff build scan e2e release doctor

help:
	@echo 'Available targets: setup lint fmt fmt-fix test test-diff build scan e2e release doctor'

setup:
	uv sync --locked

lint:
	$(RUN) ruff check $(PYTHON_PATHS)
	$(RUN) mypy --strict $(PYTHON_PATHS)

fmt:
	$(RUN) ruff format --check $(PYTHON_PATHS)

fmt-fix:
	$(RUN) ruff format $(PYTHON_PATHS)

test:
	$(RUN) pytest -m "not e2e"

test-diff:
	@echo "TODO: configure 'test-diff' in Makefile" >&2; exit 1

build:
	uv build --wheel --clear

scan:
	@echo "TODO: configure 'scan' in Makefile" >&2; exit 1

# Leaves Qdrant running, for `make doctor` and for local work.
e2e:
	docker compose up -d --wait --wait-timeout 60
	$(RUN) pytest -m e2e tests/integration

release: build
	@echo "DRY_RUN: built $$(ls dist/*.whl); no tag, upload, or push was made"

doctor:
	@echo "TODO: configure 'doctor' in Makefile" >&2; exit 1
