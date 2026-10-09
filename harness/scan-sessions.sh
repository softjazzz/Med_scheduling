#!/usr/bin/env bash
# Wrapper so Windows can call scan-sessions.mjs through `wsl ... bash -l`.
set -euo pipefail
exec node "$(dirname "$0")/scan-sessions.mjs" "${NSCHED_DSH_HOME:-$HOME/.local/share/nsched-dsh}" "$@"
