# Shared by run.sh and check.sh (sourced). The harness is copied to a WSL-native
# directory before installing: npm on /mnt/d is slow, and node_modules and the DSH
# Home (sessions) must stay out of the repository (S05-Q14).
set -euo pipefail
HARNESS_SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(dirname "$HARNESS_SRC")"
HARNESS_DIR="${NSCHED_HARNESS_DIR:-$HOME/.local/share/nsched-harness}"
export DSH_HOME="${NSCHED_DSH_HOME:-$HOME/.local/share/nsched-dsh}"
PROFILE=nsched

sync_harness() {
  mkdir -p "$HARNESS_DIR"
  local changed=0
  # Reinstall only when the dependency list itself changed, not on every copy.
  for f in package.json package-lock.json; do
    [ -f "$HARNESS_SRC/$f" ] || continue
    cmp -s "$HARNESS_SRC/$f" "$HARNESS_DIR/$f" || { cp "$HARNESS_SRC/$f" "$HARNESS_DIR/"; changed=1; }
  done
  cp "$HARNESS_SRC/tool-catalog.json" "$HARNESS_SRC/scan-sessions.mjs" "$HARNESS_DIR/"
  rm -rf "$HARNESS_DIR/nsched-bridge" "$HARNESS_DIR/profile"
  cp -r "$HARNESS_SRC/nsched-bridge" "$HARNESS_SRC/profile" "$HARNESS_DIR/"
  cd "$HARNESS_DIR"
  if [ ! -d node_modules ] || [ "$changed" = 1 ]; then
    if [ -f package-lock.json ]; then npm ci --no-audit --no-fund; else npm install --no-audit --no-fund; fi
    # Keep the exact dependency tree in the repository.
    cmp -s package-lock.json "$HARNESS_SRC/package-lock.json" || cp package-lock.json "$HARNESS_SRC/"
  fi
}

# Value of KEY from the repository .env, never printed.
env_value() {
  grep -E "^$1=" "$REPO/.env" 2>/dev/null | head -1 | cut -d= -f2- | tr -d '\r"' || true
}
