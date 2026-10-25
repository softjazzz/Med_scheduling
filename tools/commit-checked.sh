#!/usr/bin/env bash
# Check, then commit exactly what was checked. Rules: tools/dev/commit_gate.py.
# Usage:
#   tools/commit-checked.sh [--mode full|focused|docs] [--focus project:test-file]... -F file
#   tools/commit-checked.sh [...] "message"
# The default mode is full (tools/check.ps1). focused needs at least one --focus test file
# (engine:tests/..., api:tests/..., web:e2e/...); docs only accepts Markdown changes.
# The checked scope is appended to the commit message; nothing is staged after the checks.
set -euo pipefail
cd "$(dirname "$0")/.."
mode=full
focus=""
message_file=""
cleanup=""
while [ $# -gt 0 ]; do
  case "$1" in
    --mode) mode="$2"; shift 2 ;;
    --focus) focus="${focus:+$focus,}$2"; shift 2 ;;
    -F) message_file="$2"; shift 2 ;;
    *)
      if [ -n "$message_file" ]; then echo "commit gate: unexpected argument $1" >&2; exit 2; fi
      message_file="$(mktemp)"; cleanup="$message_file"
      printf '%s\n' "$1" > "$message_file"; shift ;;
  esac
done
if [ -z "$message_file" ]; then echo "commit gate: a commit message is required" >&2; exit 2; fi
trap '[ -n "$cleanup" ] && rm -f "$cleanup"' EXIT
powershell -NoProfile -ExecutionPolicy Bypass -File tools/commit-gate.ps1 \
  -Mode "$mode" -Focus "$focus" -MessageFile "$(cygpath -w "$message_file" 2>/dev/null || echo "$message_file")"
