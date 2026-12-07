#!/usr/bin/env bash
# Codespaces setup, run once when the codespace is created. The system packages are in the image
# (.devcontainer/Dockerfile: Debian bookworm, Python 3.13, WineHQ, winetricks, Xvfb, Chromium).
# Install steps are fatal: a broken environment must stop here. The checks at the end (doctor, pytest) report
# and never abort, so the codespace stays usable while you fix what they name.
# DRY_RUN stays true; this script does not change .env values, it only creates the file when missing.
set -euo pipefail

echo "==> Python packages"
python -m pip install --upgrade pip
python -m pip install -r requirements-dev.txt
python -m pip install -e .
python -m playwright install chromium   # browser for the Sign in check (Forex Factory)
python scripts/check_deps.py --dev

echo "==> Setup files (.env and encryption key; the owner account is created in the browser at first visit)"
python scripts/bootstrap.py --profile local

echo "==> Virtual screen for the Wine steps"
# remoteEnv sets DISPLAY, but startup.sh starts Xvfb only at postStart, which runs after this script. Without a
# server on DISPLAY, winetricks and the Windows installers fail. Start the same Xvfb startup.sh would.
export DISPLAY="${DISPLAY:-:99}"
if ! pgrep -x Xvfb >/dev/null; then
  mkdir -p "$HOME/.cache/algolab-vnc"
  setsid nohup Xvfb "$DISPLAY" -screen 0 1280x1024x24 -nolisten tcp >"$HOME/.cache/algolab-vnc/xvfb.log" 2>&1 &
  sleep 2
fi
pgrep -x Xvfb >/dev/null || { echo "ERROR: Xvfb did not start on $DISPLAY (see $HOME/.cache/algolab-vnc/xvfb.log)." >&2; exit 1; }

echo "==> Windows Python and MetaTrader 5 in the Wine prefix (fatal if it fails; the message names the step)"
bash scripts/wine/setup_wine_mt5.sh

echo "==> Chromium"
chromium --version || echo "WARNING: chromium --version failed (informational only; setup continues)."

echo "==> algolab doctor (expected to FAIL until strategies are validated and .env is filled in)"
PYTHONPATH=src python -m algolab.cli doctor || echo "NOTE: doctor reported FAIL lines above. Fix them before live use."

echo "==> pytest (never writes to the real state/ folder)"
PYTHONPATH=src python -m pytest -q || echo "WARNING: pytest reported failures above."
