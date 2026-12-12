# Bluetooth LE sensor connector (`ble`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.61 and 12 rule 23 (draft.22). Reads BLE sensors and beacons —
temperature / humidity tags, door and motion sensors, asset tags — from the gateways that hear them.

- **Gateways** (several per source, all through one MQTT broker):
  - `ruuvi_gateway`: `ruuvi/<gateway mac>/<tag mac>`, the raw advertisement in `data`;
  - `theengs`: OpenMQTTGateway / Theengs Gateway `…/BTtoMQTT/<mac>` with raw manufacturer and service data;
  - `raw_json`: any JSON with a MAC, an RSSI and the advertisement as hex (keys configurable) — ESPHome
    `esp32_ble_tracker` automations, Shelly BLE scripts, custom gateways.
- **Decoded by the connector:** BTHome v2 (also AES-CCM encrypted with the device's `bindkey_ref`; replays are
  dropped by the frame counter), Ruuvi data format 5, iBeacon (devices matched by UUID / major / minor, so phones'
  random MACs do not matter) and Eddystone UID / URL / TLM.
- **Addresses:** `{device, field}` (decoded values), `{device, metric}` (online, last_seen_s, rssi, gateway,
  gateways, adverts, tx_power, distance_m, format, decode_errors) and `{gateway, metric}` (online, last_seen_s,
  adverts, devices). RSSI and the nearest gateway are the strongest over `rssi_window_s`.
- **Events:** `ble.device_offline`, `ble.device_online`.
- **Browse:** configured devices with their decoded fields, gateways, and devices heard but not configured (sorted by
  signal, with a ready `device_entry`).
- **Read-only (12 rule 23):** MQTT CONNECT, SUBSCRIBE, PINGREQ and acknowledgements — never PUBLISH; the connector
  never connects to a BLE device.

**All Opcare's own code**; `cryptography` provides AES-CCM.

Tests: `python -m pytest connectors/ble/tests -q` with `tools/simulators/ble_network.py` (BTHome plain and encrypted,
RuuviTag, iBeacon and Eddystone sensors heard by the three gateway kinds), plus BTHome's and Ruuvi's published
vectors. In CI (test-only): bthome-ble, ruuvitag-sensor and TheengsDecoder decode the simulator's advertisements and
must agree with ours.
