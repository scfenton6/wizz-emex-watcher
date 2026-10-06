#!/usr/bin/env bash
# One-time setup on a fresh Ubuntu VM (Oracle Always Free, or any VPS).
# Run from the uploaded project directory:  sudo bash deploy/setup.sh
set -euo pipefail

APP_DIR=/opt/emex-watcher
SRC_DIR="$(cd "$(dirname "$0")/.." && pwd)"

if [[ $EUID -ne 0 ]]; then
  echo "Run with sudo: sudo bash deploy/setup.sh"; exit 1
fi

if [[ ! -f "$SRC_DIR/config.json" ]]; then
  echo "Missing config.json. Copy config.example.json to config.json and fill it in first."; exit 1
fi

id -u emex >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin emex

mkdir -p "$APP_DIR"
install -m 644 "$SRC_DIR/watcher_lite.py" "$APP_DIR/watcher_lite.py"
install -m 600 "$SRC_DIR/config.json"     "$APP_DIR/config.json"
chown -R emex:emex "$APP_DIR"

install -m 644 "$SRC_DIR/deploy/emex-watcher.service" /etc/systemd/system/emex-watcher.service
systemctl daemon-reload
systemctl enable --now emex-watcher.service

echo
echo "Done. The watcher is running and will auto-start on reboot."
echo "  Status:   systemctl status emex-watcher"
echo "  Logs:     journalctl -u emex-watcher -f"
echo "  Restart:  sudo systemctl restart emex-watcher   (after editing config.json in $APP_DIR)"
