"""Shared BLE helpers: device discovery and reading snapshots."""
from __future__ import annotations

import asyncio
from typing import Any

from bleak import BleakScanner

from .eflib import NewDevice, is_unsupported


def snapshot(device) -> dict[str, Any]:
    """Current value of every readable field (enums reduced to their raw value)."""
    out: dict[str, Any] = {}
    for f in type(device)._fields:
        try:
            val = getattr(device, f.public_name)
        except Exception:  # noqa: BLE001
            continue
        if val is None:
            continue
        if hasattr(val, "value"):
            val = val.value
        out[f.public_name] = val
    return out


async def find_device(address: str, timeout: float):
    """Active-scan until `address` is seen, capturing its advertisement data."""
    loop = asyncio.get_running_loop()
    fut: asyncio.Future = loop.create_future()

    def cb(dev, adv):
        if dev.address.upper() == address.upper() and not fut.done():
            fut.set_result((dev, adv))

    scanner = BleakScanner(detection_callback=cb)
    await scanner.start()
    try:
        return await asyncio.wait_for(fut, timeout)
    finally:
        await scanner.stop()


async def open_device(address: str, timeout: float):
    """Scan for and build an eflib device, or raise."""
    ble_dev, adv = await find_device(address, timeout)
    device = NewDevice(ble_dev, adv)
    if device is None:
        raise RuntimeError("no manufacturer data in advertisement; cannot identify device")
    if is_unsupported(device):
        raise RuntimeError(f"unsupported device sn={device.serial_number}")
    return device
