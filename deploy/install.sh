#!/usr/bin/env bash
# auto-job-agent installer for Ubuntu 22.04/24.04
# Idempotent: safe to re-run.
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/auto-job-agent}"
APP_USER="${APP_USER:-jobagent}"
SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

echo "==> Installing system packages"
apt-get update
apt-get install -y python3 python3-venv python3-pip sqlite3 curl git

echo "==> Creating service user (if missing)"
if ! id "$APP_USER" &>/dev/null; then
    useradd --system --home "$APP_DIR" --shell /usr/sbin/nologin "$APP_USER"
fi

echo "==> Syncing code to $APP_DIR"
mkdir -p "$APP_DIR"
rsync -a --delete \
    --exclude '.venv' --exclude '.env' --exclude 'data/*.db*' \
    --exclude 'logs/*' --exclude 'screenshots/*' --exclude '__pycache__' \
    "$SRC_DIR/" "$APP_DIR/" 2>/dev/null || cp -r "$SRC_DIR/." "$APP_DIR/"

cd "$APP_DIR"

echo "==> Creating virtualenv"
if [ ! -d .venv ]; then
    python3 -m venv .venv
fi
.venv/bin/pip install --upgrade pip

echo "==> Installing Python deps"
.venv/bin/pip install -r requirements.txt

echo "==> Installing Playwright Chromium + OS deps"
.venv/bin/playwright install chromium
.venv/bin/playwright install-deps chromium || \
    echo "!! playwright install-deps needs root; run: sudo $APP_DIR/.venv/bin/playwright install-deps chromium"

echo "==> Ensuring .env and profile exist"
[ -f .env ] || cp .env.example .env
[ -f config/profile.json ] || cp config/profile.example.json config/profile.json
mkdir -p data logs screenshots
chown -R "$APP_USER:$APP_USER" "$APP_DIR"

echo "==> Installing systemd units"
cp deploy/job-harvester.service deploy/job-harvester.timer deploy/job-bot.service deploy/job-web.service /etc/systemd/system/
cp deploy/logrotate.conf /etc/logrotate.d/auto-job-agent
systemctl daemon-reload
systemctl enable --now job-harvester.timer job-bot.service job-web.service

echo "==> Done."
echo "    Edit $APP_DIR/.env (tokens) and $APP_DIR/config/profile.json (your details)."
echo "    Restart bot after edits: systemctl restart job-bot"
echo "    Logs: journalctl -u job-bot -f  /  tail -f $APP_DIR/logs/*.log"
