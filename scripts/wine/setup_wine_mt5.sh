#!/usr/bin/env bash
# Sets up the Windows side on a Linux machine: a Wine prefix with Windows Python 3.13, the project's
# requirements, and the MetaTrader 5 terminal. Used by install_server.sh (Ubuntu VPS) and by the Codespaces
# setup. Safe to re-run: every step is skipped when it is already done.
#
#   MT5_WINEPREFIX=$HOME/.mt5_wine bash scripts/wine/setup_wine_mt5.sh
#
# Needs wine (WineHQ stable), winetricks, cabextract, p7zip-full, wget, xvfb-run and internet access.
# Without a display (servers, Codespaces) the Wine steps run under xvfb-run.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
export WINEPREFIX="${MT5_WINEPREFIX:-$HOME/.mt5_wine}"
export WINEARCH=win64
export WINEDEBUG="${WINEDEBUG:--all}"
# Pinned Windows Python. The live cycle runs on it because the MetaTrader5 package has only Windows builds.
PY_VERSION="${WIN_PYTHON_VERSION:-3.13.1}"
PY_EXE="$WINEPREFIX/drive_c/Python313/python.exe"
MT5_EXE="$WINEPREFIX/drive_c/Program Files/MetaTrader 5/terminal64.exe"
COMPONENTS="$WINEPREFIX/.algolab-winetricks"
CACHE="${XDG_CACHE_HOME:-$HOME/.cache}/algolab-wine"

run() {   # Wine needs a display: use the current one, or a temporary virtual one on servers and Codespaces.
  if [[ -n "${DISPLAY:-}" ]]; then "$@"; else xvfb-run -a "$@"; fi
}

# Same commands on Debian bookworm (devcontainer) and Ubuntu 22.04/24.04 (VPS): WineHQ provides wine and winepath,
# winetricks/cabextract/p7zip-full/xvfb/wget come from apt. Ubuntu's chromium is a snap, which this script does not use.
for tool in wine winepath winetricks cabextract 7z wget xvfb-run; do
  command -v "$tool" >/dev/null || { echo "Missing $tool. install_server.sh or the devcontainer installs it (WineHQ stable + winetricks + p7zip-full + xvfb)." >&2; exit 1; }
done
echo "==> Wine: $(wine --version 2>/dev/null || echo unknown)"
mkdir -p "$CACHE"

echo "==> Wine prefix: $WINEPREFIX"
if [[ ! -f "$WINEPREFIX/system.reg" ]]; then
  # No .NET is needed here. On a live display, first boot otherwise waits on the "Wine Mono Installer" dialog.
  WINEDLLOVERRIDES="mscoree=d" run wineboot -i
  wineserver -w
fi

echo "==> Windows components (winetricks, each once)"
# vcrun2022 alone: winetricks refuses vcrun2022 while vcrun2019 is installed (both are the VC++ 14.x runtime).
for comp in win10 corefonts vcrun2022; do
  if ! grep -qx "$comp" "$COMPONENTS" 2>/dev/null; then
    rc=0
    run winetricks -q "$comp" || rc=$?
    if [[ $rc -ne 0 ]]; then
      echo "ERROR: winetricks failed on component '$comp' (exit $rc). Re-run this script to retry; finished components are skipped." >&2
      exit 1
    fi
    echo "$comp" >> "$COMPONENTS"
  fi
done
wineserver -w

echo "==> Windows Python $PY_VERSION"
if [[ ! -f "$PY_EXE" ]]; then
  installer="$CACHE/python-$PY_VERSION-amd64.exe"
  [[ -f "$installer" ]] || wget -qO "$installer" "https://www.python.org/ftp/python/$PY_VERSION/python-$PY_VERSION-amd64.exe"
  run wine "$installer" /quiet InstallAllUsers=0 TargetDir='C:\Python313' PrependPath=0 \
    Include_launcher=0 Include_test=0 Include_doc=0 Include_tcltk=0
  wineserver -w
  [[ -f "$PY_EXE" ]] || { echo "Windows Python did not install at $PY_EXE" >&2; exit 1; }
fi

echo "==> Project requirements on Windows Python (requirements.txt includes MetaTrader5 on win32)"
wine "$PY_EXE" -m pip install -q --upgrade pip
wine "$PY_EXE" -m pip install -q -r "$(winepath -w "$ROOT/requirements.txt")"

echo "==> MetaTrader 5 terminal"
if [[ ! -f "$MT5_EXE" ]]; then
  setup="$CACHE/mt5setup.exe"
  [[ -f "$setup" ]] || wget -qO "$setup" "https://download.mql5.com/cdn/web/metaquotes.ltd/mt5/mt5setup.exe"
  if [[ -n "${DISPLAY:-}" ]]; then timeout 900 wine "$setup" /auto || true
  else timeout 900 xvfb-run -a wine "$setup" /auto || true; fi
  wineserver -w
  [[ -f "$MT5_EXE" ]] || { echo "MetaTrader 5 did not install. Finish it from a desktop with the mt5-gui launcher." >&2; exit 1; }
fi

echo "==> Check"
wine "$PY_EXE" -c "import importlib.metadata as m; print('MetaTrader5', m.version('MetaTrader5'))"
echo "Done. Start the terminal with scripts/wine/start_mt5.sh and log in once in its window."
