#!/usr/bin/env bash
# Install the EcoFlow -> MQTT bridge (uv project) as a systemd service on the Pi.
#
# Usage (from the repo root on the Pi, e.g. ~/ecoflow-mqtt):
#   cp config.example.json config.json && $EDITOR config.json   # set user_id
#   ./deploy/install.sh
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO"

echo "[1/6] config present?"
test -f config.json || { echo "ERROR: create config.json from config.example.json first"; exit 1; }

echo "[2/6] uv"
if ! command -v uv >/dev/null 2>&1; then
    echo "  installing uv ..."
    curl -LsSf https://astral.sh/uv/install.sh | sh
    export PATH="$HOME/.local/bin:$PATH"
fi
uv --version

echo "[3/6] sync project venv (.venv) + console scripts"
uv sync --no-dev
test -x .venv/bin/ecoflow-mqtt || { echo "ERROR: ecoflow-mqtt entry point missing"; exit 1; }

echo "[4/6] broker (mosquitto) + LAN listener + upstream bridge"
if ! command -v mosquitto >/dev/null 2>&1 && ! test -x /usr/sbin/mosquitto; then
    sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq mosquitto mosquitto-clients rfkill
fi
sudo cp deploy/mosquitto-ecoflow.conf /etc/mosquitto/conf.d/ecoflow.conf
echo "  NOTE: set remote_password in /etc/mosquitto/conf.d/ecoflow.conf for the upstream bridge"
sudo systemctl restart mosquitto
sudo systemctl enable mosquitto >/dev/null 2>&1 || true

echo "[5/6] bluetooth bring-up unit"
sudo install -m 0755 deploy/ecoflow-btup.sh /usr/local/bin/ecoflow-btup.sh
sudo cp deploy/ecoflow-btup.service /etc/systemd/system/ecoflow-btup.service

echo "[6/6] bridge unit + enable"
sudo cp deploy/ecoflow-mqtt.service /etc/systemd/system/ecoflow-mqtt.service
sudo systemctl daemon-reload
sudo systemctl enable --now ecoflow-btup.service
sudo systemctl enable --now ecoflow-mqtt.service

echo
echo "Done."
echo "  systemctl status ecoflow-mqtt --no-pager"
echo "  mosquitto_sub -h localhost -t 'ecoflow/#' -v"
