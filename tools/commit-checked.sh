#!/usr/bin/env bash
# Run the full check and commit only if it passes.
# Usage: tools/commit-checked.sh "message"   (message via -F file also fine: tools/commit-checked.sh -F file)
set -euo pipefail
cd "$(dirname "$0")/.."
powershell -NoProfile -ExecutionPolicy Bypass -Command "\$env:PATH = \"\$env:APPDATA\Python\Python311\Scripts;\$env:PATH\"; ./tools/check.ps1; if (\$LASTEXITCODE -ne 0) { exit 1 }"
git add -A
if [ "$1" = "-F" ]; then git commit -q -F "$2"; else git commit -q -m "$1"; fi
git log --oneline -1
