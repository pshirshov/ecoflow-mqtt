"""Configuration loading for the EcoFlow MQTT bridge.

Config is a JSON file. Resolution order when no explicit path is given:
  1. $ECOFLOW_MQTT_CONFIG
  2. ./config.json (current working directory)
  3. /etc/ecoflow-mqtt/config.json
  4. ~/.config/ecoflow-mqtt/config.json
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

_SEARCH = (
    Path.cwd() / "config.json",
    Path("/etc/ecoflow-mqtt/config.json"),
    Path.home() / ".config" / "ecoflow-mqtt" / "config.json",
)


def resolve_config_path(explicit: str | os.PathLike[str] | None = None) -> Path:
    if explicit:
        return Path(explicit)
    if env := os.environ.get("ECOFLOW_MQTT_CONFIG"):
        return Path(env)
    for candidate in _SEARCH:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(
        "no config.json found; set --config / $ECOFLOW_MQTT_CONFIG or create "
        "./config.json (see config.example.json)"
    )


def load_config(path: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    cfg_path = resolve_config_path(path)
    cfg = json.loads(cfg_path.read_text())
    cfg["_path"] = str(cfg_path)

    if "address" not in cfg or "user_id" not in cfg:
        raise ValueError(f"{cfg_path}: 'address' and 'user_id' are required")

    cfg.setdefault("scan_timeout", 25)
    cfg.setdefault("run_seconds", 45)                # used by the one-shot reader
    cfg.setdefault("publish_interval", 2.0)
    cfg.setdefault("full_republish_interval", 60)
    cfg.setdefault("reconnect_backoff", [5, 10, 20, 30])
    cfg.setdefault("per_field_topics", True)
    cfg.setdefault("log_level", "INFO")
    # Debug: log every decoded protobuf message and every raw BLE frame to the
    # journal. Used to hunt for fields eflib doesn't map (e.g. cumulative energy
    # counters) and frames data_parse ignores. Heavy + may include handshake
    # bytes; leave off in normal operation.
    cfg.setdefault("debug_raw", False)

    # Control surface (write commands over MQTT). `protected_outputs` are output
    # switches the bridge will REFUSE to turn off - guards e.g. the USB output
    # that powers the Pi itself, so neither an automation nor an accidental tap
    # in HA can strand the bridge.
    cfg.setdefault("controls_enabled", True)
    cfg.setdefault("protected_outputs", ["usb_ports"])
    # Per-field number-bound overrides for HA discovery, e.g.
    #   {"dc_charging_max_amps": {"max": 8}, "dc_charging_max_amps_2": {"max": 8}}
    # Needed when the device's real limit is never sent over BLE (only the cloud
    # knows it) so the generic fallback would let HA offer out-of-range values.
    cfg.setdefault("control_bounds", {})

    mq = cfg.setdefault("mqtt", {})
    mq.setdefault("host", "localhost")
    mq.setdefault("port", 1883)
    mq.setdefault("username", None)
    mq.setdefault("password", None)
    mq.setdefault("base_topic", "ecoflow")
    mq.setdefault("client_id", "ecoflow-bridge")
    mq.setdefault("ha_discovery", True)
    mq.setdefault("discovery_prefix", "homeassistant")
    mq.setdefault("qos", 1)
    return cfg
