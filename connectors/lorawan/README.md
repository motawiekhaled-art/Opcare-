# LoRaWAN connector (`lorawan`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.59 and 12 rule 21 (draft.22). Reads LoRaWAN sensors — meters,
environment, level, tracking, parking, cold chain — where their network server or their gateways deliver them.

- **Sources:**
  - `chirpstack`: ChirpStack v4 MQTT integration (JSON): `application/<id>/device/+/event/up|join|status`.
  - `tts`: The Things Stack MQTT integration: `v3/<app>@<tenant>/devices/+/up|join` (user `<app>@<tenant>`, API key
    as password).
  - `semtech_udp`: gateways send the Semtech UDP packet-forwarder protocol to the connector's port (only from
    `allowed_senders`, spec 2 rule 4). The connector checks each frame's MIC and decrypts its payload with the
    device's session keys (ABP or keys exported from the network server); no network server needed for monitoring.
- **Values:** from the network server's codec (`decoder: network`, the default for MQTT sources), or our own
  decoders: `cayenne` (Cayenne LPP) and `layout` (bytes at offsets: u8…s32, float, little / big endian, bit, scale,
  per FPort). Addresses: `{device, field}` (dot path into the decoded object) or `{device, metric}`.
- **Device metrics:** online, last_seen_s, uplinks, joins, rssi, snr, sf, frequency_mhz, gateways, fcnt,
  frames_lost / loss_pct (frame counter gaps), fport, confirmed, adr, battery and margin (ChirpStack status),
  airtime_ms (TTS), mic_ok (packet forwarder). **Gateway metrics** (packet forwarder): online, last_seen_s,
  uplinks, rx_packets / rx_ok / rx_forwarded / ack_pct (its stat reports), latitude, longitude.
- **Events:** `lorawan.join`, `lorawan.device_offline`, `lorawan.device_online`.
- **Browse:** configured devices with the fields of their last uplink, gateways, and devices heard but not configured
  (with a ready `device_entry`).
- **Read-only (12 rule 21):** MQTT CONNECT, SUBSCRIBE, PINGREQ and acknowledgements only — never PUBLISH, so never a
  downlink or a device-queue item. Packet forwarder: PUSH_ACK / PULL_ACK only — never PULL_RESP.

**All Opcare's own code** (the MQTT client is a copy of the `mqtt` connector's); `cryptography` provides AES / CMAC.

Tests: `python -m pytest connectors/lorawan/tests -q` with `tools/simulators/lorawan_network.py` (LoRaWAN devices
with Cayenne payloads, ChirpStack and TTS feeds into the test broker, a Semtech UDP packet forwarder). In CI
(test-only): ChirpStack v4 with its gateway bridge decodes and decrypts our packet forwarder's uplinks and publishes
them to Mosquitto for the connector, and lora-packet (npm) reads our frames.
