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
from .eflib.entity import controls as ctl
from .eflib.entity.controls import _resolve
from .fields import infer_meta, label_for

_NUMBER_UNIT = {
    ctl.power: "W",
    ctl.current: "A",
    ctl.voltage: "V",
    ctl.temperature: "°C",
    ctl.battery: "%",
}


def number_unit(control) -> str | None:
    for cls, unit in _NUMBER_UNIT.items():
        if isinstance(control, cls):
            return unit
    return None


# static fallback bounds when a control's dynamic min/max can't be resolved yet
_FALLBACK_BOUNDS = {"W": (0, 1500), "A": (0, 13), "%": (0, 100), "V": (0, 60)}

log = logging.getLogger("ecoflow-mqtt")


def _install_raw_capture(device) -> None:
    """Debug-only: log every decoded protobuf message and every raw BLE frame.

    Enabled by config `debug_raw`. `on_message_processed` fires for each message
    eflib decodes (the partial `DisplayPropertyUpload` deltas), so an unmapped
    counter shows up by name; `on_packet_parsed` fires for *every* frame,
    including the ones `data_parse` silently drops, captured as hex for offline
    decoding. Greppable single-line prefixes: `RAWMSG` / `RAWPKT`.
    """
    from google.protobuf import text_format

    def on_msg(msg) -> None:
        try:
            txt = text_format.MessageToString(msg, as_one_line=True)
        except Exception:  # noqa: BLE001
            txt = repr(msg)
        log.info("RAWMSG t=%.3f %s | %s", time.time(), msg.DESCRIPTOR.name, txt)

    def on_pkt(pkt) -> None:
        try:
            log.info(
                "RAWPKT t=%.3f src=0x%02x cmdset=0x%02x cmdid=0x%02x len=%d hex=%s",
                time.time(), pkt.src, pkt.cmd_set, pkt.cmd_id,
                len(pkt.payload), pkt.payload.hex(),
            )
        except Exception:  # noqa: BLE001
            log.exception("RAWPKT log failed")

    device.on_message_processed(on_msg)
    device.on_packet_parsed(on_pkt)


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
        self.client.on_message = self._on_message

        self._online = False
        # Set on every (re)connect: ask the publish loop to re-announce discovery
        # and a full state snapshot. Needed because with broker persistence off,
        # a mosquitto restart drops all retained messages.
        self.rediscover = False
        self._cmd_suffix = "set"
        self._command_handler = None  # Callable[[field:str, payload:str], None]

    def set_command_handler(self, handler):
        """Register a callback invoked (in paho's thread) on `<base>/<field>/set`."""
        self._command_handler = handler

    def _command_topic_filter(self) -> str:
        return f"{self.base}/+/{self._cmd_suffix}"

    def command_topic(self, field: str) -> str:
        return f"{self.base}/{field}/{self._cmd_suffix}"

    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        log.info("MQTT connected to %s:%s (rc=%s)",
                 self.mq["host"], self.mq["port"], reason_code)
        # Re-assert current link availability after a broker restart (the LWT
        # may have marked us offline while BLE was still up).
        self.publish_availability(self._online)
        self.rediscover = True  # broker may have lost retained state (persistence off)
        if self._command_handler is not None:
            client.subscribe(self._command_topic_filter(), qos=1)

    def _on_message(self, client, userdata, msg):
        if self._command_handler is None:
            return
        parts = msg.topic.split("/")
        if len(parts) < 3 or parts[-1] != self._cmd_suffix:
            return
        field = parts[-2]
        try:
            payload = msg.payload.decode().strip()
        except Exception:  # noqa: BLE001
            return
        self._command_handler(field, payload)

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

    def _dev_block(self, device) -> dict[str, Any]:
        return {
            "identifiers": [f"ecoflow_{self.sn}"],
            "name": getattr(device, "name", f"EcoFlow {self.sn}"),
            "model": device.device,
            "manufacturer": "EcoFlow",
            "serial_number": self.sn,
        }

    def _publish_config(self, component: str, obj_id: str, payload: dict | None):
        import json
        topic = f"{self.mq['discovery_prefix']}/{component}/{obj_id}/config"
        # empty retained payload removes a previously-announced entity
        body = "" if payload is None else json.dumps(payload)
        self.client.publish(topic, body, qos=1, retain=True)

    def publish_discovery(self, device, snap: dict[str, Any],
                          controls_map: dict[str, Any], protected: set[str]):
        dev_block = self._dev_block(device)
        base_avail = {
            "availability_topic": self.avail_topic,
            "payload_available": "online",
            "payload_not_available": "offline",
            "device": dev_block,
            "state_topic": f"{self.base}/state",
        }
        count = 0
        for key, value in snap.items():
            obj_id = f"ecoflow_{self.sn}_{key}"
            control = controls_map.get(key)
            if control is not None:
                # controllable -> switch / number / select (+ clear stale read-only)
                self._publish_config("sensor", obj_id, None)
                self._publish_config("binary_sensor", obj_id, None)
                self._publish_control(device, key, obj_id, control,
                                      base_avail, protected)
                count += 1
                continue
            # read-only sensor / binary_sensor
            meta = infer_meta(key, value)
            payload = {
                "name": label_for(key, meta), "unique_id": obj_id,
                "object_id": obj_id, **base_avail,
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
            self._publish_config(meta.component, obj_id, payload)
            count += 1
        log.info("Published HA discovery for %d entities (%d controls)",
                 count, len(controls_map))

    def _publish_control(self, device, key, obj_id, control,
                         base_avail, protected):
        meta_label = label_for(key, infer_meta(key, None))
        payload = {"name": meta_label, "unique_id": obj_id, "object_id": obj_id,
                   "command_topic": self.command_topic(key), **base_avail}
        if not getattr(control, "enabled", True):
            payload["enabled_by_default"] = False

        if isinstance(control, ctl.toggle):
            component = "switch"
            payload["value_template"] = "{{ 'ON' if value_json.%s else 'OFF' }}" % key
            payload["payload_on"] = "ON"
            payload["payload_off"] = "OFF"
            payload["state_on"] = "ON"
            payload["state_off"] = "OFF"
            if isinstance(control, ctl.outlet):
                payload["device_class"] = "outlet"
            if key in protected:
                # surfaced read+on, but OFF is rejected by the bridge; hint it
                payload["icon"] = "mdi:lock"
        elif isinstance(control, ctl.NumberType):
            component = "number"
            payload["value_template"] = "{{ value_json.%s | default('') }}" % key
            unit = number_unit(control)
            lo = _resolve(control.min, device)
            hi = _resolve(control.max, device)
            fb = _FALLBACK_BOUNDS.get(unit or "", (0, 100))
            lo = lo if lo is not None else fb[0]
            hi = hi if hi is not None else fb[1]
            step = getattr(control, "step", 1) or 1
            # Some bounds are only knowable from the cloud and never arrive over
            # BLE (e.g. the DC-input current ceiling `pv_chg_amp_max`), so the
            # dynamic max stays unresolved and we fall back to a generic limit
            # that can exceed what the unit accepts. A per-field `control_bounds`
            # override lets the operator pin the real value shown in the app.
            ov = (self.cfg.get("control_bounds") or {}).get(key, {})
            lo = ov.get("min", lo)
            hi = ov.get("max", hi)
            step = ov.get("step", step)
            payload["min"] = lo
            payload["max"] = hi
            payload["step"] = step
            payload["mode"] = "box"
            if unit:
                payload["unit_of_measurement"] = unit
        elif isinstance(control, ctl.select):
            component = "select"
            payload["value_template"] = "{{ value_json.%s }}" % key
            payload["options"] = list(control.options_str)
        else:
            return
        self._publish_config(component, obj_id, payload)


class Bridge:
    def __init__(self, cfg: dict[str, Any]):
        self.cfg = cfg
        self.address = cfg["address"].upper()
        self.user_id = str(cfg["user_id"])
        self.pub: MqttPublisher | None = None
        self._discovery_done = False
        self._stop = asyncio.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._device = None
        self._controls: dict[str, Any] = {}
        self._controls_enabled = bool(cfg.get("controls_enabled", True))
        self._protected = set(cfg.get("protected_outputs", []))

    def request_stop(self):
        self._stop.set()

    async def run(self):
        self._loop = asyncio.get_running_loop()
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

        if self.cfg.get("debug_raw"):
            _install_raw_capture(device)
            log.info("RAW CAPTURE ENABLED (debug_raw): logging all BLE frames + "
                     "decoded messages to the journal")

        await device.connect(user_id=self.user_id)
        state, exc = await device.wait_until_authenticated_or_error(return_exc=True)
        if state is not ConnectionState.AUTHENTICATED:
            log.error("auth/connect failed: state=%s exc=%r", state, exc)
            with contextlib.suppress(Exception):
                await device.disconnect()
            return False
        log.info("AUTHENTICATED - streaming to MQTT")

        # control surface
        self._device = device
        if self._controls_enabled:
            self._controls = {
                c.key: c for c in device.get_controls(ctl.ControlType)
            }
            log.info("controls available (%d): %s",
                     len(self._controls), sorted(self._controls))
            if self._protected:
                log.info("protected outputs (OFF refused): %s", sorted(self._protected))
            assert self.pub is not None
            self.pub.set_command_handler(self._on_command)
            # subscribe now in case MQTT is already connected (on_connect also subs)
            self.pub.client.subscribe(self.pub._command_topic_filter(), qos=1)
        else:
            self._controls = {}

        publisher = asyncio.create_task(self._publish_loop(device))
        watcher = asyncio.create_task(self._watch_link(device))
        stopper = asyncio.create_task(self._stop.wait())
        _, pending = await asyncio.wait(
            {publisher, watcher, stopper}, return_when=asyncio.FIRST_COMPLETED
        )
        for t in pending:
            t.cancel()
        self._device = None  # stop accepting commands until re-authenticated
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

    def _on_command(self, field: str, payload: str):
        """Invoked in paho's network thread; hop onto the asyncio loop."""
        loop = self._loop
        if loop is None or self._device is None:
            return
        asyncio.run_coroutine_threadsafe(
            self._apply_control(field, payload), loop
        )

    async def _apply_control(self, field: str, payload: str):
        control = self._controls.get(field)
        device = self._device
        if control is None or device is None:
            log.warning("ignoring command for unknown control %r", field)
            return
        try:
            if isinstance(control, ctl.toggle):
                on = payload.strip().lower() in ("on", "true", "1", "yes", "open")
                if not on and field in self._protected:
                    log.warning("REFUSED: turning OFF protected output %r "
                                "(would cut the bridge's own power)", field)
                    # re-assert true state so HA doesn't show a phantom OFF
                    assert self.pub is not None
                    self.pub.publish_field(field, device.get_value(field))
                    return
                await control.enable_func(device, on)
                log.info("control %s -> %s", field, "ON" if on else "OFF")
            elif isinstance(control, ctl.NumberType):
                value = float(payload)
                await control.set_value_func(device, value)
                log.info("control %s -> %s", field, value)
            elif isinstance(control, ctl.select):
                await control.set_value_func(device, payload.strip())
                log.info("control %s -> %r", field, payload.strip())
            else:
                log.warning("control %s has unsupported type %s",
                            field, type(control).__name__)
        except Exception:  # noqa: BLE001
            log.exception("failed to apply control %s <- %r", field, payload)

    async def _publish_loop(self, device):
        interval = self.cfg["publish_interval"]
        full_every = self.cfg["full_republish_interval"]
        per_field = self.cfg["per_field_topics"]
        last: dict[str, Any] = {}
        last_full = 0.0
        while True:
            await asyncio.sleep(interval)
            try:
                assert self.pub is not None
                if self.pub.rediscover:
                    # (re)connected to a broker that may have dropped retained
                    # state -> re-announce discovery and push a full snapshot
                    self.pub.rediscover = False
                    self._discovery_done = False
                    last = {}
                snap = snapshot(device)
                if not snap:
                    continue
                if self.cfg["mqtt"]["ha_discovery"] and not self._discovery_done:
                    self.pub.publish_discovery(device, snap, self._controls,
                                               self._protected)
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
