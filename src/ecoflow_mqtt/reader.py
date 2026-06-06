"""One-shot reader: connect over BLE, print live readings, exit. (goal 1)"""
from __future__ import annotations

import asyncio
import contextlib
import json
import sys
import time
from typing import Any

from .ble import find_device, snapshot
from .eflib import NewDevice, is_unsupported
from .eflib.connection import ConnectionState


async def read(cfg: dict[str, Any]) -> int:
    address = cfg["address"].upper()
    user_id = str(cfg["user_id"])

    print(f"[scan] looking for {address} (timeout {cfg['scan_timeout']}s) ...", flush=True)
    try:
        ble_dev, adv = await find_device(address, cfg["scan_timeout"])
    except asyncio.TimeoutError:
        print("[scan] device not found in advertisements", file=sys.stderr)
        return 2
    print(f"[scan] found {ble_dev.address} rssi={adv.rssi} name={ble_dev.name}", flush=True)

    device = NewDevice(ble_dev, adv)
    if device is None:
        print("[err] no manufacturer data -> cannot identify device", file=sys.stderr)
        return 3
    if is_unsupported(device):
        print(f"[err] unsupported device sn={device.serial_number}", file=sys.stderr)
        return 4
    print(f"[dev] {device.device} sn={device.serial_number} "
          f"encrypt_type={device.scan_record.encrypt_type} "
          f"pkt_ver={device.packet_version}", flush=True)

    device.on_connection_state_change(lambda s: print(f"[state] {s}", flush=True))

    print("[conn] connecting + authenticating ...", flush=True)
    await device.connect(user_id=user_id)
    state, exc = await device.wait_until_authenticated_or_error(return_exc=True)
    if state is not ConnectionState.AUTHENTICATED:
        print(f"[err] auth failed: state={state} exc={exc!r}", file=sys.stderr)
        with contextlib.suppress(Exception):
            await device.disconnect()
        return 5
    print("[conn] AUTHENTICATED - collecting readings ...", flush=True)

    deadline = time.monotonic() + cfg["run_seconds"]
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        await asyncio.sleep(3)
        snap = snapshot(device)
        changed = {k: v for k, v in snap.items() if last.get(k) != v}
        if changed:
            print(f"[{time.strftime('%H:%M:%S')}] {json.dumps(changed, default=str)}", flush=True)
        last = snap

    print("=== FINAL SNAPSHOT ===", flush=True)
    print(json.dumps(snapshot(device), indent=2, default=str), flush=True)

    with contextlib.suppress(Exception):
        await device.disconnect()
    return 0
