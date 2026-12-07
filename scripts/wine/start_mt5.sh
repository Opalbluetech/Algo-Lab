#!/usr/bin/env bash
# Starts the MetaTrader 5 terminal in portable mode (its settings stay inside the Wine prefix).
# It needs a display: the VPS runs it under xvfb-run (deploy/systemd/algolab-mt5.service); in Codespaces
# startup.sh starts it on the virtual screen, and you log in once through noVNC.
set -euo pipefail

export WINEPREFIX="${MT5_WINEPREFIX:-$HOME/.mt5_wine}"
export WINEDEBUG="${WINEDEBUG:--all}"
MT5_EXE="$WINEPREFIX/drive_c/Program Files/MetaTrader 5/terminal64.exe"
[[ -f "$MT5_EXE" ]] || { echo "MetaTrader 5 is not installed at $MT5_EXE. Run scripts/wine/setup_wine_mt5.sh." >&2; exit 1; }
exec wine "$MT5_EXE" /portable
