"""Metadata for EcoFlow Delta 3 Plus readings -> Home Assistant MQTT discovery.

Each entry maps a field name (eflib public_name) to its presentation metadata.
Fields not listed are still published to MQTT but get inferred metadata (or, for
discovery, a best-effort guess based on the value type and name suffix).
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class FieldMeta:
    unit: str | None = None
    device_class: str | None = None
    state_class: str | None = None  # measurement | total | total_increasing
    component: str = "sensor"        # sensor | binary_sensor
    icon: str | None = None
    name: str | None = None          # human label; default derived from key


_POWER = FieldMeta(unit="W", device_class="power", state_class="measurement")
_PCT = FieldMeta(unit="%", device_class="battery", state_class="measurement")
_PCT_PLAIN = FieldMeta(unit="%", state_class="measurement")
_TEMP = FieldMeta(unit="°C", device_class="temperature", state_class="measurement")
_DUR_MIN = FieldMeta(unit="min", device_class="duration")
_AMP = FieldMeta(unit="A", device_class="current", state_class="measurement")
_BOOL = FieldMeta(component="binary_sensor")


FIELD_META: dict[str, FieldMeta] = {
    # battery
    "battery_level": _PCT,
    "battery_level_main": _PCT,
    "energy_backup_battery_level": FieldMeta(unit="%", device_class="battery",
                                             state_class="measurement",
                                             name="Backup reserve level"),
    "battery_charge_limit_min": _PCT_PLAIN,
    "battery_charge_limit_max": _PCT_PLAIN,
    # power flows
    "ac_input_power": _POWER,
    "ac_output_power": _POWER,
    "input_power": _POWER,
    "output_power": _POWER,
    "dc_port_input_power": _POWER,
    "dc_port_2_input_power": _POWER,
    "dc12v_output_power": _POWER,
    "usbc_output_power": _POWER,
    "usbc2_output_power": _POWER,
    "usba_output_power": _POWER,
    "usba2_output_power": _POWER,
    "battery_input_power": _POWER,
    "battery_output_power": _POWER,
    "solar_input_power": _POWER,
    "solar_input_power_2": _POWER,
    "ac_charging_speed": _POWER,
    "max_ac_charging_power": _POWER,
    # current limits
    "dc_charging_max_amps": _AMP,
    "dc_charging_max_amps_2": _AMP,
    # temperature
    "cell_temperature": _TEMP,
    # durations
    "remaining_time_charging": FieldMeta(unit="min", device_class="duration",
                                         name="Time to full"),
    "remaining_time_discharging": FieldMeta(unit="min", device_class="duration",
                                            name="Time to empty"),
    # enums (numeric state)
    "dc_port_state": FieldMeta(name="DC port state"),
    "dc_port_2_state": FieldMeta(name="DC port 2 state"),
    "error_code": FieldMeta(name="Error code"),
    # booleans -> binary sensors
    "error_occurred": FieldMeta(component="binary_sensor", device_class="problem"),
    "ac_ports": _BOOL,
    "usb_ports": _BOOL,
    "dc_12v_port": _BOOL,
    "plugged_in_ac": FieldMeta(component="binary_sensor", device_class="plug"),
    "energy_backup": _BOOL,
    "energy_strategy_self_powered": _BOOL,
    "energy_strategy_scheduled": _BOOL,
    "energy_strategy_tou": _BOOL,
    "disable_grid_bypass": _BOOL,
}


def infer_meta(key: str, value) -> FieldMeta:
    """Best-effort metadata for a field that isn't in FIELD_META."""
    if key in FIELD_META:
        return FIELD_META[key]
    if isinstance(value, bool):
        return _BOOL
    k = key.lower()
    if k.endswith(("_power", "_watt")) or k.endswith("_w"):
        return _POWER
    if "temp" in k:
        return _TEMP
    if k.endswith(("_amps", "_amp", "_curr")):
        return _AMP
    if "soc" in k or k.endswith("_level") or k.endswith("_pct"):
        return _PCT_PLAIN
    if "time" in k:
        return _DUR_MIN
    return FieldMeta()


def label_for(key: str, meta: FieldMeta) -> str:
    if meta.name:
        return meta.name
    return key.replace("_", " ").strip().capitalize()
