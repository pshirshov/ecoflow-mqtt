"""EcoFlow Delta 3 Plus -> MQTT bridge daemon.

Reads the power station over Bluetooth LE (fully offline) and republishes the
readings to an MQTT broker:

  <base>/<sn>/availability   -> "online" / "offline"  (retained, LWT)
  <base>/<sn>/state          -> full JSON snapshot     (retained)
  <base>/<sn>/<field>        -> per-field value         (retained, optional)

Optionally emits Home Assistant MQTT discovery. Built for unattended field use:
an outer reconnect loop sits on top of eflib's own fast reconnect, and MQTT
availability tracks the BLE link state.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import Any

import paho.mqtt.client as mqtt

from .ble import find_device, snapshot
from .eflib import NewDevice, is_unsupported
from .eflib.connection import ConnectionState
from .fields import infer_meta, label_for

log = logging.getLogger("ecoflow-mqtt")


class MqttPublisher:
    def __init__(self, cfg: dict[str, Any], sn: str):
        mq = cfg["mqtt"]
        self.base = f"{mq['base_topic']}/{sn}"
        self.sn = sn
        self.cfg = cfg
        self.mq = mq
        self.avail_topic = f"{self.base}/availability"
        self.qos = int(mq.get("qos", 1))
        self.client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=mq["client_id"],
        )
        if mq.get("username"):
            self.client.username_pw_set(mq["username"], mq.get("password"))
        self.client.will_set(self.avail_topic, "offline", qos=1, retain=True)
        # Survive a local-broker restart/outage: paho auto-reconnects with
        # capped backoff, and we bound the in-memory queue so a long broker
        # outage can't exhaust RAM (oldest dropped past the cap).
        self.client.reconnect_delay_set(min_delay=1, max_delay=30)
        self.client.max_queued_messages_set(int(mq.get("max_queued_messages", 50000)))
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect

        self._online = False

    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        log.info("MQTT connected to %s:%s (rc=%s)",
                 self.mq["host"], self.mq["port"], reason_code)
        # Re-assert current link availability after a broker restart (the LWT
        # may have marked us offline while BLE was still up).
        self.publish_availability(self._online)

    def _on_disconnect(self, client, userdata, *args):
        log.warning("MQTT disconnected")

    def start(self):
        self.client.connect_async(self.mq["host"], self.mq["port"], keepalive=30)
        self.client.loop_start()

    def stop(self):
        with contextlib.suppress(Exception):
            self.publish_availability(False)
            self.client.loop_stop()
            self.client.disconnect()

    def publish_availability(self, online: bool):
        self._online = online
        self.client.publish(self.avail_topic,
                            "online" if online else "offline", qos=1, retain=True)

    def publish_state(self, snap: dict[str, Any]):
        import json
        self.client.publish(f"{self.base}/state",
                            json.dumps(snap, default=str), qos=self.qos, retain=True)

    def publish_field(self, key: str, value: Any):
        import json
        payload = json.dumps(value) if isinstance(value, bool) else str(value)
        self.client.publish(f"{self.base}/{key}", payload, qos=self.qos, retain=True)

    def publish_discovery(self, device, snap: dict[str, Any]):
        import json
        prefix = self.mq["discovery_prefix"]
        dev_block = {
            "identifiers": [f"ecoflow_{self.sn}"],
            "name": getattr(device, "name", f"EcoFlow {self.sn}"),
            "model": device.device,
            "manufacturer": "EcoFlow",
            "serial_number": self.sn,
        }
        count = 0
        for key, value in snap.items():
            meta = infer_meta(key, value)
            obj_id = f"ecoflow_{self.sn}_{key}"
            topic = f"{prefix}/{meta.component}/{obj_id}/config"
            payload: dict[str, Any] = {
                "name": label_for(key, meta),
                "unique_id": obj_id,
                "object_id": obj_id,
                "state_topic": f"{self.base}/state",
                "availability_topic": self.avail_topic,
                "payload_available": "online",
                "payload_not_available": "offline",
                "device": dev_block,
            }
            if meta.component == "binary_sensor":
                payload["value_template"] = "{{ 'ON' if value_json.%s else 'OFF' }}" % key
                if meta.device_class:
                    payload["device_class"] = meta.device_class
            else:
                payload["value_template"] = "{{ value_json.%s | default('') }}" % key
                if meta.unit:
                    payload["unit_of_measurement"] = meta.unit
                if meta.device_class:
                    payload["device_class"] = meta.device_class
                if meta.state_class:
                    payload["state_class"] = meta.state_class
            if meta.icon:
                payload["icon"] = meta.icon
            self.client.publish(topic, json.dumps(payload), qos=1, retain=True)
            count += 1
        log.info("Published HA discovery for %d entities", count)


class Bridge:
    def __init__(self, cfg: dict[str, Any]):
        self.cfg = cfg
        self.address = cfg["address"].upper()
        self.user_id = str(cfg["user_id"])
        self.pub: MqttPublisher | None = None
        self._discovery_done = False
        self._stop = asyncio.Event()

    def request_stop(self):
        self._stop.set()

    async def run(self):
        backoff = self.cfg["reconnect_backoff"]
        attempt = 0
        while not self._stop.is_set():
            try:
                ok = await self._session()
                attempt = 0 if ok else attempt + 1
            except Exception:  # noqa: BLE001
                log.exception("session crashed")
                attempt += 1
            if self._stop.is_set():
                break
            delay = backoff[min(attempt, len(backoff) - 1)]
            log.info("retrying in %ss", delay)
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=delay)
        if self.pub:
            self.pub.stop()

    async def _session(self) -> bool:
        log.info("scanning for %s ...", self.address)
        try:
            ble_dev, adv = await find_device(self.address, self.cfg["scan_timeout"])
        except asyncio.TimeoutError:
            log.warning("device not found in advertisements")
            return False

        device = NewDevice(ble_dev, adv)
        if device is None or is_unsupported(device):
            log.error("device unsupported / unidentified")
            return False
        log.info("found %s sn=%s (encrypt_type=%s)",
                 device.device, device.serial_number, device.scan_record.encrypt_type)

        if self.pub is None:
            self.pub = MqttPublisher(self.cfg, device.serial_number)
            self.pub.start()

        def on_state(state: ConnectionState):
            if self.pub is None:
                return
            if state is ConnectionState.AUTHENTICATED:
                self.pub.publish_availability(True)
            elif state.is_error or state in (
                ConnectionState.DISCONNECTED, ConnectionState.RECONNECTING,
                ConnectionState.DISCONNECTING,
            ):
                self.pub.publish_availability(False)

        device.on_connection_state_change(on_state)

        await device.connect(user_id=self.user_id)
        state, exc = await device.wait_until_authenticated_or_error(return_exc=True)
        if state is not ConnectionState.AUTHENTICATED:
            log.error("auth/connect failed: state=%s exc=%r", state, exc)
            with contextlib.suppress(Exception):
                await device.disconnect()
            return False
        log.info("AUTHENTICATED - streaming to MQTT")

        publisher = asyncio.create_task(self._publish_loop(device))
        watcher = asyncio.create_task(self._watch_link(device))
        stopper = asyncio.create_task(self._stop.wait())
        _, pending = await asyncio.wait(
            {publisher, watcher, stopper}, return_when=asyncio.FIRST_COMPLETED
        )
        for t in pending:
            t.cancel()
        with contextlib.suppress(Exception):
            await device.disconnect()
        return True

    async def _watch_link(self, device):
        async for state in device.observe_connection():
            if state in (
                ConnectionState.ERROR_MAX_RECONNECT_ATTEMPTS_REACHED,
                ConnectionState.ERROR_AUTH_FAILED,
                ConnectionState.DISCONNECTED,
            ):
                log.warning("link terminal: %s -> re-scan", state)
                return

    async def _publish_loop(self, device):
        interval = self.cfg["publish_interval"]
        full_every = self.cfg["full_republish_interval"]
        per_field = self.cfg["per_field_topics"]
        last: dict[str, Any] = {}
        last_full = 0.0
        while True:
            await asyncio.sleep(interval)
            try:
                snap = snapshot(device)
                if not snap:
                    continue
                assert self.pub is not None
                if self.cfg["mqtt"]["ha_discovery"] and not self._discovery_done:
                    self.pub.publish_discovery(device, snap)
                    self._discovery_done = True

                now = time.monotonic()
                force_full = now - last_full >= full_every
                changed = {k: v for k, v in snap.items() if last.get(k) != v}
                if changed or force_full:
                    self.pub.publish_state(snap)
                    last_full = now
                    if per_field:
                        for k, v in (snap if force_full else changed).items():
                            self.pub.publish_field(k, v)
                    if changed:
                        log.debug("published %d changed fields", len(changed))
                last = snap
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                # never let a transient publish/snapshot error kill the session;
                # log and keep going (next tick re-reads current device state)
                log.exception("publish loop error (continuing)")


async def run_bridge(cfg: dict[str, Any]):
    import signal
    bridge = Bridge(cfg)
    loop = asyncio.get_running_loop()
    for s in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(s, bridge.request_stop)
    await bridge.run()
    log.info("bridge stopped")
