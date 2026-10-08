#!/usr/bin/env bash
# Full local check for the engine: lint, format check, type check, tests.
# Usage: ./tools/check.sh
set -euo pipefail
cd "$(dirname "$0")/../engine"
for step in "ruff check . ../tools" "ruff format --check . ../tools" "pyright" "pytest"; do
  echo "==> uv run $step"
  # shellcheck disable=SC2086
  uv run $step
done
echo "All checks passed."
