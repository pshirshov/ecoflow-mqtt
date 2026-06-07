# ecoflow-mqtt

Stream live readings from an **EcoFlow DELTA 3 Plus** power station to **MQTT**
over **Bluetooth LE** — with **no internet required in the field**. Runs on a
Raspberry Pi (or any Linux box with BlueZ) near the unit.

```
 EcoFlow Delta 3 Plus  ──BLE (offline)──▶  this bridge  ──▶  mosquitto (localhost:1883)
   (P351…, EF-D3…)         eflib auth       ecoflow-mqtt      │
                                                              ├─▶ LAN subscribers (HA, phone, …)
                                                              └─▶ (optional) mosquitto bridge →
                                                                   upstream broker when online
```

- **Transport:** Bluetooth LE. The EcoFlow exposes no usable local Wi-Fi API
  (its Wi-Fi path is cloud-MQTT, outbound only), so BLE is the offline channel.
- **Auth:** the Delta 3 Plus (protocol *v3*, `encrypt_type 7`) does an ECDH
  handshake, derives a session key from a built-in table, and authenticates with
  `MD5(user_id + serial_number)`. The **only** cloud-derived value is the account
  `user_id`, fetched **once online**; after that the bridge runs fully offline.
- **Protocol library:** the [`eflib`](src/ecoflow_mqtt/eflib) BLE stack is vendored
  (Apache-2.0) from [`rabits/ha-ef-ble`](https://github.com/rabits/ha-ef-ble) — see
  [`NOTICE`](NOTICE).

## Quick start (uv)

```sh
uv sync                       # create .venv, install deps + console scripts
cp config.example.json config.json
$EDITOR config.json           # set user_id (and the BLE "address")

uv run ecoflow-read           # one-shot: connect over BLE, print readings (goal 1)
uv run ecoflow-mqtt           # run the bridge daemon (goal 2)
```

Config is found via `--config`, `$ECOFLOW_MQTT_CONFIG`, then `./config.json`,
`/etc/ecoflow-mqtt/config.json`, `~/.config/ecoflow-mqtt/config.json`.

### Getting your `user_id` (one-time, online)

POST your app email/password to `https://api.ecoflow.com/auth/login` (password
base64-encoded) and read `data.user.userId`:

```sh
python - <<'PY'
import base64, json, urllib.request
email, pw = "you@example.com", "your-password"
body = {"scene":"IOT_APP","userType":"ECOFLOW","appVersion":"1.0.0",
        "oauth":{"bundleId":"com.ef.EcoFlow"},
        "email":email,"password":base64.b64encode(pw.encode()).decode()}
req = urllib.request.Request("https://api.ecoflow.com/auth/login",
        data=json.dumps(body).encode(),
        headers={"Content-Type":"application/json"})
print(json.load(urllib.request.urlopen(req))["data"]["user"]["userId"])
PY
```

## MQTT interface

| Topic | Direction | Payload | Retained |
|---|---|---|---|
| `ecoflow/<SN>/availability` | read | `online` / `offline` (also the LWT) | yes |
| `ecoflow/<SN>/state` | read | full JSON snapshot of all readings | yes |
| `ecoflow/<SN>/<field>` | read | individual value (e.g. `battery_level` → `59.8`) | yes |
| `ecoflow/<SN>/<field>/set` | **write** | new value for a controllable field | — |
| `homeassistant/{sensor,binary_sensor,switch,number,select}/ecoflow_<SN>_<field>/config` | read | HA discovery | yes |

39 readings: `battery_level`, `input_power`/`output_power`, AC/DC/USB/solar/12V
powers, `cell_temperature`, `remaining_time_charging/discharging`, port on/off
states, `error_code`, and more. Home Assistant auto-discovers them.

### Controls (write)

Publish to `ecoflow/<SN>/<field>/set` (Home Assistant does this automatically via
the discovered `switch`/`number` entities):

| Field | Entity | Command payload |
|---|---|---|
| `ac_ports` | switch | `ON` / `OFF` — AC output |
| `usb_ports` | switch | `ON` / `OFF` — USB output (**protected by default**) |
| `dc_12v_port` | switch | `ON` / `OFF` — 12V DC output |
| `ac_charging_speed` | number (W) | e.g. `600` |
| `battery_charge_limit_min` / `_max` | number (%) | e.g. `20` / `90` |
| `energy_backup_battery_level` | number (%) | e.g. `50` |
| `dc_charging_max_amps` / `_2` | number (A) | e.g. `8` |
| `energy_backup`, `energy_strategy_*`, `disable_grid_bypass` | switch | `ON` / `OFF` |

**Number bounds — `control_bounds`:** some limits are only known to the cloud and
never sent over BLE (notably the DC-input current ceiling `pv_chg_amp_max`), so the
bridge can't resolve a dynamic max and falls back to a generic one that may exceed
what the unit accepts. Pin the real value (the one the app shows) per field:

```json
"control_bounds": {
  "dc_charging_max_amps":   {"max": 8},
  "dc_charging_max_amps_2": {"max": 8}
}
```

**Safety — `protected_outputs`:** any output switch listed in `protected_outputs`
(default `["usb_ports"]`) will **never be turned OFF** by the bridge — an `OFF`
command is refused and the real state re-published. This exists because the Pi is
often powered from the EcoFlow's own USB output; without the guard, an automation
or a stray tap in HA could cut the bridge's own power and strand it. Put whichever
output powers your Pi in this list (or, better, power the Pi from a source you
won't be switching). Set `"controls_enabled": false` to expose read-only sensors.

## Deploy as a service (Raspberry Pi)

```sh
./deploy/install.sh
```

Installs uv (if missing), runs `uv sync`, installs+configures mosquitto, and
installs two systemd units: `ecoflow-btup` (boot-time Bluetooth bring-up — the
Pi's adapter comes up rfkill-blocked) and `ecoflow-mqtt` (the bridge, auto-restart).

```sh
systemctl status ecoflow-mqtt --no-pager
mosquitto_sub -h localhost -t 'ecoflow/#' -v
```

## Fan-out to an upstream broker (intermittent link)

`deploy/mosquitto-ecoflow.conf` includes a mosquitto **bridge** that forwards
everything to an upstream broker and reconnects automatically across outages.
Set `remote_password`, pick a mode, then `sudo systemctl restart mosquitto`:

- **Lossless** (`topic … out 1` + `cleansession false`, the default): queues
  messages while the link is down and replays them on reconnect (bounded by
  `max_queued_messages`). Requires daemon `mqtt.qos: 1` (the default).
- **Latest-only** (`topic … out 0`): drops in-outage samples; fresh values resume
  within ~2s of reconnect; the retained copy gives late subscribers the last value.

## Field hardening (SD card / power cuts)

`deploy/field-hardening.sh` (optional, run once with `sudo`) reduces SD-card wear
and power-cut risk for an unattended box: turns **mosquitto persistence off** (no
periodic retained-DB writes — the bridge re-announces discovery + state on every
reconnect, so nothing is lost) and sends **journald logs to RAM** (`Storage=volatile`).
It also contains a commented block to enable the hardware **watchdog** (auto-reboot
on a post-brownout hang). The base Raspberry Pi OS already does the important bits
(ext4 journaling, `fsck.repair=yes`, `noatime`, no swap).

> Tip: power the Pi from a source you won't be switching (wall adapter / the AC
> outlet), not the EcoFlow USB output — otherwise toggling that output power-cycles
> the Pi. The `protected_outputs` guard prevents the bridge from doing this, but a
> separate supply removes the risk entirely.

## Notes / caveats

- Only one BLE central can hold the EcoFlow at a time — don't run the EcoFlow
  phone app against the unit while the bridge is connected.
- The LAN broker allows anonymous connections (simple for an isolated field
  network). Add a `password_file`/TLS if the network isn't trusted.
- Requires Python ≥ 3.12 (the vendored `eflib` uses PEP 695 syntax).
- **No cumulative energy totals over BLE.** The unit transmits only *instantaneous*
  power (W); it sends no watt-hour counter in any BLE message (verified against the
  full field set it emits). The app's "generated today / total kWh" figures are
  integrated in EcoFlow's cloud from the streamed power. Offline, reconstruct them
  by integrating a power sensor — e.g. a Home Assistant `integration` (Riemann sum)
  sensor on `solar_input_power` plus a `utility_meter` with `cycle: daily`.
- `debug_raw: true` logs every decoded message and raw BLE frame to the journal
  (`RAWMSG`/`RAWPKT`) for protocol spelunking. Heavy; leave off in normal use.

## License

Apache-2.0. Vendored `eflib` is Apache-2.0 from `rabits/ha-ef-ble`; see `NOTICE`.
Not affiliated with or endorsed by EcoFlow.
