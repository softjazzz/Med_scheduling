#!/usr/bin/env bash
# Bridge checks without a model (S05-Q13): type check and unit tests. Run in WSL;
# tools/check.ps1 calls it through `wsl -d DSH-Ubuntu`.
source "$(dirname "$0")/common.sh"
sync_harness
cd "$HARNESS_DIR"
npx tsc -p nsched-bridge/tsconfig.json
node --test nsched-bridge/test/*.test.mjs
