#!/usr/bin/env bash
# Full local check: lint, format check, type check and tests for every project.
# Usage: ./tools/check.sh
# The api environment lives on C: (D: is short of space); see tools/check.ps1.
set -euo pipefail
repo="$(cd "$(dirname "$0")/.." && pwd)"
run_project() {
  local name="$1" paths="$2"
  cd "$repo/$name"
  for step in "ruff check $paths" "ruff format --check $paths" "pyright" "pytest"; do
    echo "==> [$name] uv run $step"
    # shellcheck disable=SC2086
    uv run $step
  done
}
(unset UV_PROJECT_ENVIRONMENT; run_project engine ". ../tools")
(export UV_PROJECT_ENVIRONMENT="${LOCALAPPDATA}/nsched/venv-api"; run_project api ".")
echo "All checks passed."
