#!/usr/bin/env bash
# Run every security scanner, even after one fails, and exit non-zero if any of them did.
set -uo pipefail

readonly GITLEAKS_IMAGE="ghcr.io/gitleaks/gitleaks:v8.30.1@sha256:c00b6bd0aeb3071cbcb79009cb16a60dd9e0a7c60e2be9ab65d25e6bc8abbb7f"

cd "$(git rev-parse --show-toplevel)" || exit 1
root=$(pwd -P)
common=$(git rev-parse --path-format=absolute --git-common-dir) || exit 1
work=$(mktemp -d) || exit 1
trap 'rm -rf "$work"' EXIT

failed=0
run() {
  local name=$1
  shift
  echo "== $name"
  if "$@"; then
    echo "OK $name"
  else
    echo "FAIL $name (exit code $?)" >&2
    failed=1
  fi
}

gitleaks() {
  local mounts=(--volume "$root:$root:ro")
  # In a linked worktree, .git is a file that points to a directory outside the worktree.
  if [[ $common != "$root"/* ]]; then
    mounts+=(--volume "$common:$common:ro")
  fi
  docker run --rm --network none --user "$(id -u):$(id -g)" "${mounts[@]}" "$GITLEAKS_IMAGE" \
    git --redact --no-banner --no-color "$@" "$root" 2>&1 | tee "$work/gitleaks.log"
  local code=$?
  ((code == 0)) || return "$code"
  # gitleaks exits 0 and reports no leaks when it cannot read the repository.
  if grep -qE '(^| )(ERR|FTL)( |$)' "$work/gitleaks.log"; then
    return 1
  fi
}

gitleaks_history() {
  gitleaks || return
  if ! grep -qE '(^| )[1-9][0-9]* commits scanned' "$work/gitleaks.log"; then
    echo "gitleaks scanned no commit" >&2
    return 1
  fi
}

pip_audit() {
  uv export --quiet --locked --all-groups --no-emit-project --format requirements-txt \
    --output-file "$work/requirements.txt" >/dev/null || return
  uv run --no-sync pip-audit --requirement "$work/requirements.txt" --require-hashes \
    --disable-pip --strict --progress-spinner off
}

run "gitleaks (history)" gitleaks_history
run "gitleaks (staged changes)" gitleaks --staged
# --select replaces the configuration, so the exception for `assert` is repeated here.
run "ruff (security rules)" uv run --no-sync ruff check --select S --ignore S101 src tests
run "pip-audit" pip_audit
run "npm audit" npm --prefix web audit

exit "$failed"
