#!/usr/bin/env bash
# Optional SD-card / power-cut hardening for a field Raspberry Pi.
# Idempotent. Run once:  sudo ./deploy/field-hardening.sh
#
# What it does:
#   1. mosquitto persistence OFF  - stop periodic writes of the retained-message
#      DB to the SD card (the bridge re-announces discovery + state on every
#      reconnect, so nothing is lost when the broker restarts).
#   2. journald -> volatile (RAM) - keep logs in /run, zero SD writes from logging
#      (logs do not survive a reboot; fine for an unattended field box).
#   3. hardware watchdog - auto-reboot on a post-brownout hang (RuntimeWatchdogSec
#      kept under the Pi's ~15s hardware max).
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo "run with sudo"; exit 1; }

echo "[1/2] mosquitto persistence off"
if grep -qE "^persistence true" /etc/mosquitto/mosquitto.conf; then
    sed -i "s/^persistence true/persistence false/" /etc/mosquitto/mosquitto.conf
fi
rm -f /var/lib/mosquitto/mosquitto.db
systemctl restart mosquitto

echo "[2/2] journald volatile (RAM, 32M cap)"
sed -i -E "s/^#?Storage=.*/Storage=volatile/; s/^#?RuntimeMaxUse=.*/RuntimeMaxUse=32M/" \
    /etc/systemd/journald.conf
grep -qE "^Storage=" /etc/systemd/journald.conf || echo "Storage=volatile" >> /etc/systemd/journald.conf
rm -rf /var/log/journal
systemctl restart systemd-journald

echo "[3/3] hardware watchdog (auto-reboot on hang)"
# Raspberry Pi OS already enables this via 40-rpi-enable-watchdog.conf
# (RuntimeWatchdogSec=1m). We set it explicitly through an /etc drop-in (higher
# precedence than vendor files) so it is enabled portably on any systemd distro.
# 1min uses the BCM2835's full hardware timeout and pings at half that, which
# avoids false reboots under brief load spikes.
mkdir -p /etc/systemd/system.conf.d
cat > /etc/systemd/system.conf.d/50-ecoflow-watchdog.conf <<'EOF'
[Manager]
RuntimeWatchdogSec=1min
RebootWatchdogSec=2min
EOF
systemctl daemon-reexec

echo "done. mosquitto=$(systemctl is-active mosquitto) journald=$(systemctl is-active systemd-journald)"
command -v wdctl >/dev/null && wdctl 2>/dev/null | grep -E "Identity|Timeout" || true
