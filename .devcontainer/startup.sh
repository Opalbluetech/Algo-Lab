#!/usr/bin/env bash
# Runs at every start of the codespace (it suspends when idle). Starts the virtual screen (Xvfb), VNC and noVNC
# (the browser login on port 6080), and the MT5 terminal. VNC uses the VNC_PASSWORD secret when set; otherwise a
# random password is made once and kept in the cache folder (its path is printed). VNC is never left open
# without a password.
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

if [[ -z "${VNC_PASSWORD:-}" ]]; then
  if [[ ! -s "$STATE/vnc_password" ]]; then
    LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom | head -c 8 >"$STATE/vnc_password"
    chmod 600 "$STATE/vnc_password"
  fi
  VNC_PASSWORD="$(cat "$STATE/vnc_password")"
  echo "VNC password file: $STATE/vnc_password (or set the VNC_PASSWORD secret)."
fi
if [[ -n "${VNC_PASSWORD:-}" ]]; then
  # x11vnc reads its password only when it starts, so restart it whenever the password has changed.
  PW_SUM="$(printf '%s' "$VNC_PASSWORD" | sha256sum | cut -c1-16)"
  if [[ "$(cat "$STATE/passwd.sum" 2>/dev/null)" != "$PW_SUM" ]] || ! pgrep -x x11vnc >/dev/null; then
    pkill -x x11vnc 2>/dev/null || true
    x11vnc -storepasswd "$VNC_PASSWORD" "$STATE/passwd" >/dev/null 2>&1
    echo "$PW_SUM" >"$STATE/passwd.sum"
    setsid nohup x11vnc -display "$DISPLAY" -rfbauth "$STATE/passwd" -localhost -forever -shared \
      -rfbport 5900 -quiet >"$STATE/x11vnc.log" 2>&1 &
  fi
  if ! pgrep -f "websockify.*6080" >/dev/null; then
    setsid nohup websockify --web /usr/share/novnc/ 6080 localhost:5900 >"$STATE/novnc.log" 2>&1 &
  fi
  # Direct link: noVNC fills in the password and connects at once, so the MT5 screen opens without a login step.
  # Rebuilt on every start, so it always matches the current password.
  if [[ -n "${CODESPACE_NAME:-}" ]]; then
    BASE="https://${CODESPACE_NAME}-6080.${GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN:-app.github.dev}"
  else
    BASE="http://localhost:6080"
  fi
  PW_Q="$(python3 -c 'import sys,urllib.parse;print(urllib.parse.quote(sys.argv[1],safe=""))' "$VNC_PASSWORD")"
  LINK="$BASE/vnc.html?autoconnect=true&resize=scale&password=$PW_Q"
  (umask 077; printf '%s\n' "$LINK" >"$STATE/mt5_link.txt")
  echo "MT5 screen, opens logged in: $LINK"
  echo "(saved to $STATE/mt5_link.txt. Anyone with this link can open the MT5 screen.)"
fi

if [[ -f "$MT5_WINEPREFIX/drive_c/Program Files/MetaTrader 5/terminal64.exe" ]]; then
  if ! pgrep -f "terminal64.exe" >/dev/null; then
    setsid nohup "$ROOT/scripts/wine/start_mt5.sh" >"$STATE/mt5.log" 2>&1 &
  fi
else
  echo "MT5 is not installed yet. post-create.sh runs scripts/wine/setup_wine_mt5.sh."
fi
exit 0
