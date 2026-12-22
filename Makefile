# Unified 10-Verb Command Contract (Makefile fallback)
# Auto-wired from detected project manifests; replace remaining TODOs as needed.

SHELL := /usr/bin/env bash
.SHELLFLAGS := -euo pipefail -c

.PHONY: help setup lint fmt fmt-fix test test-diff build scan e2e release doctor

help:
	@echo 'Available targets: setup lint fmt fmt-fix test test-diff build scan e2e release doctor'

setup:
	@echo "TODO: configure 'setup' in Makefile" >&2; exit 1

lint:
	@echo "TODO: configure 'lint' in Makefile" >&2; exit 1

fmt:
	@echo "TODO: configure 'fmt' in Makefile" >&2; exit 1

fmt-fix:
	@echo "TODO: configure 'fmt-fix' in Makefile" >&2; exit 1

test:
	@echo "TODO: configure 'test' in Makefile" >&2; exit 1

test-diff:
	@echo "TODO: configure 'test-diff' in Makefile" >&2; exit 1

build:
	@echo "TODO: configure 'build' in Makefile" >&2; exit 1

scan:
	@echo "TODO: configure 'scan' in Makefile" >&2; exit 1

e2e:
	@echo "TODO: configure 'e2e' in Makefile" >&2; exit 1

release:
	@echo "TODO: configure 'release' in Makefile" >&2; exit 1

doctor:
	@echo "TODO: configure 'doctor' in Makefile" >&2; exit 1
