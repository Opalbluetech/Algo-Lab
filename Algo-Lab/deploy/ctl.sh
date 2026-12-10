#!/usr/bin/env bash
# Starts, stops and checks AlgoLab on the Ubuntu VPS. Run with sudo.
#
#   sudo bash deploy/ctl.sh start     dashboard, MT5 terminal, timers, MCP server
#   sudo bash deploy/ctl.sh stop      kill switch ON, timers off, MT5 and MCP stopped (dashboard stays up)
#   sudo bash deploy/ctl.sh status    kill switch, services, timers, Docker services
#
# start does NOT clear the kill switch. After a stop, trading stays off until you run:
#   sudo -u <app user> /opt/algolab/.venv/bin/algolab resume
set -uo pipefail

if [[ $EUID -ne 0 ]]; then
  echo "Run with sudo: sudo bash deploy/ctl.sh start|stop|status"
  exit 1
fi

APP_DIR="/opt/algolab"
APP_USER="${SUDO_USER:-${ALGOLAB_APP_USER:-algo}}"   # the boot service passes ALGOLAB_APP_USER (no sudo there)
ALGOLAB="$APP_DIR/.venv/bin/algolab"
TIMERS=(algolab-pipeline.timer algolab-health.timer algolab-backup.timer algolab-framework.timer)

docker_compose() {   # Docker runs as the app user (it is in the docker group)
  if command -v docker >/dev/null 2>&1; then
    sudo -u "$APP_USER" bash -c "cd '$APP_DIR' && docker compose $1" || echo "WARNING: docker compose $1 failed"
  else
    echo "Docker is not installed; the MCP server and dashboard containers are not managed."
  fi
}

kill_state() { [[ -f "$APP_DIR/state/KILL" ]] && echo "ON" || echo "off"; }

case "${1:-}" in
  start)
    systemctl start algolab-dashboard.service
    systemctl start algolab-mt5.service
    systemctl start "${TIMERS[@]}"
    docker_compose "up -d mcp"
    echo "Started. Kill switch: $(kill_state)."
    if [[ "$(kill_state)" == "ON" ]]; then
      echo "Trading is OFF. To allow trading: sudo -u $APP_USER $ALGOLAB resume"
    fi
    echo "Dashboard: http://127.0.0.1:8050 on the server (SSH tunnel, see doc/agent/runit.md). It stays up after stop."
    ;;
  stop)
    # Kill switch first, so a cycle that starts during the stop cannot trade.
    sudo -u "$APP_USER" "$ALGOLAB" kill || echo "WARNING: could not engage the kill switch"
    systemctl stop "${TIMERS[@]}"
    systemctl stop algolab-mt5.service
    docker_compose "stop mcp"
    echo "Stopped. Kill switch: $(kill_state)."
    ;;
  status)
    echo "Kill switch: $(kill_state)"
    echo "MT5 service: $(systemctl is-active algolab-mt5.service)"
    echo "Dashboard service: $(systemctl is-active algolab-dashboard.service)"
    systemctl --no-pager list-timers 'algolab-*'
    docker_compose "ps"
    ;;
  *)
    echo "Usage: sudo bash deploy/ctl.sh start|stop|status"
    exit 1
    ;;
esac
