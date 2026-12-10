#!/usr/bin/env bash
# Installs the set-and-forget timers and the headless MT5 service. Called by install_server.sh; run it alone only to repair.
#   sudo bash deploy/install_ops.sh
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
  echo "Run with sudo: sudo bash deploy/install_ops.sh"
  exit 1
fi

APP_DIR="/opt/algolab"
APP_USER="${SUDO_USER:-algo}"

mkdir -p "$APP_DIR"/{state,backups,reports,logs}
chown -R "$APP_USER:$APP_USER" "$APP_DIR"
chmod +x "$APP_DIR/scripts/backup.sh"

cp "$APP_DIR"/deploy/systemd/*.service "$APP_DIR"/deploy/systemd/*.timer /etc/systemd/system/
sed -i "s/^User=.*/User=${APP_USER}/" /etc/systemd/system/algolab-*.service
# The units name the default app user (algo) and its Wine prefix: point them at the real user.
sed -i "s#/home/algo/#/home/${APP_USER}/#g" /etc/systemd/system/algolab-*.service
sed -i "s/^Environment=ALGOLAB_APP_USER=.*/Environment=ALGOLAB_APP_USER=${APP_USER}/" /etc/systemd/system/algolab-app.service

systemctl daemon-reload
systemctl enable --now algolab-mt5.service algolab-dashboard.service
systemctl enable --now algolab-pipeline.timer algolab-health.timer \
  algolab-backup.timer algolab-framework.timer
systemctl enable algolab-app.service

echo
systemctl list-timers 'algolab-*' --no-pager
echo
echo "Set alert channels in $APP_DIR/.env: TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID (or ALERT_WEBHOOK_URL)."
echo "Parameter changes are NOT automatic: run 'algolab optimize' to review, then 'algolab optimize --apply' to approve."
echo "Kill switch: sudo -u $APP_USER $APP_DIR/.venv/bin/algolab kill   (resume: ... algolab resume)"
