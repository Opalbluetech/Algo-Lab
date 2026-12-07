#!/usr/bin/env bash
# install_server.sh - one-command AlgoLab server installer (Ubuntu 22.04 / 24.04)
# Installs: Chrome, WineHQ + winetricks, desktop GUI (xRDP), Docker, firewall, Python 3.13 env, and in a Wine
# prefix: Windows Python 3.13 with the project requirements, plus MetaTrader 5.
# The terminal runs headless under Xvfb (deploy/systemd/algolab-mt5.service, installed by deploy/install_ops.sh).
# Usage: sudo bash install_server.sh [TRUSTED_IP]
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
  echo "Run as root: sudo bash $0 [TRUSTED_IP]"
  exit 1
fi

TRUSTED_IP="${1:-}"
APP_USER="${SUDO_USER:-algo}"
APP_DIR="/opt/algolab"
MT5_PREFIX="/home/${APP_USER}/.mt5"
MT5_EXE="${MT5_PREFIX}/drive_c/Program Files/MetaTrader 5/terminal64.exe"
CODENAME="$(lsb_release -cs)"

echo "==> [1/9] Base packages (Wine helpers: winetricks, cabextract, 7z; Xvfb for headless Wine)"
apt-get update
DEBIAN_FRONTEND=noninteractive apt-get install -y \
  git curl wget ca-certificates gnupg software-properties-common \
  build-essential ufw cabextract p7zip-full unzip winbind xvfb winetricks

echo "==> [2/9] Desktop GUI (XFCE + xRDP) for MT5 setup"
DEBIAN_FRONTEND=noninteractive apt-get install -y \
  xfce4 xfce4-goodies xrdp dbus-x11
systemctl enable --now xrdp
# Each new RDP login starts XFCE
echo "xfce4-session" > "/home/${APP_USER}/.xsession"
chown "${APP_USER}:${APP_USER}" "/home/${APP_USER}/.xsession"
adduser xrdp ssl-cert >/dev/null 2>&1 || true

echo "==> [3/9] Google Chrome"
wget -qO /tmp/chrome.deb https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb
DEBIAN_FRONTEND=noninteractive apt-get install -y /tmp/chrome.deb
rm -f /tmp/chrome.deb

echo "==> [4/9] WineHQ (runs Windows Python and MetaTrader 5)"
dpkg --add-architecture i386
mkdir -pm755 /etc/apt/keyrings
wget -qO /etc/apt/keyrings/winehq-archive.key https://dl.winehq.org/wine-builds/winehq.key
wget -qNP /etc/apt/sources.list.d/ \
  "https://dl.winehq.org/wine-builds/ubuntu/dists/${CODENAME}/winehq-${CODENAME}.sources"
apt-get update
DEBIAN_FRONTEND=noninteractive apt-get install -y --install-recommends winehq-stable

echo "==> [5/9] MT5 desktop launcher (the install itself runs in step 8, after the project is in place)"
cat > /usr/local/bin/mt5-gui <<EOT
#!/usr/bin/env bash
export WINEPREFIX="${MT5_PREFIX}"
if [[ ! -f "${MT5_EXE}" ]]; then
  echo "MT5 not found. Run scripts/wine/setup_wine_mt5.sh or reinstall."
  exit 1
fi
exec wine "${MT5_EXE}"
EOT
chmod 755 /usr/local/bin/mt5-gui

echo "==> [6/9] Docker (for the MCP server and scanner containers)"
if ! command -v docker >/dev/null 2>&1; then
  curl -fsSL https://get.docker.com | sh
fi
systemctl enable --now docker
usermod -aG docker "$APP_USER"

echo "==> [7/9] Firewall (UFW)"
ufw default deny incoming
ufw default allow outgoing
ufw allow 22/tcp comment 'SSH'
if [[ -n "$TRUSTED_IP" ]]; then
  ufw allow from "$TRUSTED_IP" to any port 3389 proto tcp comment 'xRDP desktop (MT5 GUI)'
  ufw allow from "$TRUSTED_IP" to any port 8050 proto tcp comment 'AlgoLab dashboard'
else
  echo "WARNING: no TRUSTED_IP given. Desktop (3389) and dashboard (8050) stay closed."
fi
# MCP (8765) stays bound to 127.0.0.1 in Docker. Reach it through an SSH tunnel.
ufw --force enable

echo "==> [8/9] Python 3.13 and AlgoLab environment, then Windows Python + MT5 in Wine"
# Run from a clone (or from $APP_DIR itself): the project is copied to $APP_DIR. An existing .env there is kept.
SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ "$SRC_DIR" != "$APP_DIR" ]]; then
  echo "Copying the project from $SRC_DIR to $APP_DIR"
  mkdir -p "$APP_DIR"
  cp -a "$SRC_DIR/." "$APP_DIR/"
fi
mkdir -p "$APP_DIR"/{data,reports,logs}
chown -R "$APP_USER:$APP_USER" "$APP_DIR"

sudo -u "$APP_USER" bash -lc "
  set -e
  command -v uv >/dev/null || curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH=\$HOME/.local/bin:\$PATH
  cd '$APP_DIR'
  uv python install 3.13
  uv venv -p 3.13 .venv
  . .venv/bin/activate
  uv pip install -r requirements.txt
  uv pip install -e .
  python scripts/check_deps.py
"

if sudo -u "$APP_USER" env MT5_WINEPREFIX="$MT5_PREFIX" bash "$APP_DIR/scripts/wine/setup_wine_mt5.sh"; then
  echo "Windows Python and MetaTrader 5 are ready in $MT5_PREFIX."
else
  echo "WARNING: the Wine setup did not finish. The live cycle will fail closed until it does."
  echo "Re-run: sudo -u $APP_USER env MT5_WINEPREFIX=$MT5_PREFIX bash $APP_DIR/scripts/wine/setup_wine_mt5.sh"
fi

echo "==> Setup: .env, encryption key and owner dashboard password (you are asked for the password here)"
sudo -u "$APP_USER" env ALGOLAB_OWNER_PASSWORD="${ALGOLAB_OWNER_PASSWORD:-}" \
  "$APP_DIR/.venv/bin/python" "$APP_DIR/scripts/bootstrap.py" --profile vps
chown "$APP_USER:$APP_USER" "$APP_DIR/.env"
chmod 600 "$APP_DIR/.env"

echo "==> [9/9] Timers, headless MT5 service, Docker images (deploy/install_ops.sh)"
bash "$APP_DIR/deploy/install_ops.sh"
if [[ -f "$APP_DIR/docker-compose.yml" ]]; then
  sudo -u "$APP_USER" bash -c "cd '$APP_DIR' && docker compose build" \
    || echo "WARNING: Docker images did not build. Fix the error, then run: sudo bash $APP_DIR/deploy/ctl.sh start"
fi

echo
echo "Installation finished. Next, in this order:"
echo "  1. Start the services: sudo bash $APP_DIR/deploy/ctl.sh start"
echo "  2. Open the dashboard through an SSH tunnel: ssh -L 8050:127.0.0.1:8050 <user>@<server-ip>  then http://127.0.0.1:8050"
echo "  3. Log in as owner, enter the MT5 login and password under Settings, then press Start under Cycle."
echo "  The MT5 terminal logs in with those credentials; if it still asks, log in once over RDP (mt5-gui)."
echo "  Status: sudo bash $APP_DIR/deploy/ctl.sh status    Stop: sudo bash $APP_DIR/deploy/ctl.sh stop"
echo "  Full run and stop guide: $APP_DIR/doc/agent/runit.md"
