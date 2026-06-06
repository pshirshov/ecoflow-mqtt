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

| Topic | Payload | Retained |
|---|---|---|
| `ecoflow/<SN>/availability` | `online` / `offline` (also the LWT) | yes |
| `ecoflow/<SN>/state` | full JSON snapshot of all readings | yes |
| `ecoflow/<SN>/<field>` | individual value (e.g. `battery_level` → `59.8`) | yes |
| `homeassistant/{sensor,binary_sensor}/ecoflow_<SN>_<field>/config` | HA discovery | yes |

39 readings: `battery_level`, `input_power`/`output_power`, AC/DC/USB/solar/12V
powers, `cell_temperature`, `remaining_time_charging/discharging`, port on/off
states, `error_code`, and more. Home Assistant auto-discovers them.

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

## Notes / caveats

- Only one BLE central can hold the EcoFlow at a time — don't run the EcoFlow
  phone app against the unit while the bridge is connected.
- The LAN broker allows anonymous connections (simple for an isolated field
  network). Add a `password_file`/TLS if the network isn't trusted.
- Requires Python ≥ 3.12 (the vendored `eflib` uses PEP 695 syntax).

## License

Apache-2.0. Vendored `eflib` is Apache-2.0 from `rabits/ha-ef-ble`; see `NOTICE`.
Not affiliated with or endorsed by EcoFlow.
