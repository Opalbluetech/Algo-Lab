#!/usr/bin/env bash
# Starts, stops and checks AlgoLab in the Codespace. There is no systemd here: processes run in the background.
#
#   bash scripts/codespace.sh start   virtual screen, VNC/noVNC (port 6080), MT5 terminal, dashboard (port 8050)
#   bash scripts/codespace.sh stop    kill switch ON, MT5 and display stopped, dashboard stopped
#   bash scripts/codespace.sh status
#
# The dashboard starts only when the DASH_PASSWORD secret is set. start does NOT clear the kill switch.
# After a stop, trading stays off until: python -m algolab.cli resume
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export DISPLAY="${DISPLAY:-:99}"
export MT5_WINEPREFIX="${MT5_WINEPREFIX:-/workspaces/.mt5_wine}"
LOGS="$HOME/.cache/algolab-run"
mkdir -p "$LOGS"

kill_state() { [[ -f "$ROOT/state/KILL" ]] && echo "ON" || echo "off"; }

case "${1:-}" in
  start)
    bash "$ROOT/.devcontainer/startup.sh"
    if ! pgrep -f "scripts/run_dashboard.py" >/dev/null; then
      (cd "$ROOT" && DASH_HOST=0.0.0.0 setsid nohup python scripts/run_dashboard.py >"$LOGS/dashboard.log" 2>&1 &)
      sleep 3
    fi
    if pgrep -f "scripts/run_dashboard.py" >/dev/null; then
      echo "Dashboard: port 8050 in the Ports tab (log in as owner, then Cycle > Start)."
    else
      echo "Dashboard did not start: see $LOGS/dashboard.log (the owner password is missing from .env?)."
    fi
    if ! pgrep -f "codespace_scheduler.sh" >/dev/null; then
      setsid nohup bash "$ROOT/scripts/codespace_scheduler.sh" >/dev/null 2>&1 &
    fi
    echo "Started. Live cycle every 5 minutes (log: $LOGS/framework.log). Kill switch: $(kill_state)."
    if [[ "$(kill_state)" == "ON" ]]; then
      echo "Trading is OFF. To allow trading: python -m algolab.cli resume"
    fi
    ;;
  stop)
    (cd "$ROOT" && python -m algolab.cli kill) || echo "WARNING: could not engage the kill switch"
    pkill -f "codespace_scheduler.sh" 2>/dev/null || true
    pkill -f "scripts/run_dashboard.py" 2>/dev/null || true
    pkill -f "terminal64.exe" 2>/dev/null || true
    sleep 3
    wineserver -k 2>/dev/null || true
    pkill -f websockify 2>/dev/null || true
    pkill -x x11vnc 2>/dev/null || true
    pkill -x Xvfb 2>/dev/null || true
    echo "Stopped. Kill switch: $(kill_state)."
    ;;
  status)
    echo "Kill switch: $(kill_state)"
    for p in codespace_scheduler.sh Xvfb x11vnc websockify terminal64.exe run_dashboard.py; do
      if pgrep -f "$p" >/dev/null; then echo "running: $p"; else echo "stopped: $p"; fi
    done
    ;;
  *)
    echo "Usage: bash scripts/codespace.sh start|stop|status"
    exit 1
    ;;
esac
