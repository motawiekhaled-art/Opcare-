# Zigbee connector (`zigbee`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.60 and 12 rule 22 (draft.22). Reads Zigbee sensors, plugs,
meters, valves and lights where the site's coordinator software publishes them.

- **Sources:**
  - `zigbee2mqtt`: the bridge's MQTT topics — `bridge/devices` (model, vendor, power source, interview state and the
    "exposes" that name and type every value), `bridge/info`, `bridge/state`, device state messages and availability.
    Devices are found by `friendly_name` or `ieee_address` (renames are followed).
  - `deconz`: deCONZ / Phoscon REST API (`/config`, `/sensors`, `/lights`, GET only, every `poll_s`) and the
    gateway's event WebSocket for changes between polls. A device is the set of resources whose uniqueid starts
    with its `mac`; temperature and humidity are scaled from deCONZ hundredths.
- **Addresses:** `{device, property}` (Zigbee2MQTT property, dot path for composite values such as `color.x`;
  binary values follow the expose's value_on / value_off), `{device, metric}` (online, last_seen_s, messages,
  linkquality, battery, interview_ok, supported, model, vendor, power_source) and `{network}` (bridge_online,
  devices, devices_offline, permit_join, channel, pan_id, version).
- **Events:** `zigbee.permit_join` (high: the network was opened for joining), `zigbee.device_joined`,
  `zigbee.device_offline`, `zigbee.device_online`.
- **Browse:** configured devices with every exposed property (unit, settable or not), the network, and devices on
  the coordinator that are not configured yet (with a ready `device_entry`).
- **Read-only (12 rule 22):** MQTT CONNECT, SUBSCRIBE, PINGREQ and acknowledgements — never PUBLISH, so never `/set`,
  `/get` or `bridge/request/*`; deCONZ by HTTP GET and a WebSocket that the connector only reads.

**All Opcare's own code** (the MQTT client is a copy of the `mqtt` connector's; HTTP and WebSocket come from the SDK).

Tests: `python -m pytest connectors/zigbee/tests -q` with `tools/simulators/zigbee_network.py` (Zigbee2MQTT topics for
Aqara, Tuya and Philips devices; a deCONZ gateway with REST and WebSocket). In CI (test-only):
zigbee-herdsman-converters (the device definitions Zigbee2MQTT runs on) turns raw Zigbee attribute reports of real
models into Zigbee2MQTT state and exposes, which the connector must read correctly.
