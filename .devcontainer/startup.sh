#!/usr/bin/env bash
# Runs at every start of the codespace (it suspends when idle). Starts the virtual screen (Xvfb), VNC and noVNC
# (the browser login on port 6080), and the MT5 terminal. Set the Codespaces secret VNC_PASSWORD first: without
# it VNC is not started, because the MT5 login screen must not be open without a password.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export DISPLAY="${DISPLAY:-:99}"
export MT5_WINEPREFIX="${MT5_WINEPREFIX:-/workspaces/.mt5_wine}"
STATE="$HOME/.cache/algolab-vnc"
mkdir -p "$STATE"

if ! pgrep -x Xvfb >/dev/null; then
  setsid nohup Xvfb "$DISPLAY" -screen 0 1280x1024x24 -nolisten tcp >"$STATE/xvfb.log" 2>&1 &
  sleep 2
fi

if [[ -z "${VNC_PASSWORD:-}" && -f "$ROOT/.env" ]]; then
  VNC_PASSWORD="$(cd "$ROOT" && python -c 'import os, dotenv; dotenv.load_dotenv(".env"); print(os.getenv("DASH_PASSWORD", ""))' 2>/dev/null)"
fi
if [[ -z "${VNC_PASSWORD:-}" ]]; then
  echo "No owner password yet: VNC and noVNC are not started. Run scripts/bootstrap.py, then restart."
else
  if ! pgrep -x x11vnc >/dev/null; then
    x11vnc -storepasswd "$VNC_PASSWORD" "$STATE/passwd" >/dev/null 2>&1
    setsid nohup x11vnc -display "$DISPLAY" -rfbauth "$STATE/passwd" -localhost -forever -shared \
      -rfbport 5900 -quiet >"$STATE/x11vnc.log" 2>&1 &
  fi
  if ! pgrep -f "websockify.*6080" >/dev/null; then
    setsid nohup websockify --web /usr/share/novnc/ 6080 localhost:5900 >"$STATE/novnc.log" 2>&1 &
  fi
  echo "noVNC is on port 6080. Open it from the Ports tab and log in to MT5 once."
fi

if [[ -f "$MT5_WINEPREFIX/drive_c/Program Files/MetaTrader 5/terminal64.exe" ]]; then
  if ! pgrep -f "terminal64.exe" >/dev/null; then
    setsid nohup "$ROOT/scripts/wine/start_mt5.sh" >"$STATE/mt5.log" 2>&1 &
  fi
else
  echo "MT5 is not installed yet. post-create.sh runs scripts/wine/setup_wine_mt5.sh."
fi
exit 0
