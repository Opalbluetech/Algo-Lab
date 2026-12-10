#!/usr/bin/env bash
# Runs the live framework cycle every 5 minutes (30 s after each 5-minute bar) while the codespace is up.
# It goes through scripts/wine/wine_python.sh, so the same gates as on the servers apply: the kill switch,
# DRY_RUN, the enabled strategies and the validation gate. It places no order unless all of them allow it.
# Started and stopped by scripts/codespace.sh.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOGS="$HOME/.cache/algolab-run"
INTERVAL=300
mkdir -p "$LOGS"

while true; do
  now=$(date +%s)
  next=$(( (now / INTERVAL + 1) * INTERVAL + 30 ))
  sleep $(( next - now ))
  bash "$ROOT/scripts/wine/wine_python.sh" -m algolab.live.pipeline >>"$LOGS/framework.log" 2>&1 || true
done
