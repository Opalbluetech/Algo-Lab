#!/usr/bin/env bash
# Runs Python on the Windows Python inside the Wine prefix. The live cycle needs this on Linux: the MetaTrader5
# package imports only on Windows, so the framework timer on the VPS and in Codespaces starts through here.
#
#   scripts/wine/wine_python.sh -m algolab.live.pipeline
#
# Fails closed: if the Windows Python is missing, nothing runs.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
export WINEPREFIX="${MT5_WINEPREFIX:-$HOME/.mt5_wine}"
export WINEDEBUG="${WINEDEBUG:--all}"
PY_EXE="$WINEPREFIX/drive_c/Python313/python.exe"

if [[ ! -f "$PY_EXE" ]]; then
  echo "Windows Python not found at $PY_EXE. Run scripts/wine/setup_wine_mt5.sh first. Nothing was run." >&2
  exit 1
fi
export PYTHONPATH="$(winepath -w "$ROOT/src")"
cd "$ROOT"
exec wine "$PY_EXE" "$@"
