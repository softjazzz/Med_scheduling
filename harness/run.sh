#!/usr/bin/env bash
# Start the DSH host with the nsched-bridge plugin, in WSL (S05 plan §8).
#   harness/run.sh            sync, install if needed, start (foreground)
# Reads DEEPSEEK_API_KEY and NSCHED_BRIDGE_TOKEN from the repository .env.
# The business service must listen on the WSL gateway address (NAT mode); set
# NSCHED_API_URL to override the default http://<gateway>:8000.
source "$(dirname "$0")/common.sh"
sync_harness
if [ ! -d "$DSH_HOME/profiles/$PROFILE" ]; then
  mkdir -p "$DSH_HOME"
  npx dsh --profile "$PROFILE" --from-default-profile web --dump-config > /dev/null
  npx dsh plugin --profile "$PROFILE" add "link:$HARNESS_DIR/nsched-bridge"
fi
cp "$HARNESS_DIR/profile/cordis.patch.yml" "$DSH_HOME/profiles/$PROFILE/cordis.patch.yml"

DEEPSEEK_API_KEY="$(env_value DEEPSEEK_API_KEY)"
NSCHED_BRIDGE_TOKEN="$(env_value NSCHED_BRIDGE_TOKEN)"
[ -n "$DEEPSEEK_API_KEY" ] || { echo "DEEPSEEK_API_KEY is missing from .env" >&2; exit 1; }
[ -n "$NSCHED_BRIDGE_TOKEN" ] || { echo "NSCHED_BRIDGE_TOKEN is missing from .env" >&2; exit 1; }
gateway="$(ip route show default | awk '{print $3; exit}')"
export DEEPSEEK_API_KEY NSCHED_BRIDGE_TOKEN
export NSCHED_API_URL="${NSCHED_API_URL:-http://$gateway:8000}"
export NSCHED_TOOL_CATALOG="$HARNESS_DIR/tool-catalog.json"
export NSCHED_BRIDGE_PORT="${NSCHED_BRIDGE_PORT:-18790}"
echo "DSH host on 127.0.0.1:${NSCHED_DSH_PORT:-18781}, bridge on 127.0.0.1:$NSCHED_BRIDGE_PORT, service $NSCHED_API_URL"
exec npx dsh --profile "$PROFILE" --no-open --host 127.0.0.1 --port "${NSCHED_DSH_PORT:-18781}"
