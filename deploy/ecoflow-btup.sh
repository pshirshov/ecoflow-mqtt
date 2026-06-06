#!/usr/bin/env bash
# Bring the Bluetooth adapter up at boot. The Pi's onboard adapter comes up
# rfkill-SOFT-blocked and DOWN; unblock it and power it on so the EcoFlow
# bridge can scan/connect. Idempotent.
set -u

# 1) clear soft rfkill (prefer rfkill CLI, fall back to sysfs)
if command -v rfkill >/dev/null 2>&1; then
    rfkill unblock bluetooth || true
elif [ -d /sys/class/rfkill ]; then
    for r in /sys/class/rfkill/*; do
        [ "$(cat "$r/type" 2>/dev/null)" = "bluetooth" ] && echo 0 > "$r/soft" 2>/dev/null || true
    done
fi

# 2) bring the HCI device up
if command -v hciconfig >/dev/null 2>&1; then
    hciconfig hci0 up || true
fi

# 3) power on via bluetoothd (modern path)
if command -v bluetoothctl >/dev/null 2>&1; then
    bluetoothctl power on >/dev/null 2>&1 || true
fi

exit 0
