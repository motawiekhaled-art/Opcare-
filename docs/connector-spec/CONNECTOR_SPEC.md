# Opcare DAQ Connector Specification

| Item | Value |
|---|---|
| Document | OSS-DAQ-CON-001 |
| Spec version | **1.0.0-draft.23** (`"spec": "1.0"` in messages) — draft.2 adds the `udp` and `snmp` profiles (15.8, 15.9); draft.3 lists the DNP3 link-layer frames (15.6) and limits secret `*_ref` fields to `connection` (3); draft.4 makes `iec104` an ordinary connector with Opcare's own stack (2 rule 7, 15.5), allows counter interrogation only without freeze or reset, adds browse by interrogation, the guard request names and the `conn.failover` event (10); draft.5 adds the `bacnet` profile (15.10); draft.6 completes the `camera` profile (15.7: stream checks, event values, browse); draft.7 adds the record profiles `sql`, `rest` and `file` (15.11–15.13) and the `/data` state rule for them (2 rule 3); draft.8 adds the clinical profiles `hl7`, `astm`, `sdc` and `fhir` (15.14–15.17), patient privacy (14a), TCP listeners (2 rule 4) and protocol acknowledgements (12 rule 6); draft.9 adds the building profiles `knx` and `lon` (15.18, 15.19) and their UDP ports (2 rule 4); draft.10 adds the PLC profiles `enip` and `profinet` (15.20, 15.21) and raw Ethernet for `profinet` (2 rule 4); draft.11 adds the native PLC profiles `s7`, `melsec` and `fins` (15.22–15.24); draft.12 adds the IoT messaging profiles `coap`, `lwm2m` and `amqp` (15.25–15.27), the LwM2M server's UDP ports (2 rule 4) and AMQP acknowledgements (12 rule 6); draft.13 adds the metering profiles `dlms`, `iec62056`, `mbus` and `wmbus` (15.28–15.31), the HLS-GMAC reply and the M-Bus link requests (12 rule 7); draft.14 adds the oil & gas and process profiles `hart`, `wits0`, `witsml`, `etp` and `opcda` (15.32–15.36), placement of a source on a named edge node (6 rule 9, `edge_id`), the OPC Classic bridge (2 rule 8), the WITS0 listener (2 rule 4), `OPCARE_MQTT_CA_FILE` (3) and the WITS heartbeat and HART session requests (12 rule 7); draft.15 adds the vehicle, marine and fleet profiles `can` (J1939, DBC signals, CANopen), `nmea2000`, `ais` and `teltonika` (15.37–15.40), CAN interfaces and their gateways' UDP ports and the tracker listener (2 rule 4), Teltonika record acknowledgements (12 rule 6), and the J1939 request, CANopen SDO upload and NMEA 2000 ISO request (12 rule 7); draft.16 adds the energy transition profiles `ocpp` (a read-only OCPP 1.6J / 2.0.1 proxy) and `sunspec` (15.41, 15.42), the OCPP proxy's listener (2 rule 4), forwarding proxies (12 rule 8) and the IEC 61400-25 wind turbine profile of `iec61850` (15.4); draft.17 adds the IT, network and cloud profiles `flow` (NetFlow v5 / v9, IPFIX, sFlow), `websocket` and `grpc` (gNMI and generic gRPC with server reflection) (15.43–15.45), the flow collector's UDP ports (2 rule 4), WebSocket subscribe messages (12 rule 9), the gRPC read-method rule (12 rule 10), S3 object storage in `file` (15.13) and OPC UA history back-fill (15.2); draft.18 adds the discrete manufacturing profiles `mtconnect` (agent REST and SHDR adapter) and `iolink` (IO-Link JSON REST API and ifm IoT Core, with IODD decoding) (15.46, 15.47), the MTConnect and IO-Link read rules (12 rule 11) and machine discovery by OPC UA companion specification (15.2: EUROMAP 77 / 83, umati, PackML, Weihenstephan, Machinery); draft.19 adds the transport and infrastructure profiles `datex2` (road traffic data from traffic centres), `transit` (GTFS Realtime and SIRI) and `surveillance` (ADS-B / Mode S receivers and ASTERIX) (15.48–15.50), NTCIP device profiles of `snmp` (15.9: signal controllers, message signs, road weather stations, detectors; `bit` and `multi` / `message_id` transforms), the ASTERIX listener (2 rule 4) and the feed read rule (12 rule 12); draft.20 adds the data-centre and telecom profiles `redfish` (server BMCs), `ipmi` (IPMI 2.0 RMCP+), `prometheus` (Prometheus / OpenMetrics exporters) and `netconf` (YANG data over SSH) (15.51–15.54) and their read rules (12 rules 13–16); draft.21 adds the video and imaging profiles `srt` (SRT contribution streams), `gigevision` (machine vision cameras with GenICam), `dicom` (PACS, modalities and worklists, with a counting storage receiver) and `webrtc` (WHEP live streams) (15.55–15.58), the SRT, GigE Vision stream and DICOM receiver ports (2 rule 4) and their read rules (12 rules 17–20); draft.22 adds the wireless IoT profiles `lorawan` (ChirpStack, The Things Stack and Semtech packet forwarders), `zigbee` (Zigbee2MQTT and deCONZ), `ble` (Bluetooth LE advertisements through gateways: BTHome, Ruuvi, iBeacon, Eddystone) and `matter` (python-matter-server and OpenThread Border Router) (15.59–15.62), the packet forwarder's UDP port (2 rule 4) and their read rules (12 rules 21–24); **draft.23 adds control images (12a): separate images of the `modbus`, `opcua`, `iec104` and `dnp3` connectors that may write the points a retained control document lists (topic `control`, admin op `write`, events `control.*`), while every read-only image stays unchanged and still cannot write** |
| Date | 19 December 2026 |
| Parent documents | MVP Scope OSS-DAQ-MVP-001 v0.2 · Architecture OSS-DAQ-ARC-001 v0.1 (section 7) |
| Status | Draft for engineering review |
| Owner | Opcare Smart Services |

This document is **normative**. A connector that follows it can be started, configured, monitored and replaced by the platform without any change to the platform. The machine-readable parts of this spec live next to this file:

| File | Content |
|---|---|
| `schemas/*.schema.json` | JSON Schema (2020-12) for every message |
| `schemas/protocols/*.config.schema.json` | Configuration schema per connector type |
| `schemas-control/control/*.schema.json` | Control document and write request (12a; copied only into control images) |
| `readonly-images.json` | Every read-only image's files with their SHA-256, recorded before control images existed (12a rule 1) |
| `asyncapi.yaml` | AsyncAPI 3.0 description of every MQTT topic |
| `examples/` | Valid example messages (checked in CI) |
| `connectors/sdk-python/` (repository) | Reference SDK that implements the generic parts |

Where this text and a schema disagree, **the schema wins** and the text must be corrected.

---

## 0. Conventions

- The key words **MUST**, **MUST NOT**, **SHOULD**, **SHOULD NOT** and **MAY** are used as in RFC 2119.
- All messages are UTF-8 JSON objects. Unknown fields **MUST** be ignored by receivers (forward compatibility) unless a schema says `additionalProperties: false`.
- All timestamps are RFC 3339 strings in UTC with a `Z` suffix and millisecond precision: `2026-11-03T18:02:11.250Z`.
- Durations in field names carry their unit: `_ms`, `_s`.
- Identifiers:

| Identifier | Pattern | Example |
|---|---|---|
| `site` | `^[a-z0-9][a-z0-9-]{0,62}$` | `ss-giza-220kv` |
| `source_id` | `^[a-z0-9][a-z0-9-]{0,62}$` | `iec61850-relay-f21` |
| `tag_id` | dot-separated segments, each `[a-z0-9][a-z0-9-]*`, max 200 chars | `ss-giza.bay05.relay-f21.ia` |
| `request_id`, `boot` | UUID (any version) | `0b6f…` |
| event `id` | ULID (26 chars, Crockford base32) | `01JBX3Q7K2M8V5T9N4R6C1D0EF` |

## 1. Terms

| Term | Meaning |
|---|---|
| **Connector type** | A program that speaks one protocol, e.g. `modbus`, `iec104`. Shipped as one container image. |
| **Source** | One configured connection (one channel) handled by one running connector. A source may contain several devices (e.g. several Modbus unit IDs on one RS-485 bus). |
| **Point** | One value the source reads. Each point maps to exactly one platform `tag_id`. |
| **Edge agent** | The supervisor on the edge node. Starts and stops connector containers, provides their environment and secrets. |
| **Local broker** | The Mosquitto broker on the same edge node. Connectors talk **only** to it. |
| **Platform** | Central services (config service, ingest, alarm engine, API). |

## 2. Packaging

1. A connector type **MUST** be delivered as an OCI container image named `opcare/connector-{type}:{semver}`.
2. The image **MUST** contain `/opcare/manifest.json` that validates against `schemas/manifest.schema.json`, and the configuration schema it declares.
3. The container **MUST** run as a non-root user (UID `10001`), **MUST** work with a read-only root file system, and **MAY** write only to:
   - `/data` (persistent, per source; at most 100 MB) — e.g. the read positions of `sql` history queries and `file` logs (draft.7), which **MUST** survive a restart so rows are neither repeated nor lost
   - `/tmp` (tmpfs)
4. The container **MUST NOT** open listening ports. All communication is outbound to the local broker and to field devices. **Exception — listener connectors:** `udp` (section 15.8), `snmp` with traps enabled (section 15.9) and `bacnet` with `local_port` set (section 15.10) **MAY** bind the one UDP port named in their configuration, and no other. They **MUST** drop every datagram whose source address is not in their configuration (counted in diagnostics, never published). `hl7` in mode `listen` (15.14) and `astm` with transport `tcp_listen` (15.15) **MAY** bind the one TCP port named in their configuration (draft.8): a connection from an address that is not a configured sender **MUST** be closed at once, before anything is read (counted in diagnostics). `knx` in mode `routing` (15.18) **MAY** bind the KNX IP multicast port of its configuration (3671) and join its multicast group, and `lon` (15.19) **MAY** bind its IP-852 channel port (`bind_port`, 1628) (draft.9); `knx` tunnelling and `lon` **MUST** drop datagrams that do not come from the configured interface or routers. `profinet` (15.21) binds no port but reads and sends raw Ethernet frames of the PROFINET EtherType (0x8892) on one interface (draft.10): its container **MUST** be given `CAP_NET_RAW` and the host network (or a macvlan interface on the PROFINET segment) and no other capability; it **MUST** ignore every other EtherType. `lwm2m` (15.26) is an LwM2M server: devices register with it, so it **MAY** bind its two UDP ports, `port` (CoAP, 5683) and `dtls_port` (CoAP over DTLS, 5684) (draft.12); it answers registrations only from configured endpoints (others get 4.03 Forbidden and are listed in browse), and over DTLS only from the PSK identity configured for that endpoint. `wits0` in mode `listen` (15.33) **MAY** bind the one TCP port `bind_port` (draft.14); a connection from an address not in `allowed_senders` **MUST** be closed at once, and only one feed is accepted at a time. **Draft.15:** `teltonika` (15.40) **MAY** bind the one TCP port `bind_port`; trackers on the mobile network have no fixed address, so a tracker is identified by its IMEI, the first thing it sends: an IMEI that is not configured is refused (0x00) and the connection closed; with `allowed_networks`, a connection from outside them is closed before anything is read. `ais` in mode `udp` (15.39) **MAY** bind the one UDP port `bind_port` and drops datagrams from addresses not in `allowed_senders`. `can` and `nmea2000` (15.37, 15.38) with a UDP gateway **MAY** bind `local_port` and drop datagrams that do not come from the configured gateway. With `adapter: socketcan`, the container **MUST** be given the edge node's CAN interface (host network, or the interface moved into the container's network namespace) and no capability: a CAN_RAW socket needs none. **Draft.16:** `ocpp` (15.41) **MAY** bind the one TCP port `bind_port` (WebSocket, with TLS when `server_tls` is set): EV chargers connect to it as to their central system; with `allowed_networks`, a connection from outside them is closed before anything is read; a request whose path does not name a charge point is refused (HTTP 404), as is a charger that is not configured when `unknown_chargers` is `refuse`. **Draft.17:** `flow` (15.43) **MAY** bind the UDP port `bind_port` (2055: NetFlow v5 / v9 and IPFIX) and, when set, `sflow_port` (6343); it **MUST** drop datagrams whose source is not a configured exporter (counted and listed in browse, never decoded into values). **Draft.19:** `surveillance` with input `asterix` (15.50) **MAY** bind the one UDP port `port` (default 8600) and join the configured `multicast_group`; with `senders` set it **MUST** drop datagrams from any other source. **Draft.21:** `srt` with a stream in mode `listener` (15.55) **MAY** bind that stream's UDP `port` and **MUST** drop handshakes from addresses outside its `allowed_senders` (counted, never answered). `gigevision` with a camera's `stream` set (15.56) **MAY** bind that UDP port and join the multicast group the camera streams to; it **MUST** count only packets from the camera's address. `dicom` with a `receiver` (15.57) **MAY** bind its one TCP `port` (default 11112, DICOM's 104 mapped to it): a connection from an address outside `allowed_callers` **MUST** be closed at once, before anything is read, and an association from an allowed address with another calling AE title is rejected. `webrtc` (15.58) binds no listening port: each session's UDP socket is its ICE host candidate, as for any viewer. **Draft.22:** `lorawan` with source `semtech_udp` (15.59) **MAY** bind its one UDP `port` (default 1700) and **MUST** drop datagrams from addresses outside `allowed_senders` (and, when `gateways` is set, from other gateway EUIs) without answering them. `zigbee`, `ble` and `matter` (15.60–15.62) bind no port: they connect out to a broker, a gateway or a controller. Ports below 1024 (e.g. syslog 514, SNMP traps 162) cannot be bound by the non-root user: the connector binds a port ≥ 1024 and the edge agent maps the standard port to it (e.g. `-p 514:5514/udp`).
5. **One container runs exactly one source.** Scaling is done by running more containers.
6. The image **MUST** carry OCI labels `org.opencontainers.image.version` and `org.opencontainers.image.licenses` (SPDX expression).
7. **GPL rule.** A connector that links GPL code (none today: `iec104` uses Opcare's own IEC 104 stack since draft.4) **MUST** live in its own repository with its own licence file, **MUST** depend on the platform only through this specification (MQTT messages), and **MUST NOT** import any code from the closed platform repositories, including `sdk-python`. Such a connector implements the generic behaviour of this spec itself (the C SDK is released with it under GPL).

8. **Windows bridge (draft.14).** A connector whose protocol only exists on Windows (`opcda`, 15.36: COM/DCOM) **MAY** be delivered as a Python package run by the **Opcare edge bridge** instead of a container: a Windows service (`OpcareBridge`, installed by `bridges/opc-classic/install-bridge.ps1`) on the OPC server's computer or a computer with DCOM access to it. The bridge is an edge node of its own (6 rule 9): it connects to the site broker over MQTT/TLS (`mqtts://`, with the site CA in `OPCARE_MQTT_CA_FILE`), runs only the sources whose `edge_id` is its own, gives each the environment of section 3 and a data directory of its own, and answers admin requests on `agent-{edge_id}`. Every other rule of this spec applies unchanged (one source per runtime, read-only guard, topics, status, events); rules 1–3 and 6 (image, manifest file, user, labels) are replaced by the package's manifest in `connectors/{type}/manifest.json` and the service account the site chooses for DCOM. The bridge opens no listening port.

### 2.1 Manifest (`/opcare/manifest.json`)

```json
{
  "spec": "1.0",
  "type": "modbus",
  "name": "Modbus TCP / RTU",
  "version": "1.0.0",
  "license": "LicenseRef-Opcare-Proprietary",
  "config_schema": "/opcare/config.schema.json",
  "capabilities": {
    "modes": ["poll"],
    "browse": false,
    "read_now": true,
    "device_timestamps": false,
    "tls": false
  },
  "limits": { "max_points": 5000, "min_scan_ms": 100 }
}
```

## 3. Runtime environment

The edge agent starts each connector with these environment variables. A connector **MUST** fail fast (exit code `2`) if a required one is missing.

| Variable | Required | Example | Meaning |
|---|---|---|---|
| `OPCARE_SITE` | yes | `ss-giza-220kv` | Site id used in topics |
| `OPCARE_EDGE_ID` | yes | `edge-01` | Edge node id (for logs) |
| `OPCARE_SOURCE_ID` | yes | `iec61850-relay-f21` | This source; also the MQTT component id |
| `OPCARE_MQTT_URL` | yes | `mqtt://broker:1883` | Local broker (`mqtt://` or `mqtts://`) |
| `OPCARE_MQTT_USERNAME` | yes | `src-iec61850-relay-f21` | Broker account for this source |
| `OPCARE_MQTT_PASSWORD_FILE` | yes | `/run/secrets/mqtt_password` | File holding the broker password |
| `OPCARE_SECRETS_DIR` | no | `/run/secrets` | Directory of secret files (default `/run/secrets`) |
| `OPCARE_DATA_DIR` | no | `/data` | Persistent directory (default `/data`) |
| `OPCARE_LOG_LEVEL` | no | `info` | `debug`, `info`, `warn`, `error` |
| `OPCARE_MQTT_CA_FILE` | no | `C:\\ProgramData\\Opcare\\bridge\\site-ca.pem` | CA certificate (PEM) that signed the broker's certificate, for `mqtts://` when it is not publicly trusted (draft.14; the edge bridge, 2 rule 8) |

**Secrets** (device passwords, private keys) are never inside the configuration document. Fields ending in `_ref` **inside `connection`** name a file in `OPCARE_SECRETS_DIR` (elsewhere `_ref` is an ordinary name, e.g. the IEC 61850 `object_ref` and `rcb_ref` of 15.4). Example: `"password_ref": "relay-f21-password"` → read `/run/secrets/relay-f21-password`. A missing secret file is error `SECRET_MISSING`.

## 4. MQTT rules

| Rule | Value |
|---|---|
| Protocol | MQTT 5.0 **SHOULD** be used; 3.1.1 **MAY** be used |
| Client id | `{site}.{source_id}` |
| Session | Clean start = false, session expiry 3600 s (MQTT 5); clean session = false (3.1.1) |
| QoS | 1 for every topic |
| Max payload | 256 KiB. Larger results **MUST** be split (see batching and paging) |
| Keep-alive | 30 s |
| Last Will | Topic `status`, retained, QoS 1, payload = offline status (section 9.2) |

### 4.1 Topics

`{s}` = `OPCARE_SITE`, `{id}` = `OPCARE_SOURCE_ID`.

| Topic | Direction | Retained | Message schema |
|---|---|---|---|
| `opcare/v1/{s}/config/{id}` | platform → connector | yes | `protocols/{type}.config.schema.json` |
| `opcare/v1/{s}/data/{id}` | connector → platform | no | `value-batch.schema.json` |
| `opcare/v1/{s}/event/{id}` | connector → platform | no | `event.schema.json` |
| `opcare/v1/{s}/status/{id}` | connector → platform | **yes** | `status.schema.json` |
| `opcare/v1/{s}/admin/{id}/req` | platform → connector | no | `admin-request.schema.json` |
| `opcare/v1/{s}/admin/{id}/res` | connector → platform | no | `admin-response.schema.json` |
| `opcare/v1/{s}/control/{id}` | platform → control connector | yes | `control/control-config.schema.json` (12a; control images only) |

The broker ACL for a source account **MUST** allow publish only to its `data`, `event`, `status` and `admin/…/res` topics, and subscribe only to its `config` and `admin/…/req` topics, plus its `control` topic for a source that runs a control image (12a). Connectors **MUST NOT** publish or subscribe anywhere else.

## 5. Lifecycle

```
            ┌──────────┐ config valid ┌────────────┐ connected ┌─────────┐
start ─────►│ WAITING_ ├─────────────►│ CONNECTING ├──────────►│ RUNNING │◄─┐
            │ CONFIG   │◄──┐          └─────┬──────┘           └──┬──────┘  │
            └────┬─────┘   │ new config     │ fatal                │ partial  │ recovered
                 │ invalid │                ▼                      ▼          │
                 ▼         │           ┌────────┐            ┌──────────┐     │
            ┌────────┐     └───────────┤ ERROR  │            │ DEGRADED ├─────┘
            │ ERROR  │                 └────────┘            └──────────┘
            └────────┘          SIGTERM from any state → STOPPING → exit 0
```

| State | Meaning |
|---|---|
| `starting` | Process started, connecting to broker |
| `waiting_config` | Connected to broker, no valid configuration yet |
| `connecting` | Valid configuration; connecting to the device(s) |
| `running` | All enabled devices connected and acquiring |
| `degraded` | At least one device connected, at least one not; or scan overruns |
| `error` | Cannot acquire anything (invalid config, all devices unreachable, auth failure) |
| `stopping` | Shutting down after SIGTERM |
| `offline` | Only ever sent by the Last Will |

### 5.1 Start-up sequence (MUST, in this order)

1. Read environment; exit `2` if a required variable is missing.
2. Generate a new `boot` UUID for this process.
3. Connect to the local broker with the Last Will set (section 9.2).
4. Publish status `starting`, then `waiting_config`.
5. Subscribe to the `config` and `admin/…/req` topics.
6. On a configuration message: validate it (section 6.1). Valid → state `connecting`; invalid → state `error` with `CFG_INVALID` and keep waiting.
7. Connect to the device(s) and start acquisition.
8. Publish the status heartbeat every 10 s (and immediately on every state change).

### 5.2 Configuration changes

- A configuration message with a higher `revision` than the one running **MUST** be applied within 5 s.
- If only `points` changed, the connector **SHOULD** apply them without dropping the device connection.
- If the new configuration is invalid, the connector **MUST** keep running the previous valid configuration, publish event `config.rejected`, and report `last_error` = `CFG_INVALID` while staying in its current state.
- A configuration with `"enabled": false` **MUST** close all device connections and move to `waiting_config` (status shows `config_revision`).
- An empty retained message on the config topic means the source was deleted: disconnect and stay in `waiting_config`.
- After applying, publish event `config.applied` with the revision.

### 5.3 Shutdown

On SIGTERM the connector **MUST**, within 10 s: stop acquisition, publish any pending batch, publish status `stopping`, disconnect from devices, send a normal MQTT DISCONNECT (so the Last Will is **not** sent), and exit `0`. The edge agent then publishes nothing; the platform shows the source as stopped from the last `stopping` status.

## 6. Configuration document

Validated by `schemas/config-envelope.schema.json` plus the type schema in `schemas/protocols/`.

```json
{
  "spec": "1.0",
  "revision": 7,
  "site": "ss-giza-220kv",
  "source_id": "modbus-mcc-01",
  "type": "modbus",
  "name": "MCC-01 energy meters",
  "enabled": true,
  "connection": { "...": "protocol specific, section 15" },
  "acquisition": {
    "default_scan_ms": 1000,
    "batch_max_values": 500,
    "batch_max_ms": 1000,
    "integrity_s": 900,
    "request_timeout_ms": 3000
  },
  "points": [
    {
      "tag_id": "ss-giza.mcc01.meter-03.p-total",
      "address": { "...": "protocol specific, section 15" },
      "data_type": "float",
      "scaling": { "gain": 0.001, "offset": 0 },
      "unit": "kW",
      "deadband": { "mode": "abs", "value": 0.5 },
      "scan_ms": 1000,
      "enabled": true
    }
  ]
}
```

### 6.1 Validation rules

A configuration is valid only if **all** of these hold:

1. It validates against the envelope schema and the schema for its `type`.
2. `spec` major version equals the connector's; otherwise `CFG_UNSUPPORTED_SPEC`.
3. `site` and `source_id` equal the environment values.
4. `type` equals the manifest type.
5. Every `tag_id` is unique within the document.
6. Every `*_ref` secret file named in `connection` exists and is readable.
7. Every `scan_ms` ≥ manifest `limits.min_scan_ms`; number of points ≤ `limits.max_points`.
8. Protocol-specific checks in section 15 pass.
9. **Placement (draft.14).** The optional top-level field `edge_id` (`^[a-z0-9][a-z0-9-]{0,62}$`) names the edge node that runs the source. An edge agent runs a source when `edge_id` equals its own id, or when `edge_id` is absent and it is the site's main edge node; every other agent ignores the document. When a new revision moves a source to another node, the old node stops it without clearing its status (the new node takes the status over) and the new node starts it. Admin requests for a source that is not yet saved (`test_connection`, `browse`) go to the component `agent-{edge_id}` of the named node; the main node also answers on `edge-agent`. A node that is offline leaves its sources `stopped` in the platform's view until it reconnects.

### 6.2 Point fields

| Field | Required | Meaning |
|---|---|---|
| `tag_id` | yes | Platform tag this point feeds |
| `address` | yes | Protocol-specific address object (section 15) |
| `data_type` | yes | Platform type of the published value: `bool`, `int`, `float`, `string`, `enum` |
| `scaling` | no | `value = raw × gain + offset`, applied only to `int` and `float`. Default `{gain: 1, offset: 0}` |
| `unit` | no | Engineering unit after scaling (informational for the connector) |
| `deadband` | no | `{mode: "abs" \| "pct", value}`. `pct` is a percentage of the last published value. Default none (every change is published) |
| `scan_ms` | no | Poll period for poll-mode points. Default `acquisition.default_scan_ms` |
| `enabled` | no | Default `true` |

`int` values **MUST** be published as JSON integers; if scaling makes them non-integer, the connector publishes a float and the config should declare `float`.

## 7. Publishing values

### 7.1 Value batch message

```json
{
  "spec": "1.0",
  "src": "modbus-mcc-01",
  "boot": "6c1e3b9e-1f7e-4a8e-9a33-3f1c2d4b5a60",
  "seq": 1842,
  "sent": "2026-11-03T18:02:12.003Z",
  "values": [
    { "t": "ss-giza.mcc01.meter-03.p-total", "v": 412.7, "q": 192,
      "ts": "2026-11-03T18:02:11.250Z", "rx": "2026-11-03T18:02:11.262Z" }
  ]
}
```

| Field | Rule |
|---|---|
| `boot` | The process `boot` UUID |
| `seq` | Starts at 1 for each `boot`, +1 for every batch, never skipped. The platform uses `(boot, seq)` to detect lost batches |
| `values[].t` | `tag_id` |
| `values[].v` | Scaled value of the point's `data_type`; `null` only when `q` is a Bad code |
| `values[].q` | Quality code, section 8 |
| `values[].ts` | Device timestamp if the protocol provides one and its time-quality is valid; otherwise equal to `rx` |
| `values[].rx` | Time the connector received the value |
| `values[].f` | Optional array of protocol-native flag names, for diagnostics only (e.g. `["NT","SB"]`) |

### 7.2 When to publish

1. **Report by exception.** A value is added to the batch only when it changed beyond its deadband, or its quality changed, since it was last published.
2. **Integrity refresh.** Every `acquisition.integrity_s` seconds (default 900; `0` disables) every enabled point is published once even if unchanged. Refresh values carry the last value and quality, `ts = rx =` time of the refresh, and `f: ["INTEGRITY"]`. Points currently Bad because of communication loss are not refreshed.
3. **Batching.** A batch is published when it holds `batch_max_values` values (default 500) or its oldest value is `batch_max_ms` old (default 1000), whichever comes first. Batches **MUST** stay under 256 KiB.
4. **Communication loss.** When a device becomes unreachable, every point of that device **MUST** be published once with `v: null`, `q: 24` (`BAD_COMM_FAILURE`), `ts = rx = now`. No further values are published for it until it recovers.
5. **Recovery.** After reconnecting, every point of that device **MUST** be published with fresh values (a general interrogation / integrity poll where the protocol has one).
6. **Order.** Values for the same tag **MUST** be published in time order. Values buffered inside the device (IEC 61850 buffered reports, DNP3 events, IEC 104 spontaneous data with time tags) **MUST** all be published, not only the latest.
7. **Back-pressure.** If the local broker is unreachable, the connector keeps an in-memory queue of at most 100,000 values, then drops the oldest and counts them in `stats.dropped_total`. (Normally this never happens: the local broker runs on the same node.)

## 8. Quality codes

The platform uses one 8-bit quality code, aligned with the OPC Data Access quality byte so it passes unchanged to the OPC UA server and historians.

| Code | Name | Use when |
|---|---|---|
| **192** | `GOOD` | Value valid |
| **216** | `GOOD_LOCAL_OVERRIDE` | Value valid but forced or substituted at the device by an operator |
| **64** | `UNCERTAIN` | Device marks the value questionable, test mode, or blocked |
| **68** | `UNCERTAIN_LAST_USABLE` | Device says the value is not up to date (old data, not topical) |
| **80** | `UNCERTAIN_SENSOR_NOT_ACCURATE` | Device reports reference or calibration error |
| **84** | `UNCERTAIN_EU_EXCEEDED` | Overflow or over-range |
| **0** | `BAD` | Device marks value invalid, or any other bad status |
| **4** | `BAD_CONFIG_ERROR` | Address does not exist on the device, type mismatch |
| **12** | `BAD_DEVICE_FAILURE` | Device reports an internal error for this value (e.g. Modbus exception 4) |
| **24** | `BAD_COMM_FAILURE` | No communication with the device |
| **28** | `BAD_OUT_OF_SERVICE` | Point disabled at the device |

If several conditions apply, the **lowest** code wins (Bad before Uncertain before Good). Per-protocol mapping is in section 15.

## 8a. Data type conversion

| Platform `data_type` | JSON | Rules |
|---|---|---|
| `bool` | `true`/`false` | Single points, coils, binary inputs |
| `int` | integer | Range −2^53+1 … 2^53−1; larger values become `float` with a warning at config validation |
| `float` | number | NaN and ±Infinity are not valid JSON: publish `v: null`, `q: 0`, `f: ["NAN"]` |
| `string` | string | Max 1024 characters, trimmed of trailing NUL bytes |
| `enum` | integer | Double points and multi-state values. The meaning of each number is defined in the tag, not the connector |

## 9. Status (heartbeat)

### 9.1 Heartbeat message

Published retained to `status` every 10 s and immediately on every state change.

```json
{
  "spec": "1.0",
  "src": "modbus-mcc-01",
  "kind": "connector",
  "type": "modbus",
  "version": "1.0.0",
  "boot": "6c1e3b9e-1f7e-4a8e-9a33-3f1c2d4b5a60",
  "state": "degraded",
  "since": "2026-11-03T17:55:02.118Z",
  "ts": "2026-11-03T18:02:20.000Z",
  "uptime_s": 3021,
  "config_revision": 7,
  "devices": [
    { "id": "meter-03", "state": "connected", "last_ok": "2026-11-03T18:02:19.870Z" },
    { "id": "meter-04", "state": "unreachable", "last_ok": "2026-11-03T17:54:58.004Z",
      "error": { "code": "CONN_TIMEOUT", "message": "No response from unit 4 within 3000 ms" } }
  ],
  "stats": { "points": 120, "values_total": 98213, "values_per_s": 24.6,
             "batches_total": 3001, "dropped_total": 0, "scan_overruns_total": 0 },
  "last_error": { "code": "CONN_TIMEOUT", "message": "No response from unit 4 within 3000 ms",
                  "ts": "2026-11-03T17:55:02.118Z" }
}
```

`devices[].state` is one of `connecting`, `connected`, `unreachable`, `disabled`.

### 9.2 Last Will (offline) message

Set at MQTT connect; sent by the broker if the connector dies:

```json
{ "spec": "1.0", "src": "modbus-mcc-01", "kind": "connector", "boot": "6c1e3b9e-1f7e-4a8e-9a33-3f1c2d4b5a60", "state": "offline" }
```

The platform treats a heartbeat older than 35 s as `offline` as well.

## 10. Events

Connectors publish operational events to the `event` topic (schema `event.schema.json`). Process values are **never** events: a breaker changing state is a value with a timestamp, not an event. (Analytics events from the video pipeline use the same schema with `ppe.*`, `zone.*`, `fire.*` types.)

| `type` | Severity | When |
|---|---|---|
| `conn.connected` | info | A device connection is established |
| `conn.lost` | medium | A device connection is lost |
| `conn.auth_failed` | high | Device or TLS authentication failed |
| `conn.failover` | medium | The connector uses a redundant connection because the first one failed (e.g. the second IEC 104 host) |
| `config.applied` | info | A configuration revision is applied (`attrs.revision`) |
| `config.rejected` | medium | A configuration was rejected (`attrs.revision`, `attrs.errors`) |
| `device.restart` | low | The device reports it restarted (e.g. DNP3 IIN1.7) |
| `device.time_invalid` | low | Device timestamps marked invalid; connector falls back to `rx` |
| `device.events_lost` | medium | The device reports its event buffer overflowed, so some changes were lost (e.g. DNP3 IIN2.3) |
| `scan.overrun` | low | A poll cycle took longer than its scan period (max one event per minute) |
| `guard.blocked` | critical | The read-only guard blocked an outgoing write (section 12). Must never happen in production |

## 11. Admin requests

The platform sends requests to `admin/{id}/req`; the connector answers on `admin/{id}/res`, matching `request_id`.

```json
{ "spec": "1.0", "request_id": "1f0c2a8e-8a7b-4c2e-b0f4-0f7c7f5d2e11", "op": "browse",
  "args": { "path": "F21LD0/MMXU1", "depth": 1, "max_items": 500 },
  "timeout_ms": 15000, "requested_by": "eng.ahmed", "ts": "2026-11-03T18:10:00.000Z" }
```

```json
{ "spec": "1.0", "request_id": "1f0c2a8e-8a7b-4c2e-b0f4-0f7c7f5d2e11", "src": "iec61850-relay-f21",
  "ok": true, "ts": "2026-11-03T18:10:01.420Z", "done": true,
  "result": { "items": [ { "path": "F21LD0/MMXU1.A", "name": "A", "kind": "object",
                           "has_children": true } ] } }
```

### 11.1 Operations

| `op` | Args | Result | Required |
|---|---|---|---|
| `ping` | none | `{ "version", "state" }` | MUST |
| `get_diagnostics` | none | Free-form object: connection details, counters, last errors per device | MUST |
| `test_connection` | `{ "config"?: <config document> }` | `{ "devices": [ { "id", "ok", "latency_ms", "error"? , "info"? } ] }`. If `config` is given, test **that** configuration on a separate connection without applying it | MUST |
| `browse` | `{ "path"?, "depth"? (default 1, max 3), "max_items"? (default 500), "cursor"? , "listen_s"?, "dbc"? (CAN only, 15.37), "config"? }` — with `config`, browse using **that** configuration on a separate connection (the edge agent uses this before a source is saved) | `{ "items": [ { "path", "name", "kind": "folder"\|"object"\|"variable", "has_children", "data_type"?, "address"? } ] }` where `address` is ready to paste into a point | MUST if `capabilities.browse` |
| `read_now` | `{ "tag_ids"?: [...], "addresses"?: [ {address, data_type} ] }` (max 100) | `{ "values": [ { "t"?, "address"?, "v", "q", "ts" } ] }` | MUST if `capabilities.read_now` |
| `reload_config` | none | `{ "revision" }` — re-reads the retained configuration | MUST |
| `write` | `control/control-request.schema.json`: `{ "command_id", "tag_id", "value", "reason", "expires" }` | `{ "tag_id", "value", "readback", "steps", "command_id" }` | Control images only (12a); a read-only image answers `OP_UNSUPPORTED` |

Rules:

1. The connector **MUST** answer every request, before `timeout_ms`, with `ok: false` and `error.code = "TIMEOUT"` if it cannot finish in time, or `OP_UNSUPPORTED` for an unknown or unsupported `op`.
2. At most **2** admin operations run at the same time; extra requests are answered with `DEVICE_BUSY`.
3. Admin operations **MUST NOT** delay acquisition by more than one scan period. Browsing large devices must be paced.
4. Results larger than 256 KiB **MUST** be split: each part has `done: false` and a `cursor`; the last part has `done: true`. The platform sends a new `browse` with that `cursor` to continue.
5. Admin operations are subject to the read-only guard exactly like acquisition. No admin operation writes to a device, except `write` in a control image (12a).
6. `requested_by` **MUST** be written to the connector log at `info` level for audit.

## 12. Read-only guard (normative)

A read-only image never changes anything on a field device. Every connector image built from `connectors/{type}/Dockerfile` is a read-only image, and this section applies to it in full. Control images (12a) are separate images, with their own packages, that only the `modbus`, `opcua`, `iec104` and `dnp3` connectors have.

1. Every connector **MUST** implement a **guard** at the lowest layer that sends requests to devices. The guard holds an **allow-list** of request types (section 15, "Allowed requests" per protocol). Every outgoing request is checked; anything not on the list is **not sent**, the call fails with `OP_FORBIDDEN`, and the connector publishes event `guard.blocked`.
2. Write, control, command, set-point, file-transfer, parameter, time-set and reboot services **MUST NOT** be implemented at all in a read-only image or the packages it copies, even behind a flag. (The control services of 12a live in packages that only control images copy.) (The `file` profile, 15.13, reads files that other systems export to a folder or file server; it is not a device file service and it can only list and read. The `sql` and `rest` profiles likewise only read: 15.11, 15.12.)
3. Library features that send writes automatically (for example DNP3 time synchronisation, IEC 104 clock sync, OPC UA "write on reconnect") **MUST** be switched off explicitly in code, with a comment pointing to this section.
4. The only writes allowed are the **reporting-setup** writes listed per protocol (IEC 61850 report control block attributes, DNP3 enable-unsolicited and IIN restart-bit clear). They change how the device reports, never a process value or setting.
5. The conformance kit runs each connector against a simulator that records every request; any request outside the allow-list fails the build.
6. **Protocol acknowledgements (draft.8).** Receivers of pushed data (`hl7`, `astm`) **MUST** answer what the device sends with the acknowledgement its protocol requires — the HL7 ACK (MSA AA / AE), the ASTM E1381 ACK / NAK — and nothing else. An acknowledgement confirms receipt; it changes nothing on the device. They **MUST NOT** send queries, orders, results or any other message, **MUST NOT** answer host queries (an analyzer's Q record stays unanswered) and **MUST NOT** bid for the line (no ENQ). **Teltonika (draft.15)**: `teltonika` (15.40) answers a tracker's IMEI with 0x01 (configured) or 0x00 (refused) and each AVL packet with the number of records it received (4 bytes), as the protocol requires; it never sends Codec 12 commands. **AMQP (draft.12)**: `amqp` (15.27) acknowledges each message it has received (0-9-1 Basic.Ack, 1.0 disposition `accepted`), which removes it from the queue it was consumed from; it never rejects, requeues or publishes.
7. **Requests that a read needs (draft.13).** Some protocols cannot be read without a request that is not itself a read. They are allowed, each only in the form named here: `dlms` (15.28) sends the ACTION `reply_to_HLS_authentication` (class 15, 0.0.40.0.0.255, method 1) once per association when high-level security (HLS-GMAC) is configured — it proves the client's key and changes nothing in the meter — and no other ACTION or any SET. `mbus` (15.30) sends SND_NKE (link reset) and the secondary-address selection (SND_UD, CI 0x52, to address 253), which only choose which meter answers the next REQ_UD2; never an application reset, data write, baud rate or address change. `wmbus` (15.31) sets the link mode of its own receiver (an IMST or Amber stick), which is not a field device, and transmits nothing to meters. **Draft.14**: `hart` (15.32) opens and keeps its HART-IP session (Session Initiate, Keep Alive, Session Close: message types of the HART-IP header, not HART commands) and wraps read commands in command 77 to reach a sub-device behind an I/O system — command 77 carries only the read commands of 15.32, never another 77. **Draft.15**: `can` (15.37) MAY send the J1939 request (PGN 59904) for parameters that are only sent on request (`request_pgns`), after claiming its own address once (PGN 60928, NAME of an off-board diagnostic tool), and CANopen SDO upload requests (initiate 0x40, segment 0x60 / 0x70) to read object-dictionary entries; never NMT, SYNC, SDO download, RPDOs, J1939 commands or DM requests that clear codes (DM3, DM11). It opens the bus listen-only (SLCAN 'L') when it needs neither. `nmea2000` (15.38) MAY, only when `allow_requests` is set and only in browse, claim an address and send the ISO request for address claims (60928) and product information (126996); it MAY set an Actisense gateway to pass every PGN (operating mode, command 0xA1), which configures the connector's own gateway and nothing on the network. `wits0` (15.33) MAY send the empty WITS block (`&&` `!!`) as a heartbeat every `heartbeat_s` seconds when the EDR needs one to keep the feed going; it carries no item and nothing else is ever sent.
8. **Forwarding proxies (draft.16).** `ocpp` (15.41) stands between EV chargers and their central system (CSMS) and is read-only by construction: for each charger it opens the same WebSocket to the CSMS that the charger asked for (charge point id, offered subprotocols, the charger's own `Authorization` header) and forwards every frame unchanged in both directions; it reads them on the way. It **MUST NOT** build, change, delay beyond forwarding, drop or answer any OCPP message itself: every decision (accepting a charger, an ID tag or a transaction, remote commands, charging profiles) stays with the CSMS, and the CSMS's own requests reach the charger unchanged. When the CSMS cannot be reached, the charger's WebSocket upgrade is refused (HTTP 502; 401 when the CSMS refused its credentials) and the charger keeps its data and retries, exactly as when its CSMS is down. ID tags and tokens are personal data: they **MUST NOT** be published, logged or put in events (14a applies). Guard names: `UPSTREAM_CONNECT`, `FORWARD`.
9. **Subscribe messages (draft.17).** Some push APIs send nothing until the client says what it wants. `websocket` (15.44) **MAY** send the `subscribe` messages of its configuration — fixed text, with only `${token}`, `${api_key}` or `${password}` filled in from its secrets — once after each connection, plus WebSocket control frames (ping, pong, close). It **MUST NOT** build any other message, answer a message it receives, or change its subscribe messages at run time. Guard names: `CONNECT`, `SUBSCRIBE`, `PING`.
10. **gRPC read methods (draft.17).** A gRPC method's effect cannot be known from the protocol, so `grpc` (15.45) decides by name and shape: in `generic` mode it calls a method only when the method name starts with a read verb — `Get`, `List`, `Read`, `Query`, `Search`, `Watch`, `Subscribe`, `Stream`, `Fetch`, `Describe`, `Lookup`, `Find`, `Count`, `Check`, `Monitor` (followed by an upper-case letter, a digit, `_` or nothing) — **and** the server's own descriptor (server reflection) says it is unary or server-streaming. Anything else (`SetSetpoint`, `UpdateConfig`, `Reset`, client-streaming and bidirectional methods even with a read name) is refused by configuration validation or, when only reflection shows it, before a request is sent (`OP_FORBIDDEN`, event `grpc.method_refused`, points 4 `METHOD_REFUSED`). Read-named methods that write anyway are the service owner's error; sites **SHOULD** give the connector credentials that the service only lets read. In `gnmi` mode only `Capabilities`, `Get` and `Subscribe` exist in the connector; `Set` is not implemented. Guard names: `REFLECTION`, `GNMI_CAPABILITIES`, `GNMI_GET`, `GNMI_SUBSCRIBE`, `READ_METHOD`.
11. **HTTP read services (draft.18).** `mtconnect` (15.46) sends only HTTP `GET` requests for `probe`, `current` and `sample` (`/{device}/probe`, `/current`, `/sample?from=…`); it never sends `PUT` or `POST` (the agent's own HTTP PUT input, MTConnect 1.x `/{device}?…`, is refused by the guard). To an SHDR adapter it sends only the heartbeat request `* PING` (and nothing in reply to what the adapter sends). `iolink` (15.47) on the IO-Link JSON REST API sends only `GET` (identification, port status, process data in, `parameters/{index}/subindices/{subindex}/value` reads); on ifm IoT Core, whose services are all `POST`, it sends only the read services `getdata`, `getdatamulti`, `gettree` and `iolreadacyclic` — never `setdata`, `iolwriteacyclic`, `datachanged` subscriptions (they make the master push to a URL) or any `/processdataout` write. Guard names: `PROBE`, `CURRENT`, `SAMPLE`, `CONNECT`, `PING` (MTConnect); `GET`, `GETDATA`, `GETDATAMULTI`, `GETTREE`, `IOLREADACYCLIC` (IO-Link).
12. **Feeds and passive receivers (draft.19).** `datex2` (15.48) sends only HTTP `GET` (with conditional `If-None-Match` / `If-Modified-Since`); it never sends a SOAP push, subscription or feedback message. `transit` (15.49) sends HTTP `GET` and, for SIRI request/response servers, a SIRI `ServiceRequest` (VM, ET, SM or SX) — never a `SubscriptionRequest`, `TerminateSubscriptionRequest`, `CheckStatusRequest` answer or data-ready acknowledgement. `surveillance` (15.50) is receive-only: it opens a TCP connection to a receiver's output port and reads, or listens for ASTERIX datagrams; it writes nothing to the connection, sends no datagram and never transmits on 1030 / 1090 MHz. Guard names: `GET` (DATEX II); `GET`, `SIRI_REQUEST` (transit); `CONNECT`, `LISTEN` (surveillance).
13. **Scraping (draft.20).** `prometheus` (15.53) sends only HTTP `GET` to the configured metrics URLs. Guard name: `GET`.
14. **Redfish (draft.20).** `redfish` (15.51) sends HTTP `GET` only, except the authentication Redfish defines: one `POST` to the SessionService's `Sessions` collection to log in and one `DELETE` of that same session (its `Location`) to log out. No other resource is created, patched or deleted and no action (`#….Reset`, `#LogService.ClearLog` …) is ever invoked. Guard names: `GET`, `SESSION_LOGIN`, `SESSION_LOGOUT`.
15. **IPMI (draft.20).** `ipmi` (15.52) sends only these commands: Get Channel Authentication Capabilities; the RMCP+ Open Session request and RAKP 1 / 3; Set Session Privilege Level (to the configured `user` or `operator`, never higher); Close Session; Get Device ID; Get SDR Repository Info, Reserve SDR Repository, Get SDR; Get Sensor Reading; Get Chassis Status; Get SEL Info, Get SEL Entry; DCMI Get Power Reading. Never Chassis Control or Identify, any Set command, Clear SEL, Cold / Warm Reset, firmware, FRU write, SOL or OEM commands. Guard names: `GET_CHANNEL_AUTH_CAPABILITIES`, `OPEN_SESSION`, `RAKP`, `SET_SESSION_PRIVILEGE`, `CLOSE_SESSION`, `GET_DEVICE_ID`, `GET_SDR_REPOSITORY_INFO`, `RESERVE_SDR_REPOSITORY`, `GET_SDR`, `GET_SENSOR_READING`, `GET_CHASSIS_STATUS`, `GET_SEL_INFO`, `GET_SEL_ENTRY`, `GET_POWER_READING`.
16. **NETCONF (draft.20).** `netconf` (15.54) sends the hello and only the RPCs `get`, `get-config` (source `running`), `get-schema`, `create-subscription` (RFC 5277) and `close-session` — never `edit-config`, `copy-config`, `delete-config`, `lock` / `unlock`, `commit`, `discard-changes`, `validate`, `kill-session`, `<action>` or any vendor RPC. Guard names: `CONNECT`, `HELLO`, `get`, `get-config`, `get-schema`, `create-subscription`, `close-session`.
17. **SRT (draft.21).** `srt` (15.55) is an SRT receiver: it sends the handshake (caller or listener, with the key material request or response when a passphrase is set), ACK, NAK, keepalive and shutdown control packets — never a data packet, and never ACKACK (that is the sender's). Guard names: `HANDSHAKE`, `LISTEN`, `ACK`, `NAK`, `KEEPALIVE`, `SHUTDOWN`.
18. **GigE Vision (draft.21).** `gigevision` (15.56) uses monitor access only: GVCP `DISCOVERY`, `READREG` and `READMEM`, and listening to the stream. It never sends `WRITEREG` or `WRITEMEM` — so it never takes control privilege (the CCP register) or exclusive access, changes a feature, starts or stops acquisition — and never sends `PACKETRESEND`, `ACTION` or event acknowledgements. Guard names: `DISCOVERY`, `READREG`, `READMEM`, `LISTEN`.
19. **DICOM (draft.21).** `dicom` (15.57) as SCU opens associations and sends only C-ECHO and C-FIND (with C-CANCEL to stop a long result), then A-RELEASE (or A-ABORT) — never C-STORE, C-MOVE, C-GET or any N-service (N-CREATE, N-SET, N-ACTION …). As storage receiver it accepts associations from allowed callers and answers C-ECHO and C-STORE with a response (the object is counted from its header and discarded); any other request gets "unrecognised operation". Guard names: `ASSOCIATE`, `C-ECHO`, `C-FIND`, `C-CANCEL`, `RELEASE`, `ABORT`, `LISTEN`, `ASSOCIATE_AC`, `C-ECHO-RSP`, `C-STORE-RSP`, `DIMSE-RSP`.
20. **WebRTC (draft.21).** `webrtc` (15.58) sends one HTTP `POST` of its SDP offer to the WHEP endpoint and one `DELETE` of the session URL that answer gave (no `PATCH`, no other resource). On the media path it sends only STUN binding requests and answers (ICE checks and consent freshness) and its DTLS handshake (as client, or as server when the answer says `a=setup:active`; close_notify) — no RTP and no RTCP, not even receiver reports, NACK or PLI. Guard names: `POST_OFFER`, `DELETE_SESSION`, `STUN_BINDING`, `STUN_RESPONSE`, `CLIENT_HELLO`, `CLIENT_KEY_EXCHANGE`, `SERVER_HELLO`, `ALERT`.
21. **LoRaWAN (draft.22).** `lorawan` (15.59) towards a network server is an MQTT subscriber: `CONNECT`, `SUBSCRIBE`, `UNSUBSCRIBE`, `PINGREQ`, the QoS acknowledgements and `DISCONNECT` — never `PUBLISH`, so never a downlink, a device-queue item or a command to the network server. As a packet-forwarder endpoint it answers `PUSH_DATA` with `PUSH_ACK` and `PULL_DATA` with `PULL_ACK` only — never `PULL_RESP` (that is a downlink to transmit) — and never sends a MAC command. Guard names: `CONNECT`, `SUBSCRIBE`, `UNSUBSCRIBE`, `PINGREQ`, `PUBACK`, `PUBREC`, `PUBCOMP`, `DISCONNECT`, `LISTEN`, `PUSH_ACK`, `PULL_ACK`.
22. **Zigbee (draft.22).** `zigbee` (15.60) with Zigbee2MQTT subscribes to the bridge's topics and never publishes — no `<device>/set` or `/get`, no `bridge/request/*` (permit join, rename, remove, OTA, configure). With deCONZ it sends HTTP `GET` only (no `PUT`, `POST` or `DELETE`, so no state change, no permit join, no new API key) and reads the event WebSocket without sending on it. Guard names: the MQTT names of rule 21 without `LISTEN`, `GET`, `WS_CONNECT`.
23. **Bluetooth LE (draft.22).** `ble` (15.61) subscribes to its gateways' topics and never publishes (no gateway command, no scan or connection request); it never connects to, pairs with or writes a GATT characteristic of a device. Guard names: `CONNECT`, `SUBSCRIBE`, `UNSUBSCRIBE`, `PINGREQ`, `PUBACK`, `PUBREC`, `PUBCOMP`, `DISCONNECT`.
24. **Matter / Thread (draft.22).** `matter` (15.62) sends only the Matter Server commands `start_listening`, `get_nodes` and `get_node`, which return the controller's attribute cache — never `device_command`, `write_attribute`, `read_attribute` (a live read goes to the device), `subscribe_attribute`, commissioning (`commission_with_code`, `commission_on_network`, `open_commissioning_window`), `set_wifi_credentials`, `set_thread_dataset`, `set_acl_entry`, `interview_node`, `ping_node`, `update_node` or `remove_node`. To the OpenThread Border Router it sends HTTP `GET` only (no dataset, state or commissioner change). Guard names: `WS_CONNECT`, `start_listening`, `get_nodes`, `get_node`, `GET`.

## 12a. Control images (normative, draft.23)

Some sites need the platform to operate equipment: open a breaker, start a pump, change a set-point. This is done only by **control images**, never by changing a read-only image.

1. **Read-only images stay unchanged.** A control image is built from `connectors/{type}/Dockerfile.control`. It copies the read-only connector package unchanged, and adds:
   - the control SDK (`connectors/sdk-control/opcare_control`);
   - the protocol's control package (`connectors/{type}/{type}_control`);
   - `schemas-control/`;
   - `opcare/manifest.control.json`.

   No read-only Dockerfile copies any of these. `readonly-images.json` records, for every read-only image, its Dockerfile and every file it copies with its SHA-256, as they were before control images existed. `tools/readonly_manifest.py` compares the repository with it in CI, and any difference fails the build. Changing that record is a spec change.
2. **Control types.** Control images exist for `modbus` (15.1), `opcua` (15.2), `iec104` (15.5) and `dnp3` (15.6). A source keeps its type and its configuration schema. Whether its connector runs the control image is decided by its control document (rule 3): the edge agent starts the control image (`opcare/connector-{type}-control`) only while the source's control document is present and enabled, and the read-only image otherwise.
3. **Control document.** The platform publishes it, retained, on `opcare/v1/{s}/control/{id}` (`control/control-config.schema.json`): `{spec, revision, source_id, enabled, select_timeout_ms (10000), points: [{tag_id, mode: direct|sbo, min?, max?, values?, pulse_ms?, readback (true), command?, call?, label?}]}`.
   - A point not listed cannot be written.
   - An invalid document, an empty message or `enabled: false` refuses every write.
   - `command` gives the command address when it is not the point's own, per protocol (rule 7).
   - `call` names an OPC UA method.
4. **Write request.** The platform sends admin op `write` with `{command_id (UUID), tag_id, value, reason (3–500 characters), expires}`, and the person in `requested_by`. Before anything is sent to the device, the control runtime refuses the write when:
   - the control document is missing or disabled;
   - the request does not match its schema;
   - `expires` is past, or more than 120 s ahead;
   - `command_id` was received in the last hour;
   - the point is not listed, or is not a point of the source's configuration;
   - the value is of the wrong type, outside `min` / `max`, or not one of `values`.

   It sends one write at a time per source. The connector then refuses anything its protocol cannot do safely (rule 7), and only then talks to the device.
5. **Guard.** The control image's guard is the read allow-list of section 15 plus exactly the protocol's control requests (rule 7). Every other request, time synchronisation, freeze, restart and file service included, is still blocked with `OP_FORBIDDEN` and `guard.blocked`.
6. **Events and audit.** Every write produces one event, each carrying `command_id`, `value`, `reason` and `requested_by`; each write is also logged at `info`:
   - `control.executed` (`info`, also `readback` and `steps`);
   - `control.refused` (`medium`, refused before anything was sent, with `why`);
   - `control.failed` (`high`, the device refused or did not answer, with `code`).
7. **Control requests per protocol.**
   - **Modbus:**
     - FC5 (one coil) and FC15 (coils); FC6 (one holding register) and FC16 (holding registers);
     - the answer must echo the request (FC5 / FC6) or its start and quantity (FC15 / FC16);
     - input registers and discrete inputs are refused, and so is a bit inside a register (no read-modify-write);
     - `mode: sbo` is refused (Modbus has no select);
     - the engineering value goes back through the point's gain and offset, in its word and byte order;
     - guard names `FC5`, `FC6`, `FC15`, `FC16`.
   - **OPC UA:**
     - the Write service on the Value attribute, with the variable's current built-in type (read first); no timestamps are sent;
     - the Call service for a point with `call`, with the arguments as a list;
     - the encoder holds the Write and Call structures only while a control request is being sent;
     - guard names `Write`, `Call`.
   - **IEC 104:**
     - C_SC_NA_1, C_DC_NA_1, C_SE_NA_1, C_SE_NB_1 and C_SE_NC_1;
     - direct execute: activation, confirmation, termination;
     - select-before-operate: select (S/E = 1) and its positive confirmation, then execute;
     - a negative confirmation stops the command; an execute is never sent without a positive select;
     - `command`: `{ioa, ca?, type?, qu?}`, where the default type follows the monitored type;
     - guard names `{type}:SELECT`, `{type}:EXECUTE`, `{type}:DIRECT`.
   - **DNP3:**
     - SELECT (FC3) then OPERATE (FC4) with the next sequence number, back to back with no other request between them, or DIRECT_OPERATE (FC5);
     - objects: g12v1 (CROB: latch on / off, pulse with `pulse_ms`, trip / close with `command.trip_close`) and g41v1 / v2 / v3 (analog output), qualifier 0x28;
     - any status other than SUCCESS stops the command;
     - `command`: `{index, group: 12|41, variation?, trip_close?}`;
     - guard names `FC3`, `FC4`, `FC5`.
8. **Read-back.** When the point's `readback` is true (the default), the connector reads the point after the command with its ordinary read request and returns the value as `readback`.
9. **Conformance.** Each control image is tested against its simulator with writes accepted. The tests check:
   - that each command reaches the device and is read back;
   - that refusals send nothing;
   - that the device's own refusals are reported;
   - that the simulator records no request outside the read allow-list and the control requests;
   - that the read-only image, against the same device, still has no `write` op and its guard blocks the write requests.
10. **Who may write.** The platform decides who may send a write, and records it. Its command service (roadmap 5.2) enforces:
    - control grants per person and scope;
    - a reason for every command;
    - interlocks on live values (Good and fresh), on active alarms and on lock-out work orders;
    - a second person's approval for critical points;
    - the record of every command, and the audit log.

    The connector's own checks (rule 4) still apply to everything the platform sends.

## 13. Timing, retries and performance

| Item | Rule |
|---|---|
| Device reconnect | Exponential backoff: 1 s, 2 s, 4 s … max 60 s, ±20 % random jitter. Reset after 60 s connected |
| Request timeout | `acquisition.request_timeout_ms` (default 3000) |
| Poll scheduling | Points are grouped by `scan_ms` (scan classes). Each class runs on its own timer aligned to wall-clock multiples of `scan_ms` |
| Overrun | If a poll cycle takes longer than its period, the next cycle starts immediately after (no queue build-up), `stats.scan_overruns_total` increases, state becomes `degraded` after 3 consecutive overruns |
| Requests per device | Modbus: 1 outstanding request per device by default; others as the protocol allows |
| Start-up | Status `starting` within 2 s of process start; first values within `scan_ms` + 5 s of a valid configuration (device permitting) |
| Resource use | ≤ 256 MB RAM and ≤ 1 CPU core for 5,000 points at 1 s |

## 14. Logging and security

**Logging.** One JSON object per line on stdout:

```json
{"ts":"2026-11-03T18:02:11.250Z","level":"warn","src":"modbus-mcc-01","boot":"6c1e…","msg":"Device unreachable","code":"CONN_TIMEOUT","device":"meter-04"}
```

- Levels `debug`, `info`, `warn`, `error`. Default `info`.
- **MUST NOT** log secrets, passwords, private keys or full configuration documents. Log `revision` instead.
- **MUST NOT** log raw protocol frames at `info` or above.

**Security.**

- TLS certificate validation **MUST** be on by default. Turning it off needs `"insecure_skip_verify": true` in the configuration and logs a `warn` on every connect.
- Secrets are read from files at connect time and kept only in memory; they **MUST NOT** appear in status, events, admin responses or `/data`.
- The connector **MUST** connect only to the hosts in its configuration.

### 14.1 Error codes

Used in `last_error`, `devices[].error`, admin `error` and logs.

| Code | Meaning |
|---|---|
| `CFG_INVALID` | Configuration failed validation |
| `CFG_UNSUPPORTED_SPEC` | `spec` major version not supported |
| `SECRET_MISSING` | A `*_ref` secret file is missing or unreadable |
| `CONN_REFUSED` | TCP connection refused |
| `CONN_TIMEOUT` | No connection or no response in time |
| `CONN_CLOSED` | Peer closed the connection |
| `TLS_FAILED` | TLS handshake or certificate validation failed |
| `AUTH_FAILED` | Device rejected credentials |
| `ADDR_INVALID` | Address syntax wrong for this protocol |
| `POINT_NOT_FOUND` | Address does not exist on the device |
| `TYPE_MISMATCH` | Device data type does not fit `data_type`/encoding |
| `DEVICE_BUSY` | Device or connector too busy; retry later |
| `OP_UNSUPPORTED` | Admin operation not supported |
| `OP_FORBIDDEN` | Blocked by the read-only guard |
| `TIMEOUT` | Admin operation did not finish in `timeout_ms` |
| `PROTOCOL_ERROR` | Malformed or unexpected protocol data |
| `INTERNAL` | Bug in the connector |

## 14a. Patient privacy (normative, draft.8)

Clinical connectors (`hl7`, `astm`, `sdc`, `fhir`) receive patient identity next to the measurements. They apply one rule at the edge, before anything is published, set per source in `connection.privacy`:

| `mode` | What leaves the connector |
|---|---|
| `pseudonymize` (default) | Patient identifiers (MRN, practice / lab patient ID, FHIR subject reference) become `p-` + the first 16 hex digits of HMAC-SHA256(key, upper-case identifier). Names, birth dates, addresses and phone numbers are dropped. The key is the secret `key_ref`; without it a random key is generated once and kept in `/data`, so pseudonyms stay stable for that source. Sources that share `key_ref` give the same patient the same pseudonym. |
| `drop` | No patient field at all. |
| `keep` | Identifiers and names unchanged — only for systems cleared to hold patient data. |

1. Tag IDs and point addresses **MUST NOT** identify a patient: they name a bed (location), a device, an analyzer and a parameter or test.
2. Patient pseudonyms (or, in `keep` mode, identifiers) appear only in event `attrs` (`patient`, `patient_name`) and in browse results (`info.patient`).
3. Connectors **MUST NOT** request patient resources: `sdc` never reads context states (patient, location, ensemble…), `fhir` never reads Patient resources and refuses `_include`, `_revinclude` and `_has`.
4. Logs follow section 14: no patient field is logged in any mode.
5. **Imaging (draft.21).** `dicom` (15.57) has no `privacy` setting because it never publishes a patient field in any mode: it **MUST NOT** match on or ask for patient or person attributes in C-FIND (patient name, ID, birth date, sex, accession number, physician names), **MUST** drop any it receives (C-FIND answers, received object headers) before anything is kept, and publishes only counts and ages. Objects sent to its receiver are not written anywhere.

## 15. Protocol profiles

Each profile defines the `connection` object, the point `address` object, extra `acquisition` fields, data mapping, quality mapping, browse behaviour and the **allowed requests** for the guard. The JSON Schemas in `schemas/protocols/` are the exact definition.

### 15.1 Modbus TCP / RTU — type `modbus`

**connection**

| Field | Default | Notes |
|---|---|---|
| `transport` | — | `tcp` or `rtu` |
| `host`, `port` | —, 502 | TCP only |
| `serial` | — | RTU only: `{device, baud (9600), parity "N"\|"E"\|"O" ("E"), data_bits (8), stop_bits (1)}` |
| `devices` | — | `[{id, unit_id (0–247), name?}]` — at least one |
| `max_registers_per_read` | 100 | 1–125 (registers) |
| `max_bits_per_read` | 1000 | 1–2000 (coils/inputs) |
| `max_gap` | 10 | Gap of unused registers allowed when merging reads |
| `inter_request_delay_ms` | 0 (TCP), 20 (RTU) | Pause between requests |

**address**: `{device, table, address, encoding, word_order?, byte_order?, bit?, length?}`

- `table`: `coil` (FC 1), `discrete_input` (FC 2), `holding_register` (FC 3), `input_register` (FC 4).
- `address`: **0-based protocol address**. The GUI converts "Modicon" notation (e.g. 40001 → `holding_register` 0).
- `encoding`: `bool`, `int16`, `uint16`, `int32`, `uint32`, `int64`, `uint64`, `float32`, `float64`, `string` (needs `length` in registers), `bit` (needs `bit` 0–15 inside one register).
- `word_order`: `big` (default, high word first) or `little`. `byte_order`: `big` (default) or `little`.

**Acquisition**: poll only. The connector **MUST** merge points of the same device, table and scan class into as few reads as possible within `max_registers_per_read` and `max_gap`. If a merged read returns exception 1, 2, 3 or 4, the connector **MUST** split that block and read its points one by one from then on, so a missing or faulty address only affects its own point.

**Quality**: OK response → 192 · exception 1 (illegal function), 2 (illegal address) or 3 (illegal value) → 4 · exception 4 (device failure) → 12 · exceptions 5/6 (acknowledge/busy) → retry once, then 24 · timeout or link loss → 24 · gateway exceptions 10/11 → 24.

**Browse**: not supported (`capabilities.browse = false`); register maps are imported as CSV by the platform.

**Allowed requests**: function codes **1, 2, 3, 4** only. Everything else is forbidden, for example 5, 6, 15, 16, 22, 23 (writes), 8 (diagnostics, can reset counters) and 43 (encapsulated interface, not needed in the MVP).

### 15.2 OPC UA client — type `opcua`

**connection**

| Field | Default | Notes |
|---|---|---|
| `endpoint_url` | — | `opc.tcp://host:4840/path` |
| `security_policy` | `Basic256Sha256` | `None`, `Basic256Sha256`, `Aes128_Sha256_RsaOaep`, `Aes256_Sha256_RsaPss` |
| `security_mode` | `SignAndEncrypt` | `None`, `Sign`, `SignAndEncrypt` |
| `auth` | `anonymous` | `anonymous`, `username` (`username`, `password_ref`), `certificate` (`user_cert_ref`, `user_key_ref`) |
| `client_cert_ref`, `client_key_ref` | — | Application instance certificate (required unless policy `None`) |
| `trusted_server_thumbprints` | [] | SHA-1 thumbprints of accepted server certificates. Empty + policy not `None` → `TLS_FAILED` unless `insecure_skip_verify` |
| `session_timeout_ms` | 60000 | |

**address**: `{node_id}` in standard string form (`ns=2;s=Line1.Temp`, `ns=3;i=1001`, `nsu=urn:…;s=…`). Namespace URIs (`nsu=`) **SHOULD** be preferred because namespace indexes can change on server restart.

**acquisition** extras: `mode` `subscribe` (default) or `poll`; `publishing_interval_ms` (1000), `sampling_interval_ms` (−1 = same as publishing), `queue_size` (10), `max_items_per_subscription` (1000).

**Timestamps**: `ts` = SourceTimestamp; if absent, ServerTimestamp; if absent, `rx`.

**Quality**: StatusCode severity Good → 192 · Good_LocalOverride → 216 · Uncertain_LastUsableValue → 68 · Uncertain_SensorNotAccurate → 80 · Uncertain_EngineeringUnitsExceeded → 84 · other Uncertain → 64 · Bad_NodeIdUnknown / Bad_NodeIdInvalid / Bad_TypeMismatch → 4 · Bad_DeviceFailure → 12 · Bad_CommunicationError / Bad_NotConnected / Bad_ServerNotConnected / session lost → 24 · Bad_OutOfService → 28 · other Bad → 0.

**History back-fill (draft.17)**: a point with `address.history: true` is also read from the server's history (HistoryRead with ReadRawModifiedDetails, `isReadModified` false: raw values only) after every connection, so values the server historized while the connector was away are not lost: the first time the last `history_backfill_s` seconds (acquisition extra, 3600, at most 30 days), afterwards from the newest value already published (kept in `/data`, 2 rule 3) to now, at most `history_max_values` (1000) values per point, following continuation points and releasing them. They are published as records (7.2 rule 6) with their source time stamps; events `opcua.history_backfilled` (count) and `opcua.history_unavailable` (a node without history: Bad_HistoryOperationUnsupported, Bad_NotReadable …, once per node). Servers without HistoryRead simply give the event; live values are unaffected.

**Browse**: Browse service on `path` (a node id; empty = Objects folder `i=85`). Items return node class, browse name, display name, data type and `address: {node_id}` (with `nsu=`).

**Machines by companion specification (draft.18)**: browse `path` `profiles:` lists the profiles below; `profile:<name>` lists the objects of the server whose type is the profile's type or a subtype of it (found by following HasSubtype backwards from each object's type definition, so vendor subtypes are found too); `profile:<name>|<node_id>` lists that machine's key variables — the profile's fixed browse paths below the machine, each with its data type and a sample — as ordinary variables with `address: {node_id}`. Nothing is written or called; it only chooses which nodes are offered. Profiles (namespace URIs and paths as in the official NodeSet2 files):

| Profile | Specification | Machine type | Key values (browse paths) |
|---|---|---|---|
| `euromap77` | OPC 40077 / 40083 (EUROMAP 77 / 83, injection moulding) | `IMM_MES_InterfaceType` | MachineInformation (manufacturer, model, serial number), MachineStatus/MachineMode, MachineMESStatus (production status, standstill reason), Jobs/ActiveJob and Jobs/ActiveJobValues (job status, cycle, part, good / bad part counters, last and average cycle time) |
| `machine_tool` | OPC 40501-1 (umati machine tools) | `MachineToolType` | Identification, Monitoring/MachineTool (operation mode, power-on duration, feed override, warm-up), Stacklight, Production/ActiveProgram (name, state), Production/Statistics, MachineryItemState, MachineryOperationMode |
| `packml` | OPC 30050 (PackML, ISA-TR88.00.02) | `PackMLBaseObjectType` | Status (UnitModeCurrent, CurMachSpeed, MachSpeed, blocked, starved), BaseStateMachine/CurrentState, Admin (processed, defective and consumed counts, time since reset, design speed) |
| `weihenstephan` | OPC 40600 (Weihenstephan Standards) | `WSMachineType` | every variable below OperatingStates, OperatingModes, Programs, Counters, MeasuredValues, ComputedValues, Alarms, Warnings, BatchAndArticleTracing |
| `machinery` | OPC 40001-1 (Machinery) | any object in the `Machines` folder | Identification, MachineryItemState, MachineryOperationMode, OperationCounters |

Profiles are a browse aid, not a configuration: the saved points are plain `{node_id}` addresses and follow every rule above.

**Allowed requests**: GetEndpoints, FindServers, OpenSecureChannel, CloseSecureChannel, CreateSession, ActivateSession, CloseSession, Browse, BrowseNext, TranslateBrowsePathsToNodeIds, Read, HistoryRead (raw values, draft.17), RegisterNodes, UnregisterNodes, CreateSubscription, ModifySubscription, DeleteSubscriptions, SetPublishingMode, CreateMonitoredItems, ModifyMonitoredItems, DeleteMonitoredItems, Publish, Republish. **Forbidden**: Write, Call, HistoryUpdate, AddNodes, DeleteNodes, AddReferences, DeleteReferences, TransferSubscriptions to other sessions.

### 15.3 MQTT subscriber — type `mqtt`

For IoT devices that publish to a **client's** broker (not the Opcare local broker).

**connection**: `{broker_url (mqtt:// or mqtts://), client_id?, protocol_version "5"|"3.1.1", auth "anonymous"|"username"|"certificate", username?, password_ref?, client_cert_ref?, client_key_ref?, ca_cert_ref?, insecure_skip_verify?, keepalive_s (60), subscriptions: [{topic_filter, qos (0|1)}]}`. Default ports 1883 (`mqtt://`) and 8883 (`mqtts://`). The client id defaults to `opcare-{source_id}`; test and browse connections add `-test` / `-browse` so they never take over the running session. Sessions are clean (no persistent session on the broker).

**Devices**: one device, `broker`. When the broker connection is lost every point gets `q: 24` (rule 7.2.4); the connector reconnects with the backoff of section 13 and subscribes again.

**address** — one of:

- JSON/raw: `{topic, format: "json"|"raw", value_pointer?, timestamp_pointer?, timestamp_format?: "rfc3339"|"epoch_ms"|"epoch_s"}`. `value_pointer` and `timestamp_pointer` are RFC 6901 JSON Pointers (e.g. `/data/temp`). `raw` parses the payload as a number, `true`/`false` or text.
- Sparkplug B: `{format: "sparkplug_b", group_id, edge_node_id, device_id?, metric}`.

**Rules**: `topic` must match one of the configured `subscriptions` (an address `topic` may itself contain `+`/`#` to read the same field from many topics into one tag). A payload that cannot be parsed sets the point to `q: 0` with `f: ["PARSE_ERROR"]`. Sparkplug: NDEATH/DDEATH → all metrics of that node/device `q: 24` with `f: ["DEATH"]`; `is_null` → `v: null, q: 0`; metric timestamps (else the payload timestamp) used as `ts`; metrics sent only by alias are resolved with the aliases of the last NBIRTH/DBIRTH — before a birth has been seen they are skipped and counted in diagnostics; DataSet, Template and Bytes metrics → `q: 4`, `f: ["UNSUPPORTED_TYPE"]`.

**Browse**: subscribes to `path` (a topic filter, default the configured filters) for `listen_s` seconds (default 10, max 60) and returns topics seen with a sample payload (first 1 KiB) and, for Sparkplug, metric names and types.

**Allowed requests**: CONNECT, SUBSCRIBE, UNSUBSCRIBE, PINGREQ, PUBACK/PUBREC/PUBREL/PUBCOMP for received messages, DISCONNECT. **Forbidden**: any PUBLISH, including Sparkplug NCMD/DCMD (rebirth requests). If a Sparkplug node needs a rebirth, the connector waits for the next NBIRTH and marks metrics `q: 68` meanwhile.

### 15.4 IEC 61850 MMS client — type `iec61850`

**connection**: `{host, port (102), ied_name, timeout_ms (10000), tls?: {enabled, client_cert_ref, client_key_ref, ca_cert_ref}, acse_auth?: {password_ref}, scl_file_ref?}`. `scl_file_ref` (an ICD/CID file) lets the connector validate addresses offline.

**address**: `{object_ref, fc}` — `object_ref` is the full MMS reference `LD/LN.DO[.SDO].DA[.BDA]` (e.g. `F21LD0/MMXU1.A.phsA.cVal.mag.f`), `fc` the functional constraint (`MX`, `ST`, `CO` is **not** allowed, `SP`/`SG`/`SE` not allowed in MVP; allowed: `MX`, `ST`, `CF`, `DC`, `EX`).

**acquisition** extras:

- `reports`: `[{rcb_ref, buffered (true), trigger_options: ["dchg","qchg","dupd","integrity","gi"], integrity_period_ms?, buf_time_ms?, reserve (true)}]` — e.g. `F21LD0/LLN0.BR.brcb01`. Points delivered by a report do not need polling.
- `poll_unreported` (true): points not contained in any report dataset are polled with `scan_ms`.
- `gi_on_connect` (true): trigger general interrogation on each enabled report after connecting.

**Datasets**: the connector **MUST** use datasets already configured on the IED. It **MUST NOT** create, change or delete datasets.

**Quality** (from the IEC 61850 `q` attribute of the data object, or the report's quality): `validity` good & `test` false & `operatorBlocked` false & `source` process → 192 · `source` substituted → 216 · `validity` questionable, `test` true, or `operatorBlocked` true → 64 · detail `oldData` → 68 · detail `inaccurate` or `badReference` → 80 · detail `overflow` or `outOfRange` → 84 · detail `failure` → 12 · `validity` invalid → 0 · association lost → 24. Put set detail-bit names in `f`.

**Timestamps**: `ts` = the `t` attribute of the same data object; if its TimeQuality has `ClockFailure` or `ClockNotSynchronized`, use `rx` and add `f: ["CLOCK"]`.

**Browse**: `path` empty → logical devices (GetServerDirectory); `LD` → logical nodes; `LD/LN` → data objects; deeper → data attributes with FC and type. Items carry `address: {object_ref, fc}`.

**Wind turbines — IEC 61400-25 (draft.16)**: IEC 61400-25-4's MMS mapping is IEC 61850 MMS, so wind turbines and wind power plant controllers are read with this profile unchanged. Their logical nodes (IEC 61400-25-2: `WTUR`, `WROT`, `WTRM`, `WGEN`, `WCNV`, `WTRF`, `WNAC`, `WYAW`, `WTOW`, `WMET`, `WALM`, `WSLG`, `WREP`, `WAPC`, `WRPC`) and their extra common data classes are addressed like any other: an STV state as `…/WTUR1.TurSt.actSt` (`ST`, int), a CTE counter as `…/WTUR1.TotWh.actCtVal` (`ST`, int), an MV as `…/WNAC1.WdSpd.mag.f` (`MX`). Browse adds `info.class`, `info.description` and `info.standard` to logical nodes, `info.description` to known data objects and `info.meaning` to STV / CTE / TMS attributes. State code lists (`actSt`) are the manufacturer's and are published as numbers. The 61400-25-4 web-services, OPC XML-DA, IEC 104 and DNP3 mappings are read with `rest`, `opcda`, `iec104` and `dnp3`.

**Allowed requests**: Initiate, Conclude, Abort, GetNameList, GetVariableAccessAttributes, GetNamedVariableListAttributes, Read, InformationReport (receive), file services **not** allowed. **Allowed writes (reporting setup only)** to report control block attributes: `Resv`, `ResvTms`, `RptEna`, `GI`, `TrgOps`, `IntgPd`, `BufTm`, `OptFlds`, `EntryID` (for buffered-report resynchronisation). **Forbidden**: any other Write, all control services (Select, SelectWithValue, Operate, Cancel, TimeActivatedOperate), SetEditSG/ConfirmEditSG, SetActiveSG, dataset creation/deletion, `PurgeBuf`, file services, log services that modify.

### 15.5 IEC 60870-5-104 master — type `iec104`

**connection**: `{hosts: [{host, port (2404)}] (1–2; second = redundant link, used only if the first fails), common_addresses: [int] (1–65534), originator_address (0), k (12), w (8), t0_s (30), t1_s (15), t2_s (10), t3_s (20), tls?: {enabled, client_cert_ref, client_key_ref, ca_cert_ref}}`. Parameters as in IEC 60870-5-104 defaults.

**address**: `{ca, ioa, type?}` — `ca` common address, `ioa` information object address (1–16777215), optional expected ASDU `type` (e.g. `M_ME_NC_1`) for validation.

**acquisition** extras: `gi_on_connect` (true), `gi_period_s` (900; 0 = off), `counter_interrogation_period_s` (0 = off).

**Data mapping**

| ASDU types | `data_type` | Value |
|---|---|---|
| M_SP_NA_1, M_SP_TB_1 (single point) | `bool` | SPI |
| M_DP_NA_1, M_DP_TB_1 (double point) | `enum` | 0 = intermediate, 1 = off, 2 = on, 3 = indeterminate |
| M_ST_NA_1, M_ST_TB_1 (step position) | `int` | value −64…63, transient flag in `f: ["TRANSIENT"]` |
| M_BO_NA_1, M_BO_TB_1 (bitstring 32) | `int` | unsigned 32-bit |
| M_ME_NA_1, M_ME_TD_1, M_ME_ND_1 (normalised; ND has no quality) | `float` | −1.0 … +1−2⁻¹⁵ before scaling |
| M_ME_NB_1, M_ME_TE_1 (scaled) | `int` or `float` | signed 16-bit before scaling |
| M_ME_NC_1, M_ME_TF_1 (short float) | `float` | IEEE 754 |
| M_IT_NA_1, M_IT_TB_1 (integrated totals) | `int` | counter reading; sequence number in `f` |

**Timestamps**: types with CP56Time2a → `ts` from the time tag; if its IV (invalid) bit is set use `rx` and `f: ["CLOCK"]`. CP56Time2a carries no time zone: `connection.device_time_zone` (default `UTC`, IANA name) converts it to UTC.

**Quality** (QDS / SIQ / DIQ bits): none set → 192 · IV → 0 · NT → 68 · SB → 216 · BL → 64 · OV → 84. Counter CY/CA/IV flags: IV → 0, CA → 64. Link down or STARTDT not confirmed → 24. When several bits are set the first in the order IV, NT, OV, BL, SB decides. Flags: `INVALID`, `NOT_TOPICAL`, `OVERFLOW`, `BLOCKED`, `SUBSTITUTED`, `TRANSIENT` (step position), `ADJUSTED`, `CARRY`, `SEQ:n` (counters). ASDUs with the T (test) bit → at most 64 with flag `TEST`. A configured point that the general interrogation does not return → 4 with flag `NOT_IN_STATION` (`UNKNOWN_CA` when the station rejects its common address) until a value for it arrives; counters are only expected from counter interrogation. A point whose `type` names another family than the one received → 4 with `TYPE_MISMATCH`. End of initialisation (M_EI_NA_1, cause 4) → event `device.restart` and a new general interrogation.

**Browse** (draft.4): lists what the station returns to general and counter interrogation of each common address, grouped by type; `path` is empty, `CA` or `CA/FAMILY` (`SP`, `DP`, `ST`, `BO`, `NA`, `NB`, `NC`, `IT`). Large IOA lists can still be imported by the platform. `read_now` uses C_RD_NA_1 (read command); a negative answer (unknown IOA, read not supported) → quality 4, no answer within t1 → 24.

**Allowed requests** (guard names in brackets): U-frames STARTDT act (`STARTDT_ACT`), STOPDT act (`STOPDT_ACT`), TESTFR act/con (`TESTFR_ACT`, `TESTFR_CON`); S-frames (`S`); I-frames with type **C_IC_NA_1 (100)** general interrogation, **C_CI_NA_1 (101)** counter interrogation **with FRZ = 0 only** (read the counters; QCC FRZ 1–3 freeze and/or reset the counters in the device and are blocked as `C_CI_NA_1:FREEZE`), **C_RD_NA_1 (102)** read. With two `hosts`, the second is used only when the first does not answer (event `conn.failover`); a session always starts with the first. **Forbidden**: types 45–64 (all single/double/regulating/set-point/bitstring commands, with or without time tag), C_CS_NA_1 (103) clock sync, C_TS_NA_1 (104) test, C_RP_NA_1 (105) reset process, C_CD_NA_1 (106) delay acquisition, C_TS_TA_1 (107) test with time tag, P_ME_* / P_AC_NA_1 (110–113) parameters, F_* (120–127) file transfer.

### 15.6 DNP3 master over TCP — type `dnp3`

**connection**: `{host, port (20000), master_address (1), outstation_address (10), response_timeout_ms (5000), keep_alive_s (60), tls?: {enabled, client_cert_ref, client_key_ref, ca_cert_ref}}`.

**address**: `{group, index}` where `group` is `binary_input`, `double_bit_binary_input`, `analog_input`, `counter`, `frozen_counter`, `binary_output_status`, `analog_output_status`; `index` 0–65535.

**acquisition** extras: `integrity_on_connect` (true), `integrity_period_s` (3600), `class_polls: {class1_ms (5000), class2_ms (5000), class3_ms (5000)}` (0 = off), `unsolicited: true|false` (false).

**Data mapping**: binary → `bool`; double-bit → `enum` (0 intermediate, 1 off, 2 on, 3 indeterminate); analog → `float` (or `int` for 16/32-bit integer variations); counters → `int`; output status → as their input equivalents.

**Timestamps**: event objects with time (e.g. g2v2, g32v3) → `ts` from the object; otherwise `rx`. Time is UTC per IEEE 1815.

**Quality** (DNP3 flags): ONLINE only → 192 · not ONLINE → 0 · COMM_LOST → 24 · RESTART → 68 · LOCAL_FORCED or REMOTE_FORCED → 216 · OVER_RANGE or ROLLOVER → 84 · REFERENCE_ERR → 80 · CHATTER_FILTER → 64. Put flag names in `f`.

**Allowed requests** (function codes): **0** CONFIRM, **1** READ, **20** ENABLE_UNSOLICITED and **21** DISABLE_UNSOLICITED (reporting setup, only if `unsolicited` is configured), **2** WRITE **only** for clearing the IIN1.7 DEVICE_RESTART bit (g80v1 index 7, value 0). **Forbidden**: 3–6 (select/operate/direct operate), 7–12 (freeze), 13–14 (restart), 15–19 (initialise data, application control, save configuration), 22 (assign class), 23–24 (delay measurement / record time), 25–31 (file), any other WRITE (including time sync). With opendnp3: set time-sync mode to none and do not issue command sets.

**Link layer** (IEEE 1815 section 9; carries no process data): application fragments travel in primary UNCONFIRMED_USER_DATA frames (link FC 4). The master may also send primary REQUEST_LINK_STATUS (link FC 9, guard name `LINK_STATUS_REQUEST`) as the `keep_alive_s` check, and secondary LINK_STATUS (FC 11, `LINK_STATUS`) or ACK (FC 0, `LINK_ACK`) when the outstation asks for them. No other link frames (RESET_LINK_STATES, TEST_LINK, CONFIRMED_USER_DATA) are sent by the master.

### 15.7 IP camera (ONVIF / RTSP) — type `camera`

The camera connector registers cameras and watches their health. **It does not analyse video**; the video pipeline reads the stream URL from the camera's configuration.

**connection**: `{host, onvif_port (80), onvif: true|false, username?, password_ref?, profile_token?, rtsp_url?, rtsp_transport "tcp"|"udp" ("tcp"), tls?: {enabled, ca_cert_ref}}`. With `onvif: true`, the connector resolves the stream URL from `profile_token` (default: first profile with H.264/H.265); with `onvif: false`, `rtsp_url` is required.

**address**: `{metric}` one of `online` (`bool`), `fps` (`float`), `bitrate_kbps` (`float`), `resolution` (`string`, e.g. `1920x1080`), `codec` (`string`), `onvif_event` (with `topic`, e.g. `tns1:VideoSource/MotionAlarm`, as `bool`).

**acquisition** extras (draft.6): `stream_sample_s` (5, 1–60). Every `default_scan_ms` (60000 is usual) the connector plays the stream for `stream_sample_s` seconds over RTSP (RTP interleaved on the RTSP TCP connection), measures it and tears it down; it never records or decodes video. `fps` counts distinct RTP timestamps against the clock rate; `bitrate_kbps` counts RTP bytes; `resolution`, `codec` come from the H.264 / H.265 sequence parameter set (SDP or in-band), else from the ONVIF profile. `rtsp_transport: "udp"` is rejected by connector 1.0 (it would need extra UDP ports).

**Events** (draft.6): with ONVIF and at least one `onvif_event` point, the connector keeps one pull-point subscription (renewed at half its 60 s lifetime). Topics are compared without namespace prefixes. The value is the first data item reading true/false (`State`, `IsMotion`, `LogicalState`…), the time stamp the message's `UtcTime`; `Initialized` messages give the current state at subscription. A camera without an event service → event points 4 with `NO_EVENTS` and event `config.rejected`.

**Quality**: stream received → 192 · stream connect fails → device `unreachable`: `online` = `false` with 192, the other stream metrics 24 · no video frames in the sample → `fps` 24 with `NO_VIDEO` · ONVIF or RTSP auth error → every point 0 with `f: ["AUTH"]`.

**Browse**: `path` empty → WS-Discovery probe on the local network (multicast 239.255.255.250:3702, or the one `address` `host[:port]` given where multicast is blocked) for `listen_s` (default 5, at most 30) seconds, returns cameras found as folders `host:onvif_port` (name, manufacturer, model, location); `path` = `host[:port]` → the stream-health metrics (variables), its media profiles with resolution, codec, limits and stream URI (objects, information only), and its event topics from GetEventProperties (variables with `metric: onvif_event`).

**Allowed requests (ONVIF)**: GetSystemDateAndTime, GetCapabilities, GetServices, GetDeviceInformation, GetNetworkInterfaces, GetProfiles, GetStreamUri, GetSnapshotUri, GetVideoSources, GetEventProperties, CreatePullPointSubscription, PullMessages, Renew, Unsubscribe; WS-Discovery Probe; RTSP OPTIONS, DESCRIBE, SETUP, PLAY, TEARDOWN, GET_PARAMETER (keep-alive). **Forbidden**: every `Set*`, `Create*` other than the pull-point subscription, `Delete*`, PTZ operations (ContinuousMove, AbsoluteMove, GotoPreset, SetPreset…), SystemReboot, SetSystemFactoryDefault, firmware upgrade, relay outputs (SetRelayOutputState), RTSP ANNOUNCE/RECORD/SET_PARAMETER.

### 15.8 UDP datagram listener — type `udp`

For devices and applications that **push** values as UDP datagrams instead of being polled: GNSS/GPS receivers and marine instruments (NMEA 0183 over UDP), weather stations and environmental sensors (CSV or JSON telegrams), PLC send/receive telegrams (e.g. Siemens S7 `TSEND`/`TURCV`, Rockwell UDP messages, Beckhoff), vibration and condition-monitoring sensors, LiDAR/radar status, power-quality analysers and UPSs with UDP telemetry, and network devices sending **syslog** (RFC 5424 / RFC 3164 over UDP 514).

The connector **only listens**. It never sends a datagram.

**connection**

| Field | Default | Notes |
|---|---|---|
| `bind_host` | `0.0.0.0` | Local address to listen on (`::` for IPv6) |
| `bind_port` | — | UDP port to listen on, 1–65535. Use ≥ 1024 in containers (section 2 rule 4) |
| `senders` | — | `[{id, host, name?}]`, at least one. `host` is an IP address or CIDR network (`10.20.1.0/24`). Datagrams from any other address are dropped |
| `silence_timeout_s` | 60 | A sender silent this long is `unreachable`; its points get `q: 24` (rule 7.2.4). 0 = never |
| `max_datagram_bytes` | 8192 | 64–65507. Longer datagrams are dropped and counted |
| `text_encoding` | `utf-8` | `utf-8`, `ascii`, `latin-1` for text formats |
| `syslog` | — | `{min_severity}` — when present, datagrams that parse as syslog become events `syslog.message` (section 10) when their severity is at or above `min_severity` (`emergency` … `debug`, default `warning`) |

A sender is a **device** in the status message. It is `connected` while datagrams arrive from it.

**address**: `{device, format, ...}` — `device` is the sender `id`. A datagram may contain several lines (CR/LF); text formats evaluate each line in order. Optional `prefix`: the line (or, for `binary`, the datagram as hex in `prefix_hex`) must start with it, otherwise the point ignores it.

| `format` | Extra fields | Value taken from |
|---|---|---|
| `json` | `value_pointer` (required), `timestamp_pointer?`, `timestamp_format?` (`rfc3339`, `epoch_ms`, `epoch_s`), `match_pointer?` + `match_value?` | The JSON value at the RFC 6901 pointer. With `match_pointer`, only documents whose value there equals `match_value` (as text) are used — for streams that carry several sensors |
| `delimited` | `field` (0-based, required), `delimiter` (`,`) | That field of the line (CSV, semicolon, tab or space separated telegrams) |
| `nmea` | `sentence` (e.g. `RMC`, `GGA`, `MWV`, `XDR`; talker id ignored), `field` (1-based after the sentence id, required), `coordinate?` | That field. With `coordinate: true` the field is `ddmm.mmmm`/`dddmm.mmmm` and the next field the hemisphere: published as signed decimal degrees. A sentence whose checksum is wrong is ignored |
| `binary` | `offset` (bytes, required), `encoding` (`bool`, `bit`, `int8`, `uint8`, `int16`, `uint16`, `int32`, `uint32`, `int64`, `uint64`, `float32`, `float64`, `string`), `byte_order` (`big`), `bit?` (0–7, for `bit`), `length?` (bytes, for `string`) | The bytes at `offset` |
| `raw` | none | The whole line: a number, `true`/`false`, or text |
| `syslog` | `field` (`severity`, `facility`, `message`, `app_name`, `hostname`), `match?` (regular expression on the message) | That syslog field (severity 0 = emergency … 7 = debug) |

**Data mapping**: as section 8a; text fields convert to `float`/`int` when the point's `data_type` asks for a number.

**Timestamps**: `json` with `timestamp_pointer` → `ts` from the document; otherwise `rx`.

**Quality**: value parsed → 192 · a line or datagram that matches the point (prefix, sentence, match) but cannot be parsed, a missing field or pointer, or a datagram shorter than `offset` + width → `v: null, q: 0, f: ["PARSE_ERROR"]` · sender silent for `silence_timeout_s` → 24.

**Acquisition**: event-driven (`modes: ["subscribe"]`); `default_scan_ms` is ignored. Report-by-exception, deadband and integrity refresh apply as usual (section 7.2).

**test_connection**: listens on `bind_port` for `listen_s` (default 5, max 30 — taken from `request_timeout_ms` when larger) and reports, per sender, whether a datagram arrived. If the running source already listens on the same port, its live counters are used instead of a second socket. A port that cannot be bound → `CONN_REFUSED`.

**Browse**: listens for `listen_s` seconds (default 10, max 60; the running socket when the source runs) and returns one item per sending address with the datagram count, a sample (first 256 bytes, text or hex) and the detected format (`json`, `nmea`, `delimited`, `syslog`, `binary`). Children (depth 2) are the values found in the sample — JSON leaves, NMEA sentence fields, delimited fields — each with an `address` ready to paste into a point.

**Allowed requests**: **none**. The guard allow-list is empty: the connector receives only.

### 15.9 SNMP manager — type `snmp`

For IT and network equipment: switches, routers, firewalls, wireless controllers, servers (HOST-RESOURCES-MIB), storage, UPSs (UPS-MIB, RFC 1628), PDUs, environmental monitors, printers, and industrial Ethernet switches and gateways that expose SNMP. Typical points: interface status and traffic (IF-MIB), uptime, CPU and memory, temperatures, UPS battery charge, load and on-battery alarms.

**connection**

| Field | Default | Notes |
|---|---|---|
| `version` | `2c` | `1`, `2c` or `3` |
| `port` | 161 | Agent port, for every device unless the device sets its own |
| `community_ref` | — | Versions 1 and 2c: secret file holding the community string. The community is a password and **MUST NOT** be in the configuration |
| `v3` | — | Version 3 (RFC 3414 USM): `{username, security_level, auth_protocol, auth_password_ref, priv_protocol, priv_password_ref, context_name ("")}`. `security_level`: `noAuthNoPriv`, `authNoPriv`, `authPriv` (default). `auth_protocol`: `MD5`, `SHA`, `SHA-224`, `SHA-256` (default), `SHA-384`, `SHA-512` (RFC 7860). `priv_protocol`: `AES` (AES-128-CFB, RFC 3826). DES is not supported |
| `devices` | — | `[{id, host, port?, name?}]`, at least one. One agent per device; all share the credentials |
| `max_oids_per_request` | 20 | 1–100 variable bindings per Get |
| `max_repetitions` | 25 | 1–100, GetBulk size for browse |
| `retries` | 1 | 0–5 retries after a timeout (`acquisition.request_timeout_ms` per attempt) |
| `traps` | — | `{bind_host ("0.0.0.0"), bind_port, community_ref?}` — when present, receive SNMPv1/v2c traps and informs from the device hosts (section 2 rule 4). The trap community is `traps.community_ref`, else `community_ref` |

**address**: `{device, oid, transform?}` — `oid` is the numeric object identifier with its instance, e.g. `1.3.6.1.2.1.2.2.1.8.3` (ifOperStatus of interface 3). The GUI offers MIB templates and browsing so users do not type OIDs. `transform`: `none` (default) or `rate` — for `Counter32`/`Counter64`: published value is the increase per second between two polls (wrap-aware; nothing is published after the first poll or after a counter discontinuity, i.e. the agent restarted).

**Data mapping**: `INTEGER`, `Counter32`, `Gauge32`, `TimeTicks` (hundredths of a second — use scaling 0.01 for seconds), `Counter64`, `Unsigned32` → `int` (`float` with scaling or `rate`); `OCTET STRING` → `string` (UTF-8 when printable, else hex `0a:1b:…`), `OBJECT IDENTIFIER` and `IpAddress` → `string`. For `data_type: bool` an `INTEGER` 1 is `true` and any other value `false` (TruthValue, ifOperStatus up/down). `enum` → the integer.

**Acquisition**: poll. Points of the same device and scan class are read with as few GetRequests as `max_oids_per_request` allows. A `tooBig` response halves the request; an SNMPv1 `noSuchName` or `badValue` error splits the request so that a missing OID only affects its own point (as Modbus, 15.1).

**Quality**: value → 192 · `noSuchObject`, `noSuchInstance`, `endOfMibView`, v1 `noSuchName`, or a type that does not fit `data_type` → 4 · `genErr` → 12 · no response after `retries` → 24 (device `unreachable`, `CONN_TIMEOUT`) · v3 report `usmStatsUnknownUserNames`, `usmStatsWrongDigests`, `usmStatsDecryptionErrors`, `usmStatsUnsupportedSecLevels` → 24 with device error `AUTH_FAILED` · `usmStatsNotInTimeWindows` → re-synchronise engine time once, then retry.

**Timestamps**: `rx`.

**Traps**: each accepted trap or inform becomes event `snmp.trap` (`device` = sending device, `attrs`: `trap_oid`, `uptime`, up to 20 `varbinds` as text). Severity `medium` for linkDown and authenticationFailure, `info` otherwise. v1 traps are converted to v2 trap OIDs (RFC 3584). A trap from an unknown address or with the wrong community is dropped and counted. SNMPv3 traps are not supported in spec 1.0.

**Browse**: `path` = `device-id` or `device-id/oid` (default subtree `1.3.6.1.2.1`, MIB-2). Walks with GetNext (v1) or GetBulk (v2c, v3), paced, at most `max_items`. When the subtree has more, the result carries `next_path` (`device-id/oid>last-oid`): browse again with that `path` to continue after the last OID. Items are variables with `name` (OID), `data_type` and a sample value in `info`, and `address: {device, oid}`.

**NTCIP devices (draft.19)**: traffic field devices (NTCIP 1201 global objects; 1202 actuated signal controllers; 1203 dynamic message signs; 1204 environmental sensor stations / road weather; 1209 transportation sensor systems) are SNMP agents (v1 and v2c with community names; v3 in NTCIP 1202 v04 devices) under `1.3.6.1.4.1.1206.4.2` (`devices`: `asc` 1, `dms` 3, `tss` 4, `ess` 5, `global` 6). The connector knows the names, units, scaling, enumerations and "error or missing value" codes of their common objects:

- a numeric value equal to the object's missing-value code (e.g. 1001 for ESS temperatures, 65535 for speeds and pressures, 210-255 for `detectorOccupancy`) → quality 0, flag `NOT_AVAILABLE`, no value;
- an enumerated object with `data_type` `string` → its label (`unitControlStatus` 2 → `systemControl`, `essSurfaceStatus` 12 → `dew`);
- `address.bit` (0-63): one bit of a bitmask object, as `bool` (`phaseStatusGroupGreens.1` bit 1 = phase 2 green; `shortErrorStatus` bit 4 = lamp error);
- `address.transform`: `multi` — a MULTI string (`dmsMessageMultiString`) as the text a driver reads: tags dropped, `[nl]` → ` / `, `[np]` → ` || `; `message_id` — a MessageIDCode (`dmsMsgTableSource`) as `<memory type> <number>`.

Scaling stays in the point (`scaling.gain`): browse proposes it (ESS temperatures ×0.1 °C, wind ×0.1 m/s, `detectorOccupancy` ×0.5 %, TSS speed ×0.1 km/h). **Browse** of a device lists a folder `ntcip:` first; `device/ntcip:` → the profiles and whether the device has them; `device/ntcip:<profile>` → the device's objects of that profile with names, units, scale and samples, and one `bool` item per bit for the phase, channel, overlap and detector status groups and the alarm bitmaps. Names and OIDs derive from the NTCIP standards ("Derived from NTCIP 1201, 1202, 1203, 1204 and 1209. Copyright by AASHTO / ITE / NEMA. Used by permission."); no MIB file is shipped.

**Allowed requests**: **GetRequest, GetNextRequest, GetBulkRequest**, and **Response only as the acknowledgement of a received InformRequest**. **Forbidden**: SetRequest (not implemented at all), sending traps or informs.

### 15.10 BACnet/IP client — type `bacnet`

For building automation and facilities (ASHRAE 135 / ISO 16484-5): HVAC controllers, air-handling units, VAV boxes, chillers, boilers, heat pumps, lighting and access panels, energy meters, and supervisory controllers (Siemens Desigo PXC, Johnson Controls Metasys, Honeywell, Schneider EcoStruxure Building, Trane, Carrier, Distech, Delta Controls, Tridium Niagara ...). Devices on BACnet MS/TP or other networks are reached through a BACnet router by network number and MAC address.

**connection**

| Field | Default | Notes |
|---|---|---|
| `devices` | — | `[{id, host, port (47808), device_instance?, network?, mac?, name?}]`, 1–500. `device_instance` 0–4194302; when absent the connector learns it by reading the device object with the wildcard instance 4194303. `network` (1–65534) and `mac` (hex, 1–7 octets, e.g. `"0c"` for MS/TP station 12) address a device behind the BACnet router at `host:port` |
| `local_port` | 0 | UDP port the connector sends from and receives answers on. 0 = any free port. 47808 only for devices that answer to 47808 regardless of the request's port (section 2 rule 4 exception) |
| `apdu_timeout_ms` | 3000 | 100–60000, per attempt |
| `retries` | 2 | 0–5 |
| `max_properties_per_request` | 50 | 1–200 property references per ReadPropertyMultiple |

**address**: `{device, object_type, instance, property ("present-value"), index?}`. `object_type` is the ASHRAE 135 name (`analog-input`, `analog-output`, `analog-value`, `binary-input`, `binary-output`, `binary-value`, `multi-state-input`, `multi-state-output`, `multi-state-value`, `accumulator`, `pulse-converter`, `integer-value`, `positive-integer-value`, `large-analog-value`, `characterstring-value`, `loop`, `device`); `property` is the property name (e.g. `present-value`, `units`, `object-name`) or its number; `index` is an array index.

**acquisition** extras: `cov` (false) — subscribe to change-of-value notifications for the objects of present-value points (analog, binary, multi-state and the value objects), `cov_lifetime_s` (300, 60–86400; renewed at 2/3 of the lifetime), `cov_confirmed` (false: unconfirmed notifications), `read_status_flags` (true). Points not covered by COV (other properties, objects whose device rejects the subscription) are polled every `default_scan_ms` with ReadPropertyMultiple, or ReadProperty for devices that reject it.

**Data mapping**: REAL, Double → `float`; Unsigned, Signed → `int` (`float` allowed); Enumerated → `int` or `enum`; binary present-value (inactive 0 / active 1) and BOOLEAN → `bool`; multi-state present-value (1…n) → `int` or `enum`, `string` → the object's `state-text` (`active-text` / `inactive-text` for binary objects); CharacterString → `string`; other types → `string` (text form). A value that does not fit `data_type` → 4 `TYPE_MISMATCH`.

**Quality** (with `read_status_flags`, from the object's `status-flags`, read with present-value or carried by COV): none set → 192 · `fault` → 12, flag `FAULT` · `out-of-service` → 64, flag `OUT_OF_SERVICE` (the value no longer follows the field) · `overridden` → 216, flag `OVERRIDDEN` · `in-alarm` → flag `IN_ALARM` only. Error `unknown-object` → 4 `UNKNOWN_OBJECT` · `unknown-property` → 4 `UNKNOWN_PROPERTY` · `invalid-array-index` → 4 `INVALID_INDEX` · `read-access-denied` → 4 `ACCESS_DENIED` · other errors → 0 with flag `ERROR:<code>` (e.g. `ERROR:service-request-denied`) · no answer after `retries` → 24 (device `unreachable`).

**Timestamps**: `rx` (BACnet values carry no time).

**Browse**: `path` = `""` → the configured devices (`device-id`, with object-name, vendor and model); `device-id` → the device's `object-list` read element by element (no segmentation needed), as variables with `object-name`, type, `units`, `description` and a sample `present-value` in `info`, `address` and `data_type` ready to add; the result carries `next_path` when the list is longer than `max_items`.

**Allowed requests** (guard names): `ReadProperty`, `ReadPropertyMultiple`, `SubscribeCOV` (subscribe, renew and cancel: reporting setup, it changes no value), `SimpleACK` (only to acknowledge a received ConfirmedCOVNotification), `SegmentACK` (receiving segmented answers). **Forbidden**: WriteProperty, WritePropertyMultiple, SubscribeCOVProperty, ReinitializeDevice, DeviceCommunicationControl, TimeSynchronization, AcknowledgeAlarm, Create/DeleteObject, Add/RemoveListElement, AtomicWriteFile, ConfirmedPrivateTransfer, and BBMD registration (Register-Foreign-Device; spec 1.1).

### 15.11 SQL databases — type `sql`

For values kept in relational databases: historian and SCADA archive tables, MES and batch records, laboratory (LIMS) results, energy-management, ERP and maintenance (CMMS) tables. Engines: Microsoft SQL Server (2012 and later, Azure SQL), PostgreSQL (10 and later, TimescaleDB), MySQL (5.7, 8) / MariaDB (10.3 and later), Oracle (12c and later). Drivers **MUST** be free for commercial use (Opcare: pg8000, PyMySQL, python-tds, python-oracledb thin).

**connection**

| Field | Default | Notes |
|---|---|---|
| `engine` | — | `sqlserver`, `postgresql`, `mysql` (also MariaDB), `oracle` |
| `host`, `port` | engine port | 1433, 5432, 3306, 1521 |
| `database` | — | Database name; for Oracle the service name |
| `username`, `password_ref` | — | An account with **read rights only** (SQL Server `db_datareader` or `SELECT` grants; PostgreSQL / MySQL / Oracle `SELECT` grants on the needed tables or views) |
| `tls` | off | `{enabled, ca_cert_ref, insecure_skip_verify}` |
| `time_zone` | `UTC` | IANA zone of time stamps stored without a zone |
| `login_timeout_s`, `query_timeout_s` | 15, 30 | Login and per-statement limits (set in the session where the engine has one) |

**address**: `{query, column?, key?}` — `query` is a query `id`; `column` the result column (else the query's `value_column`); `key` the value of the query's `key_column` that selects the row. Column names match without regard to case.

**acquisition** extras: `queries[]` (1–100): `{id, sql, shape ("wide"), key_column?, value_column?, time_column?, quality_column?, scan_ms?, history_backfill_s (3600), max_rows (10000)}`.

- `wide`: one row — the first row, or the row whose `key_column` equals the point's `key`; each point reads a column.
- `narrow`: tag / value tables; `key_column` **MUST** be set and every point **MUST** have a `key`.
- `history`: the statement **MUST** contain `:since` (e.g. `WHERE ts > :since ORDER BY ts`) and `time_column` **MUST** be set. The connector binds `:since` to the newest time it published (kept in `/data`), or now minus `history_backfill_s` on the first run, and publishes **every** returned row in time order with its own time stamp. Points with a `key` take the rows whose `key_column` matches; points without a key take every row.

**Read-only check of the SQL text** (at validation **and** before every execution): after removing comments, string literals and quoted identifiers (with each engine's quoting rules), the text **MUST** be one statement starting with `SELECT` or `WITH`, and **MUST NOT** contain: `INSERT UPDATE DELETE MERGE UPSERT INTO OUTFILE DUMPFILE DROP ALTER CREATE TRUNCATE GRANT REVOKE EXEC EXECUTE CALL WAITFOR OPENROWSET OPENQUERY OPENDATASOURCE SHUTDOWN KILL`, row locks (`FOR UPDATE`, `FOR [NO KEY] UPDATE`, `FOR [KEY] SHARE`, `LOCK IN SHARE MODE`), names starting with `XP_ SP_ DBMS_ UTL_`, or side-effect functions (`nextval setval pg_sleep sleep benchmark load_file dblink lo_* pg_read_file pg_advisory_lock get_lock …`, the list in `sqlcheck.py` is normative). A refused query → configuration error at validation; at run time its points → 4 `QUERY_ERROR`.

**Execution**: PostgreSQL, MySQL / MariaDB and Oracle run every query inside a **read-only transaction** (`START TRANSACTION READ ONLY`, `SET TRANSACTION READ ONLY`), so even a function that writes fails; every engine **rolls back** after each query and the session never commits. Results are limited to `max_rows`.

**Data mapping**: numeric types → `float` / `int`; `bit`, `boolean`, 0/1 → `bool`; date / time types → `string` (ISO 8601 UTC); binary → `string` (hex); others → `string`. `time_column`: date / time types, ISO text or Unix seconds / milliseconds. `quality_column`: OPC codes (0–255) or the words `good`, `bad`, `uncertain`.

**Quality**: `NULL` → 0 `NULL` · no row for the key → 4 `NOT_FOUND` · no such column → 4 `NO_COLUMN` · value does not fit → 4 `TYPE_MISMATCH` · database error of one query → its points 4 `QUERY_ERROR` and event `config.rejected` (once per distinct error) · lost connection → 24, reconnect with back-off (at least 30 s after `AUTH_FAILED`).

**Browse**: `path` = `""` → schemas; `schema` → tables and views; `schema/table` → columns with type and a sample from the newest row; each column carries `address` and `data_type`, and the item's `query` is a ready `wide` query (`{id, sql, shape, time_column?}`) the GUI adds with it.

**Allowed requests** (guard names): `CONNECT`, `SESSION_READ_ONLY` (session settings: read-only characteristics, time-outs, time zone), `SELECT` (checked queries), `CATALOG` (version, tables, columns, sample rows), `ROLLBACK`. **Forbidden**: everything else — `COMMIT`, DML, DDL, procedures, bulk and file operations.

### 15.12 REST / HTTP APIs — type `rest`

For values offered by web APIs: vendor and cloud platforms, inverter, meter and charger portals, weather and energy-market feeds, building, fleet, laboratory and maintenance systems, and the REST interfaces of historians and gateways.

**connection**

| Field | Default | Notes |
|---|---|---|
| `base_url` | — | `http(s)://host[:port][/prefix]`, no query part |
| `auth` | `none` | `basic` (`username`, `password_ref`), `bearer` (`token_ref`), `api_key` (`api_key_name`, `api_key_in` header / query, `api_key_ref`), `oauth2` client credentials (`token_url`, `client_id`, `client_secret_ref`, `scope?`) |
| `headers` | — | Extra request headers (e.g. `Accept`, a tenant id); not secrets |
| `tls` | — | `{ca_cert_ref, client_cert_ref, client_key_ref, insecure_skip_verify}` for `https` |
| `bucket`, `region` | —, `us-east-1` | `s3`: the bucket and its region; `root` is then a key prefix (`exports/plant-1`) |
| `endpoint`, `path_style` | AWS | `s3`: an S3-compatible service (`https://minio.plant.local:9000`, Ceph, Wasabi, Cloudflare R2, Google Cloud Storage interoperability, Azure via a gateway); with an endpoint, path-style requests by default |
| `access_key_id`, `secret_access_key_ref`, `session_token_ref` | — | `s3`: requests are signed with AWS Signature Version 4 (Opcare's own code, no SDK); a key that can only list and read the prefix is enough. `tls.ca_cert_ref` for a private CA |
| `time_zone` | `UTC` | Zone of time stamps without one |
| `timeout_ms` | 10000 | Per request |

**address**: `{request, pointer, time_pointer?}` — `pointer` is an RFC 6901 JSON pointer into the answer, extended with `[key=value]` (or `[k1=v1,k2=v2]`) segments that pick the first array element whose members match, and negative indexes counted from the end. `time_pointer` points at the value's time stamp (ISO 8601, or Unix seconds / milliseconds).

**acquisition** extras: `requests[]` (1–100): `{id, path, query?, format ("json"), decimal ("."), scan_ms?}`. `format: "csv"` turns the answer into a list of rows keyed by the header line (delimiter detected), so pointers look like `/[tag=FIC101]/value`; `decimal: ","` reads decimal commas.

**Behaviour**: each request is fetched on its own scan; redirects are followed for GET only and never carry credentials to another host; answers over 16 MB are refused; OAuth tokens are cached until 30 s before `expires_in` and renewed once on a 401.

**Quality**: no value at the pointer → 4 `NOT_FOUND` · JSON `null` → 0 `NULL` · value does not fit → 4 `TYPE_MISMATCH` · HTTP 4xx (not 401/403) → 4 `HTTP_<code>` and event `config.rejected` · HTTP 5xx and 429 → 12 `HTTP_<code>` and event `device.error` · an answer that does not parse → 12 `PARSE_ERROR` · 401 / 403 → `AUTH_FAILED`, network errors (`CONN_REFUSED`, `CONN_TIMEOUT`, `TLS_FAILED`) → 24 (device `unreachable`).

**Browse**: `path` = `""` → the configured requests; a request id → every scalar of its answer with its pointer (array elements named by an `id`, `name`, `tag`, `key` or `code` member when that is unique), `address` and `data_type` ready to add. `address` = a path with an optional query (`/api/v1/alarms?limit=5`) fetches that path once and lists its values; each item carries the suggested `request` `{id, path, format, query?}`.

**Allowed requests** (guard names): `GET`, `HEAD`, `OAUTH_TOKEN` (the client-credentials POST to `token_url` only). **Forbidden**: POST, PUT, PATCH, DELETE and every other method to the API.

### 15.13 Files (CSV, JSON) — type `file`

For values exported to files: data loggers and weather stations, laboratory and quality exports, SCADA and historian reports, meter-reading files, PLC, robot and machine logs.

**connection**

| Field | Default | Notes |
|---|---|---|
| `kind` | `local` | `local` (a folder in the container: mount it **read-only**), `ftp`, `ftps` (explicit TLS, protected data channel), `sftp`, `s3` (object storage, draft.17) |
| `root` | — | Folder all patterns are relative to; a local path never leaves it |
| `host`, `port` | 21 / 22 | `ftp`, `ftps`, `sftp` |
| `username`, `password_ref`, `private_key_ref` | — | SFTP takes a password or an OpenSSH private key |
| `host_key_fingerprint` | — | SFTP: `SHA256:…` of the server key; a different key → `TLS_FAILED`. Without it the key is shown by `test_connection` |
| `tls` | — | `ftps`: `{ca_cert_ref, insecure_skip_verify}` |
| `time_zone` | `UTC` | Zone of time stamps without one |
| `timeout_ms` | 15000 | Per operation |

**address**: `{file, column?, key?, pointer?}` — `file` is a file entry `id`; CSV and JSON Lines points name a `column` (else the entry's `value_column`) and optionally a `key` of the entry's `key_column`; JSON points use a `pointer` (15.12).

**acquisition** extras: `files[]` (1–100): `{id, pattern, format ("csv"), mode ("latest"), delimiter (","), header (true), columns?, decimal ("."), encoding ("utf-8"), skip_rows (0), key_column?, value_column?, time_column?, time_format?, scan_ms?, max_file_mb (64)}`. `pattern` has wildcards (`*`, `?`, `[…]`) in the file name only (`lims/results_*.csv`); `..` is refused. `columns` names the columns of a file without a header line. `time_format` is a C `strptime` format; without it ISO 8601 and Unix times are read. For JSON files `time_column` is a pointer.

- `latest`: the newest matching file (by modification time, then name), read again when its name, size or time changes. Points read the last row, or the newest row whose `key_column` equals the point's `key`. Without `time_column` values carry the file's modification time.
- `new_rows` (CSV and JSON Lines, not UTF-16): only complete lines added since the last scan, in order, each with its own time stamp (else `rx`). A file shorter than its read position was replaced and is read from the start; new files are read from the start; the first run reads the newest file only. Read positions **MUST** be kept in `/data` so a restart neither repeats nor loses rows.

**Quality**: no matching file → 4 `NO_FILE` (event `config.rejected` once) · file over `max_file_mb` → 4 `FILE_TOO_LARGE` · no row for the key → 4 `NOT_FOUND` · no such column → 4 `NO_COLUMN` · empty cell or `null` → 0 `NULL` · value does not fit → 4 `TYPE_MISMATCH` · invalid JSON → 12 `PARSE_ERROR` · server lost → 24, reconnect with back-off.

**Browse**: `path` = `""` → the configured file entries; an entry id → the columns of its newest file (CSV, JSON Lines) with a sample from the last row, or every value of a JSON file with its pointer; `address` = a pattern → the matching files (newest first, with size and time), each carrying a suggested `file` entry `{id, pattern, format}`.

**Allowed requests** (guard names): `CONNECT`, `LIST`, `STAT`, `READ` (open for reading, resume from an offset). **Forbidden**: writing, appending, creating, renaming, moving or deleting files or folders, changing permissions or times (FTP `STOR STOU APPE DELE RNFR RNTO MKD RMD SITE MFMT`; SFTP write, remove, rename, mkdir, rmdir, setstat; S3 PUT, POST, DELETE, multipart uploads, copies, tagging, ACL and bucket configuration — `s3` sends only signed GET requests: ListObjectsV2 with continuation tokens for LIST and STAT, GetObject with a `Range` header for READ, draft.17). Connector images **MUST NOT** contain code for these operations.

### 15.14 HL7 v2 over MLLP — type `hl7`

For observations and alarms that clinical device gateways send as HL7 v2 (v2.3–v2.8): patient-monitor gateways (Philips IntelliBridge / PIC iX, GE CARESCAPE Gateway, Mindray eGateway, Dräger Infinity Gateway, Nihon Kohden), ventilator, infusion-pump and anaesthesia interfaces, and LIS / HIS result feeds. Messages: ORU^R01 (and R30–R32) observations — IHE PCD-01 *Communicate PCD Data* — and ORU^R40 alarms — IHE PCD-04 *Report Alert*. Other message types are acknowledged and counted, not processed.

**connection**

| Field | Default | Notes |
|---|---|---|
| `mode` | `listen` | `listen`: gateways connect and push (2 rule 4). `connect`: the connector connects to a gateway that pushes over that connection |
| `bind_host`, `bind_port`, `senders[]` | `0.0.0.0` | `listen`: `senders` `{id, host (address or network), name}` are the allowed peers and the devices of section 7 |
| `host`, `port` | — | `connect` |
| `tls` | off | MLLP over TLS. In `listen` the node's certificate is `client_cert_ref` / `client_key_ref`; with `ca_cert_ref` senders must present a certificate from that CA |
| `encoding` | `utf-8` | MSH-18 wins when present |
| `time_zone` | `UTC` | For HL7 times without an offset |
| `ack` | `original` | `original`: HL7 original-mode ACK per message (MSA-1 AA; AE when the content could not be processed; nothing for a message without a readable MSH). `none` for feeds that want no ACK |
| `silence_timeout_s` | 300 | A sender quiet this long is `unreachable` (its points 24); 0 = never |
| `max_message_kb` | 1024 | Larger frames are refused (event `device.error`) |
| `privacy` | pseudonymize | Section 14a |

**address**: `{code, location?, device?, sender?, sub_id?, field?}`. `code` matches OBX-3 by identifier (`147842`), text (`MDC_ECG_HEART_RATE`) or `id^text^system`, case-insensitive. `location` is PV1-3 as point of care ^ room ^ bed (`ICU^^Bed 12`); `device` OBX-18 (else MSH-3); `sub_id` OBX-4 (IHE PCD containment `1.1.1.1`) when a code repeats. `field`: `value` (default), `abnormal_flags` (OBX-8), `status` (OBX-11), `alarm` (true while an ORU^R40 alarm with this code is active at this location).

**Values**: OBX-2 `NM`, `SN` (num1), `NA` (first) → numbers; `CWE`/`CE`/`CNE` → text; `DTM` → ISO time; others → text. OBX-11 `F`, `C`, `R` (IHE PCD device data), `U`, `A` → 192; `P`, `S`, `I`, `O` → 64 with `STATUS:x`; `X`, `D`, `W`, `N` → 0. Empty OBX-5 → 0 `NULL`. OBX-8 flags → `ABN:H` etc. Time: OBX-14, else OBR-7, else MSH-7.

**Alarms (ORU^R40)**: the first OBX that is not an `MDC_ATTR_*` attribute names the alarm; `MDC_ATTR_EVENT_PHASE` (start / end …) and `MDC_ATTR_ALARM_STATE` follow. Each publishes event `medical.alarm` — severity from OBX-8 priority (`PH` high, `PM` medium, `PL` low, `PN` info; info when the alarm ends) — with attrs `location`, `device`, `code`, `text`, `priority`, `phase`, `alarm_state` and the patient per 14a.

**Browse**: what the gateways have sent since the source started (waits up to `listen_s`, default 10): `""` → one folder per sender and location; a folder → its parameters with code, text, unit, last value, time and count, `address` ready to add.

**Allowed requests** (guard names): `LISTEN`, `CONNECT`, `ACK` (12 rule 6). **Forbidden**: every other HL7 message (QRY, ORM, ADT, OML…).

### 15.15 ASTM E1394 / CLSI LIS2-A2 — type `astm`

For laboratory analyzers that send results with the ASTM protocol (chemistry, immunoassay, haematology, coagulation, blood gas, urine: Roche cobas, Sysmex XN, Abbott Architect / Alinity, Beckman AU / DxI, Siemens Atellica, Mindray, Radiometer …), and for analyzer middleware.

**connection**

| Field | Default | Notes |
|---|---|---|
| `transport` | `tcp_listen` | `tcp_listen` (the analyzer connects; `bind_port`, `senders` as in 15.14), `tcp_connect` (to the analyzer or a terminal server; `host`, `port`), `serial` (`serial`: `{device, baud 9600, parity N, data_bits 8, stop_bits 1}`, RS-232 through the node) |
| `framing` | `e1381` | `e1381`: ASTM E1381 / CLSI LIS1-A low level (ENQ, frames with checksums, EOT). `none`: plain records separated by CR, a message ending with its L record (analyzers that send LIS2-A2 over TCP without the low level) |
| `encoding` | `latin-1` | |
| `time_zone` | `UTC` | Analyzer times carry no zone: set the analyzer's zone |
| `silence_timeout_s` | 0 | 0 = never unreachable for silence (analyzers can be idle for hours) |
| `privacy` | pseudonymize | Section 14a; patient IDs from P-3 (else P-4, P-5) |

**Low level (E1381)**: the connector is always the receiver: it answers ENQ with ACK, checks each frame (frame number 1–7, 0 in sequence; checksum = sum of the bytes from the frame number through ETB / ETX modulo 256, two hex digits) and answers ACK, or NAK for a damaged or out-of-sequence frame so the analyzer sends it again; a repeat of the previous frame (lost ACK) is acknowledged and not added twice. ETB frames continue a record. A transmission ends with EOT; 30 s without a frame ends it without using what arrived.

**address**: `{test, instrument?, sender?, field?}`. `test` matches the manufacturer's test code in R-3 (the 4th component of `^^^GLU^…`, else the first non-empty one) or the whole field, case-insensitive. `instrument` is H-5 component 1. `field`: `value` (default), `abnormal_flag` (R-7), `status` (R-9), `units` (R-5).

**Values**: every R record is a record (7.2 rule 6): published with its time (R-13 completed, else R-12, else O-8 collection, else H-14), also when it repeats the last value. Numbers accept `,` decimals and `<` / `>` (flag `LT` / `GT`, the limit as value); `pos` / `neg` → bool. R-9 `F`, `C`, `R`, `V`, `M` → 192; `P`, `S`, `I`, `Q` → 64 with `STATUS:x`; `X`, `N`, `D` → 0. R-7 flags other than `N` → `ABN:x`. Q records (host queries) are counted in diagnostics and never answered.

**Browse**: `""` → one folder per sender and instrument; a folder → its tests with last result, units, flag, status, time and count.

**Allowed requests** (guard names): `LISTEN`, `CONNECT`, `OPEN_SERIAL`, `ACK`, `NAK` (12 rule 6). **Forbidden**: ENQ, order or query-reply messages, any other output.

### 15.16 IEEE 11073 SDC — type `sdc`

For medical devices with IEEE 11073 Service-oriented Device Connectivity (IEEE 11073-10700, -10207 BICEPS, -20701, -20702 MDPWS): patient monitors, ventilators, anaesthesia workstations, infusion systems and OR integration (Dräger, Philips, Getinge and others).

**connection**

| Field | Default | Notes |
|---|---|---|
| `devices[]` | — | `{id, epr?, address?, name?}`: `epr` is the device's endpoint reference (`urn:uuid:…`), found with WS-Discovery Resolve (multicast 239.255.255.250:3702); `address` is its transport address (`https://host:port/…`) where multicast does not pass. With both, the device at `address` must report that EPR |
| `tls` | — | SDC uses mutual TLS: `client_cert_ref`, `client_key_ref`, `ca_cert_ref` |
| `discovery_timeout_s` | 3 | Resolve / Probe wait |

**address**: `{device, handle, field?}` — `handle` is the BICEPS descriptor handle; `field`: `value` (default), `validity` (MetricQuality Validity as text), `presence` (alert condition present, bool).

**Behaviour**: per device: Resolve (when no address), WS-Transfer Get for the hosted services, GetMdib once (descriptors: handles, codes, units), then GetMdState for the configured handles every `default_scan_ms` (at least 500 ms). After an error the device is `unreachable` and the sequence starts again with back-off. Subscriptions (episodic reports) are not used in draft.8: they need a listening port; polling GetMdState needs none.

**Values**: NumericMetricState `Value`, String / EnumString `Value`, real-time sample arrays: the last sample; time = `DeterminationTime`. Validity `Vld`, `Vldated` → 192; `Ong`, `Qst`, `Calib` → 64 with `VALIDITY:x`; `Inv`, `NA` → 0. ActivationState `Off`, `StndBy`, `Shtdn`, `Fail` → 0 `ACT:x`. A handle not in the MDIB → 4 `NOT_FOUND`. Alert conditions publish event `medical.alarm` when Presence changes (severity from Priority: `Hi` high, `Me` medium, `Lo` low).

**Browse**: `""` → configured devices and devices answering a Probe (with a suggested `device_entry`); a device → its metrics and alert conditions (MDS › VMD › channel) with code, unit, current value and validity.

**Allowed requests** (guard names): `PROBE`, `RESOLVE`, `GET_METADATA` (WS-Transfer Get), `GET_MDIB`, `GET_MD_STATE`. **Forbidden**: SetService, ActivateService, ContextService (and context states, 14a rule 3), WaveformService, subscriptions.

### 15.17 HL7 FHIR R4 — type `fhir`

For Observations on FHIR R4 servers: hospital EHR FHIR APIs, HAPI FHIR, cloud health-data services, and IoMT connectors that store device readings as Observations.

**connection**

| Field | Default | Notes |
|---|---|---|
| `base_url` | — | FHIR base (`https://fhir.hospital.example/r4`) |
| `auth` | `none` | `basic`, `bearer` (`token_ref`), `oauth2` client credentials (`token_url`, `client_id`, `client_secret_ref`), `smart_backend` — SMART App Launch *Backend Services*: a client assertion JWT signed with `private_key_ref` (RSA → RS384, EC P-384 → ES384; `key_id` as `kid`), `scope` e.g. `system/Observation.rs` |
| `tls`, `time_zone`, `timeout_ms` | —, `UTC`, 15000 | |
| `privacy` | pseudonymize | Section 14a; `subject` references |

**acquisition** extras: `searches[]` (1–100): `{id, resource ("Observation"), params {name: value}, mode ("latest"), scan_ms?, max_pages (5), history_backfill_s (3600)}`. `latest`: the newest matching Observation per point (the connector adds `_sort=-date` and `_count=100` unless set, and asks again without `_sort` when the server refuses it). `history`: `_lastUpdated=gt<mark>` with every match published in time order (records, 7.2 rule 6); the mark (newest `meta.lastUpdated`) is kept in `/data`. Next links are followed only on the server's own origin; redirects are not followed.

**address**: `{search, code, component?, device?, field?}` — `code` matches `Observation.code` (or a component's code) as `code`, `system|code` or text; `component` picks a component of a panel (blood pressure); `device` matches `Observation.device` (reference, its id, identifier value or display). `field`: `value` (default), `status`, `interpretation`.

**Values**: `valueQuantity.value`, `valueInteger`, `valueBoolean`, `valueString`, `valueCodeableConcept` (text), `valueSampledData` (last sample), `valueRange` (low); time = `effective[x]` (else `issued`). Status `final`, `amended`, `corrected` → 192; `preliminary`, `registered`, `unknown` → 64; `entered-in-error`, `cancelled` → 0. `dataAbsentReason` → 0 `ABSENT:x`. Interpretation codes other than `N` → `ABN:x`. No match → 4 `NOT_FOUND`; a failing search → 4 `SEARCH_ERROR` and event `config.rejected`.

**Browse**: `""` → the searches; a search → every code and component per device in its first pages with unit, last value, time and status; `address` = an Observation search (`Observation?category=vital-signs`) → the same for that search, each item with a suggested `search_entry`.

**Allowed requests** (guard names): `GET` (searches, reads of Observation, `metadata`), `OAUTH_TOKEN` (POST to `token_url`). **Forbidden**: create, update, patch, delete, transaction / batch, operations, and reading Patient resources (14a rule 3).

### 15.18 KNX IP — type `knx`

For KNX installations (ISO/IEC 14543-3): lighting, blinds, HVAC and room controllers, weather stations, energy meters and presence detectors, reached through a KNX IP interface (KNXnet/IP tunnelling, 03_08_04) or a KNX IP router (KNXnet/IP routing, 03_08_05). Values are the group telegrams the devices send (`A_GroupValue_Write`) and the answers to the connector's reads (`A_GroupValue_Response`).

**connection**

| Field | Default | Notes |
|---|---|---|
| `mode` | `tunnel` | `tunnel`: one tunnelling connection (UDP) to `host:port`. `routing`: the KNX IP multicast group (2 rule 4) |
| `host`, `port` | —, 3671 | The KNX IP interface or router (tunnel mode) |
| `nat` | true | Tunnel: HPAI 0.0.0.0:0 ("route back"), so the interface answers to where the request came from (NAT, containers) |
| `multicast_group`, `interface` | `224.0.23.12`, `0.0.0.0` | Routing: the group and the local IPv4 address that joins it |
| `individual_address` | `15.15.250` | Routing: the source address of the connector's reads. Tunnel: the interface assigns it |
| `reads_per_s` | 5 | Upper limit of group reads, to keep the bus load low (TP1 carries about 50 telegrams/s) |
| `heartbeat_s` | 60 | Tunnel: CONNECTIONSTATE_REQUEST interval (three tries of 10 s, then reconnect) |

**address**: `{group_address, dpt, read?, source?}`. `group_address`: `main/middle/sub` (`1/2/3`), `main/sub` or the 16-bit number. `dpt`: the datapoint type (`9.001`, `1.001`, `DPST-9-1`): main types 1–20, 29, 232, 251 (03_07_02). `read`: `start` (default: one group read after each connect), `poll` (also every `default_scan_ms`, default 60000) or `never` (telegrams only). `source`: take values only from this individual address.

**Values**: telegram data decoded by the DPT (9.xxx 2-byte float, 14.xxx IEEE float, 5.001 0–100 %, 16.xxx text …) and converted to the point's data type. Wrong length for the DPT → 4 `DPT_MISMATCH`; DPT 9 `0x7FFF` → 0 `INVALID`; value does not fit the data type → 4 `TYPE_MISMATCH`. A group read that no device answers within `request_timeout_ms` → `null`, 0 `NO_RESPONSE` (the group has no device with the read flag) until a telegram arrives. Lost tunnel → 24. KNX Data Secure / KNX IP Secure frames are counted (`secure_frames`) but not decoded.

**Browse**: the group addresses heard on the bus (the running source's link, else a short tunnel for `listen_s`, default 10) with the last value, source address, telegram kind and likely DPTs (`dpt_guesses`). Group addresses from an ETS project are imported in the configuration screen from the ETS group-address export (CSV or XML).

**Allowed requests** (guard names): `DESCRIPTION`, `CONNECT`, `CONNECTIONSTATE`, `DISCONNECT` (and its response to the interface), `TUNNEL_ACK` (acknowledging received tunnelling requests), `GROUP_READ` (cEMI L_Data.req / routing indication with `A_GroupValue_Read`). **Forbidden**: `A_GroupValue_Write`, `A_GroupValue_Response`, property, memory, individual-address and device-management services, programming mode.

### 15.19 LonWorks over IP — type `lon`

For LonWorks (ISO/IEC 14908-1, ANSI/CEA-709.1) building and plant networks on an IP-852 channel (ISO/IEC 14908-4, ANSI/CEA-852), usually through LonWorks / IP routers (i.LON, SmartServer, Loytec L-IP). The edge node is a member of the channel (the site adds its IP address and port to the channel in the configuration server) with its own subnet/node address in the site's domain. Network variables are read by index with the network management command *Network Variable Fetch*, bound or not.

**connection**

| Field | Default | Notes |
|---|---|---|
| `bind_port` | 1628 | The UDP port of this channel member (2 rule 4); 0 = any |
| `routers[]` | — | `{id?, host, port (1628), name?}` — the channel members the requests go to; datagrams from other addresses are dropped |
| `domain` | — | `{id (hex, 0/1/3/6 bytes), subnet, node}` — the site's domain and the connector's own address in it (unused by any node) |
| `devices[]` | — | `{id, subnet + node, or neuron_id (12 hex digits), name?}` |
| `response_timeout_ms`, `retries` | 2000, 2 | Per attempt; repeats keep the transaction number |

CN/IP data packets carry the LonTalk frame after the 20-byte header; the connector sends timestamp 0 (not time-synchronised) and no extended header. Authenticated IP-852 channels (MD5) are not supported in 1.0: use an unauthenticated channel or a dedicated one for the edge node.

**address**: `{device, index (0..4095), type, field?}`. `type`: a SNVT (`SNVT_temp_p`, `SNVT_switch`, `SNVT_lev_percent`, `SNVT_power_kilo`, `SNVT_elec_kwh_l`, `SNVT_hvac_mode`, `SNVT_occupancy`, … — the list in `connectors/lon/README.md`) or a raw type `raw:u8|s8|u16|s16|u32|s32|f32|hex`. `field` picks a member of a structured type (`SNVT_switch`: `value` (default), `state`, `on`).

**Values**: decoded by the type's scale (LonMark SNVT master list) and converted to the data type. The node refuses the fetch → 4 `NV_NOT_FOUND`; size differs from the type → 4 `TYPE_SIZE`; the type's invalid code (e.g. `SNVT_temp_p` 0x7FFF, `SNVT_switch` state −1) → 0 `INVALID`. No response after the repeats → the device is unreachable (24). Variables of one device are fetched one transaction at a time.

**Browse**: `""` → the devices with their state (Query Status); a device → its network variables by index (fetch 0, 1, 2 … until the node refuses, `max_items` default 64), each with size, raw bytes and the SNVTs of that size with the value each would give. The suggested type is raw, since a size alone does not identify a SNVT.

**Allowed requests** (guard names): `NV_FETCH` (network management 0x73), `QUERY_STATUS` (diagnostic 0x51), each as an SPDU request. **Forbidden**: network variable updates and polls, memory reads and writes, domain / address / key / group updates, NV configuration, set node mode, wink, service pin and every other command.

### 15.20 EtherNet/IP (CIP) — type `enip`

For PLCs and devices that speak CIP over EtherNet/IP (ODVA, IEC 61158 type 2): Rockwell ControlLogix, CompactLogix and Micro800 controllers (Logix tags), MicroLogix, SLC 500 and PLC-5 controllers and the 1756-DHRIO / ENBT bridges (PCCC data files), and any CIP device — drives, I/O adapters, meters, robots — by class, instance and attribute. All requests are *unconnected* explicit messages (SendRRData on TCP 44818); the connector opens no CIP connection (no Forward Open), so it never takes one of the controller's connections.

**connection**

| Field | Default | Notes |
|---|---|---|
| `devices[]` | — | `{id, host, port (44818), kind, slot?, name?}`. `kind`: `logix` (tags), `pccc` (data files), `cip` (attributes only). `slot`: the controller's slot in a ControlLogix chassis, reached through the Ethernet module with an Unconnected Send (route port 1 / slot); none for CompactLogix, Micro800 and devices |
| `batch` | true | Logix: several tags per Multiple Service Packet, up to about 480 bytes of reply each |

One TCP connection and one EtherNet/IP session per device (RegisterSession at connect, UnRegisterSession at stop); a lost connection marks the device unreachable (24) and is retried with back-off (section 9).

**address**: `{device, tag | pccc | class + instance + attribute, …}`.
- `tag` (Logix): `Tank_Level`, `Program:MainProgram.Step`, `Temps[3]`, `Pump1.Speed`, `Pumps[2].Fault`, `Status_Word.5` (a bit of an integer). Atomic types BOOL, SINT, INT, DINT, LINT, USINT … ULINT, REAL, LREAL, BYTE … LWORD (BOOL arrays are read as DWORD words: use `.bit`) and STRING (the standard 82-character type). A whole structure is not a value: address its members.
- `pccc` (MicroLogix / SLC / PLC-5): `N7:0`, `F8:3`, `B3:0/5`, `T4:0.ACC`, `C5:1.PRE`, `S2:1`, `L9:0`, `ST10:0`, `O0:0`, `I1:0` (file letter and number, element, sub-element or bit), read with PCCC *typed logical read* (CMD 0x0F, FNC 0xA2) over Execute PCCC (class 0x67).
- `class`, `instance`, `attribute` (any CIP device): Get Attribute Single; `cip_type` (default `UINT`) decodes it, `offset` picks a value inside a larger attribute, `bit` a bit of it.

**Values**: decoded by the CIP type the device returns (Logix) or the given `cip_type`, converted to the point's data type. Tag or file not found (general status 0x04, 0x05, 0x14, 0x16 or PCCC "no such file") → 4 `NOT_FOUND`; a structure without a member → 4 `STRUCTURE`; type cannot be converted → 4 `TYPE_MISMATCH`; privilege violation (0x0F, e.g. an External Access "None" tag) → 4 `PRIVILEGE`; service not supported → 4 `NOT_SUPPORTED`; other CIP errors → 0 `CIP_0xNN`. Arrays larger than one reply are read with Read Tag Fragmented. Logix tags do not carry time stamps (`device_timestamps: false`).

**Browse**: `""` → the configured devices and, when the request names `address` (a host or a broadcast address such as `10.1.2.255`; `port` 44818, `listen_s` 2, at most 5), the other devices that answer List Identity over UDP, each with vendor, product and a `device_entry`. A `logix` device → its controller tags and programs (symbol class 0x6B; system and hidden tags left out); a program → its tags; a structure → its members (template class 0x6C); an array → its elements, each with a sample value and the suggested `tag`. A `pccc` device → the usual files (N7, F8, B3, T4, C5, S2, I1, O0, N10, N11, F12, L9, ST9) that answer a read of their first elements; other addresses are added by hand. A `cip` device → the identity object's attributes.

**Allowed requests** (guard names): `LIST_IDENTITY`, `REGISTER_SESSION`, `UNREGISTER_SESSION`, `UNCONNECTED_SEND` (routing only), `READ_TAG` (0x4C), `READ_TAG_FRAGMENTED` (0x52), `MULTIPLE_SERVICE` (0x0A, read services only inside), `GET_ATTRIBUTE_SINGLE` (0x0E), `GET_ATTRIBUTE_LIST` (0x03), `GET_INSTANCE_ATTRIBUTE_LIST` (0x55, symbol list), `PCCC_READ` (0x4B with CMD 0x0F FNC 0xA2 only). **Forbidden**: Write Tag, Read Modify Write, Set Attribute, Forward Open (connected I/O or messaging), PCCC writes and every other PCCC function, mode changes (run / program), Reset and every other service.

### 15.21 PROFINET (discovery and diagnosis) — type `profinet`

For PROFINET IO networks (IEC 61158-6-10, PI): Siemens SIMATIC ET 200 remote I/O and SINAMICS drives, valve terminals, switches, gateways and any PROFINET IO device. The connector watches the devices, their identification and their diagnosis next to the IO controller, without an application relationship: it never joins the cyclic I/O exchange, and process values stay with the controller (read them from the PLC, e.g. with `enip`, `modbus` or `opcua`). The edge node needs a port on the PROFINET network (a switch port or a mirror is not needed: DCP and RPC are ordinary frames).

**connection**

| Field | Default | Notes |
|---|---|---|
| `interface` | — | The edge node's network interface on the PROFINET segment (2 rule 4: raw Ethernet) |
| `identify_interval_s`, `identify_timeout_s` | 30, 2 | DCP Identify All every interval; answers collected for the timeout |
| `missed_identifies` | 2 | A configured device that misses this many Identify rounds is offline |
| `rpc_port`, `rpc_timeout_ms`, `rpc_retries` | 34964, 2000, 1 | DCE/RPC (connectionless, UDP) for Read Implicit |
| `diagnosis_events` | true | Raise `profinet.diagnosis` events when a diagnosis appears or goes |
| `devices[]` | — | `{id, name_of_station, ip?, name?}`: devices are found by their NameOfStation; `ip` only if DCP does not report it |

**address**: `{device, value, slot?, subslot?}`. `value`:
- from DCP Identify: `online` (bool, always quality 192), `name_of_station`, `ip_address`, `mac_address`, `vendor_id`, `device_id`, `vendor`, `type_of_station`, `device_role`;
- from I&M0 (record 0xAFF0, read at start and every 10 minutes; `slot` / `subslot` for a module, default 0 / 1): `order_id`, `serial_number`, `hardware_revision`, `software_revision`, `revision_counter`, `profile_id`;
- from the diagnosis record (0xF80C for the device, else 0xF00C for API 0; every `default_scan_ms`, at least 1 s; `slot` / `subslot` filter it): `diagnosis_count`, `diagnosis_active` (a fault), `maintenance_required` (maintenance required or demanded), `diagnosis_text` (e.g. `slot 2.1 channel 3: line break`).

**Values**: an offline device → `online` false and every other value `null`, 24. A device that answers DCP but not RPC → its DCP values 192, the record values `null`, 24 `RPC_NO_ANSWER`; before the first read → 64 `NOT_READ_YET`; a record the device refuses (PNIO status) → 4 `NOT_FOUND`. Events: `profinet.diagnosis` with `device`, `slot`, `subslot`, `channel`, `error_type`, `maintenance` and `appears`; severity high for a fault, medium for maintenance demanded, low for maintenance required, info when it goes.

**Browse**: `""` → the configured devices (online or not) and every other device that answered Identify, each with its MAC, IP, vendor, device ID, type and role, and a `device_entry` for those with a NameOfStation (a device without one is listed as `(no name) <MAC>`: its controller has not named it yet). A device → its values with a sample of each.

**Allowed requests** (guard names): `DCP_IDENTIFY` (Identify All or by NameOfStation, multicast), `DCP_GET` (unicast), `RPC_READ_IMPLICIT` (DCE/RPC opnum 5, the indices above). **Forbidden**: DCP Set (NameOfStation, IP, signal / blink, reset to factory), DCP Hello, RPC Connect, Write, Control and Release, alarms and every frame of the real-time classes (cyclic I/O).

### 15.22 Siemens S7 — type `s7`

For Siemens SIMATIC CPUs over S7 communication (S7comm on ISO-on-TCP, RFC 1006, TCP 102): S7-300, S7-400, ET 200 CPUs, S7-1200 and S7-1500, WinAC / PLCSIM Advanced, LOGO! 0BA7 and later, S7-200 SMART. S7-1200 / S7-1500 need **PUT/GET communication** allowed in the CPU's Protection & Security settings, and data blocks without **optimized block access** (absolute addresses exist only in standard blocks); the symbolic S7comm-plus protocol is not used.

**connection**

| Field | Default | Notes |
|---|---|---|
| `devices[]` | — | `{id, host, port (102), cpu?, rack (0), slot?, connection_type (pg), local_tsap?, remote_tsap?, name?}`. `slot` defaults by `cpu`: s7-300 / et200 2, s7-400 3, others 1. `connection_type` `pg`, `op` or `basic` gives the remote TSAP (0x01 / 0x02 / 0x03, rack × 32 + slot); `local_tsap` / `remote_tsap` (4 hex digits, e.g. `0100` / `0200`) replace it for LOGO!, S7-200 and CPs |
| `pdu_size` | 960 | Asked for in Setup Communication; the CPU's answer (240 for most S7-300, 480–960 for others) sets every request size |

One TCP connection per device, Setup Communication once, then requests one at a time.

**address**: `{device, address, type?, length?}` or `{device, status: "cpu_state"}`. `address`: `DB1.DBX4.3`, `DB1.DBB0`, `DB1.DBW2`, `DB1.DBD4`, `M0.1` / `MB` / `MW` / `MD`, `I` / `IB` / `IW` / `ID` (German `E`), `Q` (German `A`), `T5`, `C3` (German `Z`). `type`: BOOL, BYTE, USINT, SINT, CHAR, WORD, UINT, INT, S5TIME (seconds), DATE (days since 1990), DWORD, UDINT, DINT, REAL, TIME (ms), TOD (ms), LWORD, ULINT, LINT, LREAL, STRING (`length` = declared maximum, default 254); default from the size letter (X BOOL, B BYTE, W INT, D DINT). A W / D address must match a 2 / 4-byte type; a B address starts a value of any size. Timers are S5TIME, counters a BCD count. Values are big-endian.

**Values**: addresses of one area within 32 bytes of each other are read as one Read Var item, and several items share one request within the PDU. Return codes per item: 0x0A object does not exist (missing DB) → 4 `NOT_FOUND`; 0x05 address out of range → 4 `OUT_OF_RANGE`; 0x03 access denied (optimized block, protection) → 4 `ACCESS_DENIED`; 0x06 / 0x07 → 4 `NOT_SUPPORTED` / `TYPE_MISMATCH`. A refused merged item is read again address by address. The whole request refused (error class 0x81 code 0x04: PUT/GET not allowed) → 4 `ACCESS_DENIED` for its points. `cpu_state` (SZL 0x0424): `RUN`, `STOP`, `STARTUP`, `HOLD`, `DEFECT`. Lost connection → 24.

**Browse**: `""` → devices; a device → its operating mode, its data blocks (List Blocks of Type, block functions), and the M, I and Q areas; `DBn` → the block's size (found by single-byte reads at the end) and its words as INT with a sample, for the engineer to set the real types from the DB's layout; `M` → MW0…MW62; `I` / `Q` → the first 16 bytes. `test_connection`: order number and firmware (SZL 0x0011), module and station names, serial number (SZL 0x001C), operating mode, negotiated PDU, TSAPs.

**Allowed requests** (guard names): `COTP_CONNECT`, `SETUP_COMMUNICATION` (0xF0), `READ_VAR` (0x04), `READ_SZL` (user data, CPU functions, subfunction 0x01), `LIST_BLOCKS` (user data, block functions, list blocks of type). **Forbidden**: Write Var (0x05), PLC control and stop (0x28, 0x29: start, stop, copy RAM to ROM, compress), block upload / download / delete, clock setting, password, forcing and every other function.

### 15.23 Mitsubishi MELSEC — type `melsec`

For Mitsubishi MELSEC Q, L, iQ-R and iQ-F (FX5) CPUs over the MC protocol (SLMP-compatible 3E frame, binary code) on their built-in Ethernet ports or Ethernet modules. The site opens an MC protocol port on the CPU (GX Works: Ethernet port settings, "MC protocol", binary, TCP or UDP, "enable online change" not needed) — often 5007 or 5000–5010. Device numbers are Q-compatible (3-byte); iQ-R extended devices (LT, LC, LZ, RD) are not in 1.0.

**connection**

| Field | Default | Notes |
|---|---|---|
| `devices[]` | — | `{id, host, port (5007), transport (tcp), network (0), station (255), module_io (0x03FF), module_station (0), monitoring_timer (4 × 250 ms), name?}`. The route fields reach other stations through the module (multidrop, CC-Link IE); the defaults address the CPU itself |

**address**: `{device, address, type?, length?}`. `address`: a device as in GX Works — `D100`, `D100.F` (bit of a word, hexadecimal), `M10`, `X1F`, `Y0`, `B1A`, `W1A0`, `L0`, `F0`, `V0`, `SM400`, `SD203`, `R0`, `ZR20000`, `TN5` / `CN3` (current values), `TS` / `TC` / `CS` / `CC` (contacts, coils), `STN` / `STS` / `STC`, `SB`, `SW`, `DX`, `DY`, `Z`. X, Y, B, W, SB, SW, DX, DY and ZR numbers are hexadecimal, the others decimal. `type`: BOOL (bit devices and word bits), WORD, INT, UINT, BCD, DINT, UDINT, REAL, LREAL (two / four words, lowest first), STRING (`length` characters, default 32, two per word, first character in the low byte).

**Values**: devices of one type within 16 points of each other are read with one Batch Read in word units (up to 960 words); bit devices are read 16 points per word. End codes: 0xC056 / 0x4031 beyond the device range → 4 `OUT_OF_RANGE`; 0xC05B / 0xC059 device or command not supported → 4 `NOT_SUPPORTED`; 0x4030 → 4 `NOT_FOUND`; remote password locked (0xC200–0xC204) → 4 `ACCESS_DENIED`. No answer → 24.

**Browse**: `""` → devices; a device → the device types; a type → its first points with samples (D0–D31, M0–M31, X0–X1F …), and for SD / SM the usual status points (SD203 operating status, SM400 always ON …). `test_connection`: CPU model name and code (Read CPU Model Name).

**Allowed requests** (guard names): `BATCH_READ` (0x0401, subcommand 0x0000: word units), `READ_CPU_MODEL` (0x0101). **Forbidden**: batch and random write (0x1401, 0x1402), monitor registration, remote RUN / STOP / PAUSE / latch clear / RESET (0x1001–0x1006), remote password unlock and lock, memory, buffer memory and file commands.

### 15.24 Omron FINS — type `fins`

For Omron CPUs over FINS (Factory Interface Network Service) on FINS/UDP or FINS/TCP, port 9600: CS1, CJ1, CJ2, CP1 / CP2, CV, and NJ / NX controllers with FINS enabled (their variables need AT-specified memory addresses to be reachable). Memory area codes are the CS / CJ word codes.

**connection**

| Field | Default | Notes |
|---|---|---|
| `devices[]` | — | `{id, host, port (9600), transport (udp), dest_net (0), dest_node?, dest_unit (0), src_net (0), src_node?, name?}`. UDP: `dest_node` defaults to the last octet of `host` and `src_node` to the last octet of the edge node's address (automatic IP address conversion); TCP: the node address handshake assigns `src_node`, and `dest_node` defaults to the node the PLC reports. Units that answer only to UDP port 9600 need the PLC's IP address table or a TCP connection |

**address**: `{device, address, type?, length?}` or `{device, status: "run_mode"}`. `address`: `D100` (or `DM100`), `CIO10`, `CIO0.05`, `W5` (`WR`), `H20` (`HR`), `A262` (`AR`), `E0_100` (EM bank 0–F, word); `.bit` 00–15. `type`: BOOL (needs a bit), WORD, INT, UINT, BCD, DINT, UDINT, UDINT_BCD, REAL, LREAL (two / four words, lowest word first, as CX-Programmer and Sysmac Studio store them), STRING (`length` characters, default 32, first character in the high byte). `run_mode` (Controller Status Read): `PROGRAM`, `MONITOR`, `RUN`.

**Values**: words of one area within 16 of each other are read with one Memory Area Read (up to 990 words). End codes: 1103 / 1104 beyond the area → 4 `OUT_OF_RANGE`; 1101 no such area (an EM bank the CPU does not have) → 4 `NOT_SUPPORTED`; 2101 / 2002 protected → 4 `ACCESS_DENIED`; routing errors (0101–0302: node not in network, no such unit …) → the device is unreachable (24) with the reason. The network relay and CPU error bits of the end code are not failures of the read.

**Browse**: `""` → devices; a device → its operating mode and memory areas; an area → its first words with samples (D0–D31, CIO0–15, W0–15, H0–15, E0_0–15) and for A the usual status words (A262 cycle time …). `test_connection`: controller model and version (Controller Data Read), operating mode, node numbers.

**Allowed requests** (guard names): `MEMORY_AREA_READ` (0101), `CONTROLLER_DATA_READ` (0501), `CONTROLLER_STATUS_READ` (0601), `NODE_ADDRESS` (FINS/TCP node address request). **Forbidden**: Memory Area Write / Fill / Transfer (0102–0105), parameter and program area writes, RUN / STOP (0401, 0402), clock write, message clear, access right acquire, forced set / reset, file commands and every other command.

### 15.25 CoAP client — type `coap`

For constrained devices and gateways that serve CoAP (RFC 7252): sensor nodes, Thread / 6LoWPAN border routers, smart meters, building controllers. Over UDP (port 5683) or DTLS 1.2 with a pre-shared key (port 5684; RFC 6347, RFC 4279; cipher suites TLS_PSK_WITH_AES_128_CCM_8 and TLS_PSK_WITH_AES_128_CBC_SHA256). Certificates and raw public keys are not supported in draft.12.

**connection**

| Field | Default | Notes |
|---|---|---|
| `devices[]` | — | `{id, host, port (5683, or 5684 with psk), security ("none"|"psk"), psk_identity?, psk_key_ref?, name?}`. The key secret holds the key in hex. |

**address**: `{device, path, accept?, pointer?, observe (false)}`. `path` starts with `/` and may carry a query (`/sensors/temp?unit=C`). `accept`: a content format number or one of `text`, `json`, `cbor`, `senml+json`, `senml+cbor`, `octets`; without it the device chooses. `pointer`: an RFC 6901 pointer into JSON / CBOR, or a SenML record name (base name + name). `observe: true` registers an Observe (RFC 7641) and takes notifications as values; a device that answers without the Observe option is polled at `default_scan_ms` instead. An observation silent for longer than its Max-Age + 30 s is registered again.

**Values**: plain text is read as a number, `true` / `false` or text (8a). Large resources are read block-wise (Block2, RFC 7959). Response codes: 4.04 → 4 `NOT_FOUND`; 4.01 / 4.03 → 4 `ACCESS_DENIED`; 4.05 → 4 `NOT_SUPPORTED`; 4.06 → 4 `NOT_ACCEPTABLE`; any other 4.xx / 5.xx → 4 `REFUSED`; an unreadable payload → 4 `DECODE_ERROR`; a value that does not convert → 4 `TYPE_MISMATCH`. No answer after the retransmissions of RFC 7252 (4.8) → the device is unreachable (24). A DTLS handshake that gets no Finished from the device most often means a wrong key or identity; the error says so.

**Browse**: `""` → devices; a device → the resources of `/.well-known/core` (RFC 6690) with `rt`, `if`, `ct`, `obs` and a sample read of each. `test_connection`: security in use (suite and identity), resource and observable counts.

**Allowed requests** (guard names): `GET`, `OBSERVE` (a GET with the Observe option, including its deregistration). **Forbidden**: POST, PUT, DELETE, FETCH, PATCH, iPATCH and every other method.

### 15.26 LwM2M server — type `lwm2m`

OMA Lightweight M2M 1.0 / 1.1 / 1.2 devices (NB-IoT and LTE-M meters, trackers, sensors) register with the connector, which acts as their LwM2M server over CoAP / DTLS 1.2 PSK. It implements the Registration interface and the Read and Observe operations of Device Management and Information Reporting; there is no bootstrap server (devices are provisioned with the server's address, their endpoint name and PSK).

**connection**

| Field | Default | Notes |
|---|---|---|
| `bind_host` | `0.0.0.0` | |
| `port` / `dtls_port` | 5683 / 5684 | `null` switches that listener off |
| `accept_unknown` | true | Endpoints that are not configured get 4.03 either way; `true` lists them in browse (to add them), `false` does not record them |
| `devices[]` | — | `{id, endpoint, security ("psk"|"none"), psk_identity?, psk_key_ref?, name?}` |

**address**: `{device, path ("/3303/0/5700", or a resource instance "/3/0/7/0"), observe (true)}`.

**Behaviour**: a device is `unreachable` until it registers, and again when it de-registers (event `lwm2m.deregistered`, medium) or its lifetime runs out without an update (+30 s grace). On registration (event `lwm2m.registered`, info) the connector observes the configured resources (`observe: true`) and reads the others every `default_scan_ms`. Read asks for plain text for single resources, SenML JSON (1.1+) or TLV for instances, and falls back in that order. Queue-mode devices (binding with `Q`) are only read while awake: 93 s after any message from them (CoAP MAX_TRANSMIT_WAIT); values keep their last time stamp in between. Response codes map as in 15.25; an endpoint that is not registered → 24 `NOT_REGISTERED`.

**Browse**: `""` → configured devices (registered or not) and unknown endpoints that tried to register; a device → its objects and instances from the registration, with OMA / IPSO names; an object instance → its resources with names, types and a sample read. `test_connection`: registrations and versions, or, with no running source, whether the ports can be bound.

**Allowed requests** (guard names): `REGISTER_RESPONSE` (2.01 / 2.04 / 2.02 answers to Register, Update and De-register), `READ`, `OBSERVE`. An observation is cancelled by answering its next notification with Reset (RFC 7641 3.6). **Forbidden**: Discover is not needed (the registration lists the objects), Write, Write-Attributes, Execute, Create, Delete, Bootstrap, firmware update and every other operation.

### 15.27 AMQP consumer — type `amqp`

Messages from a client's AMQP broker. Two protocols: **0-9-1** (RabbitMQ, LavinMQ, Amazon MQ for RabbitMQ) and **1.0** (OASIS / ISO/IEC 19464: Azure Event Hubs and Service Bus, RabbitMQ 4, Apache ActiveMQ Artemis, Qpid). Values are read from message bodies the same way as `mqtt` (15.3).

**connection**

| Field | Default | Notes |
|---|---|---|
| `version` | `0-9-1` | `0-9-1` or `1.0` |
| `host`, `port` | — , 5672 / 5671 with TLS | |
| `tls` | off | Event Hubs and Service Bus need TLS (port 5671) |
| `auth` | `plain` | `plain` (SASL PLAIN, `username` + `password_ref`; for Event Hubs the shared access key name and key), `anonymous`, `external` (TLS client certificate) |
| `vhost` | `/` (0-9-1); the host (1.0) | 1.0: the `hostname` of Open, e.g. the Event Hubs namespace |
| `heartbeat_s` | 30 | 0-9-1 heartbeat; 1.0 idle time-out |
| `prefetch` | 200 | 0-9-1 Basic.Qos; 1.0 link credit |
| `sources[]` | — | 0-9-1: `{exchange, binding_keys? (["#"]), headers_match?}` — the connector's own exclusive, auto-delete, server-named queue bound to that exchange, so it gets a copy of the stream without affecting other consumers — or `{queue}`: an existing queue (checked with a passive declare, never created), whose messages it consumes. 1.0: `{address, selector?, browse (false)}`: a receiving link on a queue, topic subscription or Event Hubs partition (`hub/ConsumerGroups/group/Partitions/0`); `selector` is a JMS / Event Hubs selector filter (e.g. `amqp.annotation.x-opt-offset > '@latest'`); `browse: true` asks for non-destructive reading (distribution mode `copy`) where the broker offers it |

**address**: `{format ("json"|"raw"), source?, routing_key?, headers?, value_pointer?, timestamp_pointer?, timestamp_format?}`. A message feeds a point when all given selectors match: `source` (exchange, queue or 1.0 address it came through), `routing_key` (topic syntax: `*` one word, `#` zero or more; for 1.0 the `x-routing-key` annotation, else the `subject` property), `headers` (equality on 0-9-1 headers or 1.0 application properties). `value_pointer`, `timestamp_pointer` and `timestamp_format` are as in 15.3. Without `timestamp_pointer` the message time stamp is used when present (0-9-1 `timestamp` property; 1.0 `x-opt-enqueued-time` annotation, else `creation-time`), else the time of receipt.

**Values**: an unparseable body → 0 `PARSE_ERROR`; a 1.0 `amqp-value` body (string, number, map) is read as its JSON form. The broker is the one device, `broker`; when the connection is lost every point gets 24 and the connector reconnects with the back-off of section 13 (the temporary queues disappear with the connection and are declared again). A link or channel the broker closes (queue deleted, access withdrawn) is treated the same way, with the broker's reason.

**Browse**: listens for `listen_s` (default 10, max 60) on the sources that do not take messages from others (0-9-1 exchanges through a temporary queue; 1.0 sources with `browse: true`) and lists routing keys seen with sample JSON leaves; `path` narrows 0-9-1 binding keys. Existing queues and destructive 1.0 links are not consumed by browse: their keys come from the running source. `test_connection`: broker product and version, protocol, TLS, and per source whether it can be opened (queues and addresses are checked without consuming).

**Allowed requests** (guard names): `CONNECT` (handshake, SASL, Open / Begin, channel and Qos, heartbeats, Close), `CONSUME` (0-9-1 temporary queue declare and bind, passive declare, Basic.Consume; 1.0 attach as receiver and flow), `ACKNOWLEDGE` (Basic.Ack, disposition accepted; rule 12.6). **Forbidden**: Basic.Publish, 1.0 sender links and transfers, Exchange.Declare / Delete / Bind, non-exclusive or durable queue declares, Queue.Purge / Delete / Unbind, Basic.Reject / Nack / Recover / Get, transactions, and management API calls.

### 15.28 DLMS/COSEM — type `dlms`

Electricity, water, gas and heat meters that speak DLMS/COSEM (IEC 62056, the DLMS UA Blue and Green Books): smart meters in utility rollouts, substation and feeder meters, data concentrators. Transports: TCP with the wrapper (IEC 62056-47, port 4059), or HDLC (IEC 62056-46) over a serial line (RS-485, optical probe in mode E) or a serial-to-Ethernet gateway. Logical-name referencing only.

**connection**: `devices[]`, each:

| Field | Default | Notes |
|---|---|---|
| `id`, `name` | — | |
| `transport` | `tcp` | `tcp` (`host`, `port` 4059) or `serial` (`serial`: device, baud, parity…) |
| `framing` | `wrapper` on TCP, `hdlc` on serial | HDLC over TCP for meters behind a transparent gateway |
| `client_sap` | 16 | the client (association) address: 16 public, others per the meter's security setup (e.g. 32 reader, 1 management) |
| `server_logical`, `server_physical` | 1, — | HDLC server address: logical device and, on a bus, the physical (lower) address |
| `auth` | `none` | `none`; `low` (`password_ref`); `high_gmac` (HLS-GMAC with security suite 0: `system_title` 16 hex digits, `encryption_key_ref`, `authentication_key_ref`, keys in hex). All APDUs are then ciphered (AES-GCM-128, authenticated and encrypted) |
| `invocation_counter_obis` | — | e.g. `0.0.43.1.1.255`: read the meter's invocation counter with the public client before each high-security association. Without it the connector continues from its own saved counter (in `/data`), which a meter that has been read by another system may refuse |
| `time_zone`, `deviation_convention` | —, `blue_book` | the meter's time zone, for times without a deviation; `inverted` for meters that write the deviation with the opposite sign |
| `max_pdu`, `hdlc_max_info` | 1024, 128 | |
| `profile_backfill_h` | 48 | how far back the first read of a load profile goes, and the longest gap it fills after an outage |

**address**: `{device, obis, class_id (3), attribute (2), apply_scaler (true), element?, column?, column_attribute?}`. `obis` as `A.B.C.D.E.F` or `A-B:C.D.E*F` (F defaults to 255). Registers (classes 3, 4, 5) are scaled with their scaler (attribute 3) and published in the meter's unit; `element` picks an item of a structure or array (e.g. `attribute 3, element 1` = the unit code). A load profile point is `class_id 7` with `column` = the OBIS code of the captured value (attribute `column_attribute`, default the captured one).

**Behaviour**: each scan (default 60 s) the connector opens the line, associates, reads the configured registers (up to ten attributes per request, block transfer when the answer is long), reads each configured load profile **by range** from the newest row it has (saved in `/data`) to now, releases and closes, so devices sharing a serial line or gateway take turns. Profile rows are published as records (7.2 rule 6) with the row's time stamp from the meter's clock column; rows missed while the meter or the edge node was unreachable are read on the next successful scan, up to `profile_backfill_h` back. The meter's clock is read every scan; a clock more than 300 s off raises `dlms.clock_drift` (low). Errors: association refused → `AUTH_FAILED` (authentication failure, wrong keys) or `OP_FORBIDDEN` (client not allowed); no answer to SNRM → `CONN_TIMEOUT`. Per point: object undefined → 4 `NOT_FOUND`; read-write denied → 4 `ACCESS_DENIED`; a value that does not convert → 4 `TYPE_MISMATCH`.

**Browse**: `""` → meters; `<device>` → the association's object list with OBIS names, class, a sample value with its unit; `<device>/<profile OBIS>` → the profile's columns and capture period. `test_connection`: security, negotiated PDU size and conformance, serial number, logical device name, firmware, meter time and offset, number of objects.

**Allowed requests** (guard names): `ASSOCIATE` (AARQ), `GET` (normal, with list, next block, with selective access), `HLS_REPLY` (12 rule 7), `RELEASE` (RLRQ). **Forbidden**: SET, ACTION (except 12 rule 7), short-name READ / WRITE, image transfer, disconnect control, clock setting, every write.

### 15.29 IEC 62056-21 readout — type `iec62056`

Meters with an optical port or a serial interface that answer the IEC 62056-21 (formerly IEC 61107) data readout: electricity meters of many generations, heat meters, gas volume correctors. Modes A and C (mode C negotiates the readout speed). Over an optical probe on a serial port, a serial line, or a transparent TCP gateway (`switch_baud` false: the gateway keeps its speed).

**connection**: `devices[]`: `{id, name, transport, host, port, serial (300 baud, 7E1 by default), address (device address in the sign-on, up to 32 characters; required for each meter when several share a line), mode (C|A), max_baud, switch_baud, readout_timeout_s (120)}`.

**address**: `{device, code, value_index (0)}`. `code` is the data line's address as the meter prints it (`1.8.0`, `1-0:1.8.0*255`, `C.1.0`, `F.F`); `1.8.0` also finds `1-0:1.8.0`. `value_index` picks a later bracket on the line (e.g. `1.6.0(02.345*kW)(26-12-01 10:15)`: 0 the demand, 1 its time). Numbers are read with their decimals; the unit after `*` is shown in browse.

**Behaviour**: each scan (default 300 s) signs on, acknowledges with option 0 (data readout), reads the data block, checks the block check character and publishes the configured codes; a missing code → 4 `NOT_FOUND`. No identification → `TIMEOUT`. **Browse**: `<device>` → every code of a readout with its values and units. **Allowed requests**: `SIGN_ON`, `READOUT` (the acknowledgement with option 0), `BREAK`. **Forbidden**: programming mode (option 1), passwords (P1/P2), write and execute commands.

### 15.30 Wired M-Bus — type `mbus`

Heat, water, gas and electricity meters on a wired M-Bus segment (EN 13757-2, -3) through a level converter on a serial port (2400 baud 8E1 by default) or a transparent M-Bus-to-Ethernet gateway.

**connection**: `{transport, host, port, serial, answer_timeout_ms (1000), retries (2), devices[]}`; each device `{id, name, primary_address (0-250) | secondary_address (8 digits), manufacturer?, max_telegrams (8)}`.

**address**: `{device, quantity, storage (0), tariff (0), subunit (0), function (instantaneous)}`, or `{device, record}` (position in the readout). Quantities are named from the VIF: `energy` (kWh), `volume` (m³), `mass` (kg), `power` (kW), `volume_flow` (m³/h), `mass_flow`, `flow_temperature`, `return_temperature`, `external_temperature` (°C), `temperature_difference` (K), `pressure` (bar), `voltage` (V), `current` (A), `on_time`, `operating_time` (s), `date`, `datetime`, `fabrication_no`, `error_flags`, `remaining_battery_days`, …; values are scaled to those units whatever the meter's own exponent.

**Behaviour**: each scan (default 60 s) every meter is selected (secondary addressing), reset (SND_NKE) and read with REQ_UD2, toggling FCB while the meter signals more records (DIF 1F). No answer → the meter is unreachable (24); a garbled answer (several meters at one address) → `PROTOCOL_ERROR`. **Browse**: `""` → meters plus two bus searches: `scan:primary` (SND_NKE to each address) and `scan:secondary` (wildcard selection, digit by digit); found meters come with a `device_entry` to add them; `<device>` → its records with quantity, unit and sample. **Allowed requests**: `SND_NKE`, `REQ_UD2`, `SELECT`, `DESELECT` (12 rule 7). **Forbidden**: application reset, data write (SND_UD CI 0x51), baud-rate and address changes, every other SND_UD.

### 15.31 Wireless M-Bus — type `wmbus`

Water, heat, gas and electricity meters and heat cost allocators that transmit wireless M-Bus (EN 13757-4, OMS 4; modes T1, C1, S1), received by an IMST iM871A / iU891A or Amber AMB8465 USB stick (local or shared over TCP), or by any gateway that forwards telegrams as hex lines (`raw`).

**connection**: `{receiver (imst|amber|raw), transport, host, port, serial (57600 for IMST, 9600 for Amber), link_mode (T1|C1|C1+T1|S1), configure_receiver (true), devices[]}`; each device `{id, name, meter_id (8 digits), key_ref? (AES-128, 32 hex digits), silence_s (900)}`.

**address**: as 15.30.

**Behaviour**: telegrams are decoded through the link layer, the extended link layer (CI 0x8C) and the authentication and fragmentation layer (CI 0x90), with security mode 5 (AES-128-CBC with the IV from address and access number) or mode 7 (AES-128-CBC with keys derived by CMAC from the message counter, and the AFL MAC checked). Repeated copies of one telegram (repeaters) are published once. A configured meter not heard for `silence_s` becomes unreachable (24). A telegram that cannot be decrypted (no key, wrong key, bad MAC) → the meter's state is `AUTH_FAILED`. Meters heard but not configured are listed (manufacturer, medium, RSSI, encrypted or not) and never published. **Browse**: `""` → configured meters and meters heard (with a `device_entry`); `<device>` → the records of its latest telegram. `test_connection`: opens the receiver, sets its link mode, listens 8 s and reports each configured meter (heard, decrypted, records, RSSI). **Allowed requests**: `RECEIVER_SETUP` (12 rule 7), `RECEIVE`. **Forbidden**: transmitting to meters (installation, access, data requests to bidirectional meters).

### 15.32 HART — type `hart`

Field instruments (pressure, temperature, flow, level, analyzers, valve positioners read only) that speak HART 5, 6 or 7 (FieldComm Group HCF_SPEC-127 universal and HCF_SPEC-151 common-practice commands). Three ways in: **HART-IP** (HCF_SPEC-085, UDP or TCP port 5094) to an instrument with an Ethernet port, a WirelessHART gateway, a HART multiplexer or an I/O system; **sub-devices** behind such a gateway, by unique address through the gateway's session (commands 74 / 84) or by I/O card and channel with command 77; and a **HART FSK modem** on a serial port (1200 baud 8O1, or a transparent serial-to-Ethernet gateway), point to point or multidrop by polling address. The connector is always a primary master.

**connection**: `devices[]`, each:

| Field | Default | Notes |
|---|---|---|
| `id`, `name` | — | |
| `transport` | `hartip` | `hartip` (`host`, `port` 5094, `protocol` `udp`/`tcp`, `inactivity_ms` 60000: the session's inactivity timer, kept with Keep Alive at a third of it) or `serial` (`serial`: device, baud 1200, parity odd; `preambles` 5; `rts_control` for half-duplex modems that need RTS to transmit) |
| `polling_address` | 0 | 0–63; on a multidrop line each instrument has its own |
| `via`, `unique_id` | — | a sub-device: `via` names the gateway or I/O-system device, `unique_id` is its 5-byte unique address in hex (expanded device type + device id, from browse) |
| `card`, `channel` | — | for an I/O system that routes by card and channel: the request is wrapped in command 77 |

**address**: `{device, variable (pv), code?}`. `variable`: `pv`, `sv`, `tv`, `qv` (command 3, with their units from HART common table 2), `loop_current` (mA), `percent_range` (command 2), `device_variable` with `code` (0–255; command 9 on HART 6 and 7 with the variable's own status and time; command 33 is not used) and `device_status` (the field device status byte as an integer).

**Behaviour**: the first contact reads command 0 (identity: manufacturer, device type, revision, unique id, configuration change counter), then each scan (default 5 s) reads command 3 (plus 2 and 9 when points need them). Quality: a device malfunction bit → 12 with event `hart.malfunction` (high; `hart.malfunction_cleared` when it clears); loop current fixed → 216, saturated → 84; PV / non-PV out of limits → 84; command 9 status: process data bad → 0, poor accuracy → 80, fixed → 216, limited → 84. A changed configuration change counter raises `hart.config_changed` (medium) with the old and new value. Response codes: command not implemented → `OP_UNSUPPORTED`, busy or delayed response (32–34) → retried, then `DEVICE_BUSY`, invalid selection of a command-9 code → that point 4 `NOT_FOUND` (the other codes are retried one by one). No answer → the device is unreachable (24); a gateway that answers but a sub-device that does not → only the sub-device is unreachable.

**Browse**: `""` → devices; `<device>` → its variables with units and samples (and, on HART 6 and 7, its device variables by command 9, up to 16); `subdevices:<gateway>` → the sub-devices the gateway lists (command 74 then 84 for each index) with a `device_entry` to add each; `scan:<serial device>` → polling addresses 0–15 on the line (command 0), each found instrument with a `device_entry`. `test_connection`: identity (manufacturer, model, HART revision, tag from command 13 / 20, unique id), PV and loop current.

**Allowed requests** (guard names): `SESSION_INITIATE`, `KEEP_ALIVE`, `SESSION_CLOSE` (12 rule 7) and `CMD_n` for the read commands 0, 1, 2, 3, 7, 8, 9, 11, 12, 13, 14, 15, 16, 20, 21, 48, 74, 77 (read commands only inside), 84. **Forbidden**: every other command — writes (6, 17, 18, 19, 22, …), range and damping changes (34, 35, 44), loop current fixing (40), trims (43, 45, 46), resets (42), burst mode setup (103–109), device-specific commands (128–253).

### 15.33 WITS level 0 — type `wits0`

The ASCII Wellsite Information Transfer Specification feed of a rig's electronic drilling recorder (EDR) or mud-logging unit: bit and hole depth, hookload, WOB, RPM, torque, standpipe pressure, pump strokes, pit volumes, gas. Each data block is framed by `&&` and `!!` lines; each line is a four-digit item code (record and item, e.g. `0108` bit depth) followed by the value. Feeds without the framing are read line by line.

**connection**: `{mode (client|listen|serial), host, port, bind_address, bind_port, allowed_senders[], serial (9600 8N1), heartbeat_s (0 = off), silence_s (60), use_block_time (false), time_zone}`. `client` connects to the EDR's TCP port; `listen` waits for the EDR to connect (2 rule 4: only from `allowed_senders`, one feed at a time); `serial` reads an RS-232 line or a transparent gateway.

**address**: `{item}` — the four-digit item code. Numbers are read as decimals; `-999.25` and empty values are "absent" (no value published). Item names and units of record 1 (time-based drilling) are shown in browse.

**Behaviour**: every block publishes the configured items it carries, time-stamped at reception, or with the block's own date and time (items 0105 YYMMDD and 0106 HHMMSS, in `time_zone`) when `use_block_time` is set. No block for `silence_s` → the feed is unreachable (24) and a client reconnects. **Browse**: the items heard (from the running source, or by listening `listen_s` seconds) with names, units and samples. `test_connection`: connects (or waits for the EDR), reports blocks, items and the peer. **Allowed requests**: `CONNECT`, `RECEIVE`, `HEARTBEAT` (12 rule 7). **Forbidden**: sending any data block.

### 15.34 WITSML 1.4.1.1 — type `witsml`

Drilling data in a WITSML store (Energistics WITSML 1.4.1.1, also 1.3.1.1) through the SOAP Store API (WMLS): the rig contractor's or service company's server, the mud logger's, an operator's aggregator. Logs (time- or depth-indexed curves) are read; other objects are browsed only.

**connection**: `{url, version (1.4.1.1), username, password_ref (Basic authentication), verify_tls (true), ca_ref, max_rows (10000), max_requests (20), devices[]}`; each device is a log: `{id, name, uid_well, uid_wellbore, uid_log, backfill_h (24)}`.

**address**: `{device, mnemonic}` — a curve of the log; `@index` is the log's index curve (time or depth).

**Behaviour**: on start the connector reads the log header (`returnElements=header-only`: index type, curves, units). Each scan (default 10 s) a **time-indexed** log is read with `WMLS_GetFromStore` and `returnElements=data-only` from the newest row the connector has (kept in `/data`; the first read goes `backfill_h` back) to now, at most `max_rows` rows per request; result 2 (partial) is followed from the last row returned, up to `max_requests` requests per scan. Rows are published as records (7.2 rule 6) with the row's time. A **depth-indexed** log publishes its newest row, time-stamped at reception. Errors: HTTP 401 → `AUTH_FAILED`; certificate → `TLS_FAILED`; no such log (-433 and similar) → the device's points 4 `POINT_NOT_FOUND`; a SOAP fault → `PROTOCOL_ERROR`. A mnemonic not in the header → that point 4 `NOT_FOUND`.

**Browse**: `""` → wells; `<uid_well>` → wellbores; `<uid_well>/<uid_wellbore>` → logs with index type and a `device_entry`; `<device>` → curves with units. `test_connection`: `WMLS_GetVersion`, `WMLS_GetCap` (server name, vendor, supported objects) and each log's header. **Allowed requests**: `WMLS_GetVersion`, `WMLS_GetCap`, `WMLS_GetFromStore`. **Forbidden**: `WMLS_AddToStore`, `WMLS_UpdateInStore`, `WMLS_DeleteFromStore`.

### 15.35 ETP 1.2 — type `etp`

Real-time channels from an Energistics Transfer Protocol 1.2 store over WebSocket (`wss://`, subprotocol `etp12.energistics.org`, binary Avro messages): WITSML 2.0 stores, rig-site aggregators, RESQML / PRODML stores, OSDU real-time services.

**connection**: `{url, auth (basic|bearer|none), username, password_ref, token_ref, verify_tls (true), ca_ref, dataspace_uri?, devices[]}`; each device is a data object: `{id, name, uri (eml:///…Log or ChannelSet), backfill_h (24)}`.

**address**: `{device, mnemonic}` — a channel of the data object.

**Behaviour**: the connector opens a session (RequestSession / OpenSession, as customer of Discovery (3) and ChannelSubscribe (21)), finds the channels of each data object (`GetResources`, then `GetChannelMetadata`) and subscribes to the configured channels (`SubscribeChannels`) from the last index it published (kept in `/data`; the first subscription goes `backfill_h` back on time-indexed channels). `ChannelData` rows are published as records with the channel's own time; depth-indexed channels publish their new rows time-stamped at reception. The connector answers the store's Ping with Pong (and WebSocket pings itself); a closed socket or session reconnects with back-off and resubscribes from the marks. `SubscriptionsStopped` raises `etp.subscription_stopped` (medium) and resubscribes; a refused subscription → `etp.subscribe_refused` (medium) and those points 4. Errors: HTTP 401 / ProtocolException EAUTHORIZATION_* → `AUTH_FAILED`; ENOT_FOUND / EINVALID_URI → the device's points 4 `POINT_NOT_FOUND`; other ProtocolExceptions → `PROTOCOL_ERROR`. A channel not in the metadata → that point 4 `NOT_FOUND`.

**Browse**: `""` → data objects under `dataspace_uri` (or the default dataspace) with a `device_entry`; `<device>` → its channels with units and index kind. `test_connection`: the server's application name and version, supported protocols, and each device's channels. **Allowed requests** (message names): `RequestSession`, `CloseSession`, `Ping`, `Pong`, `Acknowledge`, `GetResources`, `GetChannelMetadata`, `SubscribeChannels`, `UnsubscribeChannels`, `GetRanges`, `CancelGetRanges`. **Forbidden**: every Store (4), ChannelDataLoad (22), Transaction (18) and DataArray put message, `PutGrowingDataObjects…`, and acting as a producer of any protocol.

### 15.36 OPC Classic (DA / HDA) — type `opcda`

OPC Data Access 2.05a / 3.0 and OPC Historical Data Access 1.20 servers over COM/DCOM: DCS and SCADA OPC servers, PLC drivers (Kepware, Matrikon, RSLinx…), historians that offer OPC HDA. Runs in the Opcare edge bridge on Windows (2 rule 8); the source's `edge_id` names the bridge (6 rule 9).

**connection**: `{server_progid | server_clsid, host? (remote computer over DCOM; empty = local), hda_progid | hda_clsid?, read_source (cache|device), update_rate_ms?, locale_id (1033), hda_scan_ms (60000), hda_backfill_h (24), hda_max_values (10000), hda_max_requests (20)}`.

**address**: `{item_id, access_path?, source (da|hda)}`.

**Behaviour**: **DA**: the connector creates one group (no callbacks), adds the configured items (rejected items → 4 `NOT_FOUND` with the server's error text, listed in `test_connection`), and every scan (default 1 s) reads them with `IOPCSyncIO::Read` from cache (or device when `read_source` is `device`), with the server's time stamp. The OPC quality word maps directly to the codes of section 8 (good 192, local override 216, uncertain 64–84, bad 0–28; not connected → 24, sensor failure → 12; the limit bits are dropped). Server status (`GetStatus`) is read on connection and every 30 s: a state other than running raises `opcda.server_state` (medium; low when it is running again). **HDA**: `ReadRaw` from the last time stamp the connector has (kept in `/data`; the first read goes `hda_backfill_h` back) to now, at most `hda_max_values` per request, following `OPC_S_MOREDATA`; values are published as records with their own time and quality. COM errors: class not registered / access denied → `CONN_REFUSED` / `AUTH_FAILED` with the HRESULT text; RPC server unavailable → `CONN_CLOSED`. On a computer that is not Windows the connector answers `OP_UNSUPPORTED` ("runs in the OPC Classic bridge").

**Browse**: `da` → the server's address space (`IOPCBrowseServerAddressSpace`, branches and leaves; leaves with data type, access rights, a sample and an `address`); `da/<branch>/…` → deeper; `hda` → the HDA server's browser when it has one. `test_connection`: vendor, version, state, start and current time, group update rate, items accepted and rejected; HDA status and item handles. **Allowed requests** (guard names): `CONNECT`, `STATUS`, `ADD_GROUP`, `ADD_ITEMS`, `REMOVE_ITEMS`, `REMOVE_GROUP`, `SYNC_READ`, `BROWSE`, `PROPERTIES`, `HDA_CONNECT`, `HDA_STATUS`, `HDA_HANDLES`, `HDA_RELEASE`, `HDA_READ_RAW`, `HDA_BROWSE`. **Forbidden**: `IOPCSyncIO::Write`, `IOPCAsyncIO2/3::Write`, `WriteVQT`, item deadband and sampling writes to the server, HDA `Insert` / `Replace` / `InsertReplace` / `DeleteRaw` / `DeleteAtTime`, annotations and playback. The connector's COM interface declarations hold no Write method (the slot is declared `_never_Write`).

### 15.37 CAN bus: SAE J1939, DBC signals, CANopen — type `can`

Engines, gensets, trucks, buses, construction and agricultural machines, mobile hydraulics, battery systems and drives on a CAN bus. Adapters (`adapter`): `socketcan` (a Linux CAN interface of the edge node, `interface`), `slcan` (Lawicel ASCII adapters such as CANable or CANUSB, on a serial port or a TCP port), `canet` (CAN-to-Ethernet gateways with 13-byte binary frames, TCP or UDP: USR-CANET200, ZLG CANET, Waveshare and similar) and `ydraw` (Yacht Devices RAW). `bitrate` (250000 for J1939) is set on SLCAN adapters; other adapters keep their own.

**connection**: adapter fields as above (`transport`, `host`, `port`, `local_port` for UDP, `serial`), `listen_only`, `own_address` (249), `request_pgns[]` (`{pgn, device?, interval_s (60)}`), `sdo_timeout_ms` (1000), `stale_s` (10), `devices[]`: `{id, name, kind (j1939 | canopen | frames), source_address (J1939; omitted = any source), node_id (CANopen 1–127), silence_s (10)}`.

**address**, by kind of device:
- J1939: `{device, spn}` for the built-in parameters (engine speed 190, coolant 110, oil pressure 100, fuel rate 183, hours 247, fuel used 250, vehicle speed 84, fuel level 96, battery 168, boost 102, generator voltage 2440 / frequency 2436 / current 2448 / power 2452 and others; J1939-71 positions and scaling), or `{device, pgn, start_bit, length, factor, offset, signed}` for any other parameter, or `{device, dm1: active_count | dtcs | lamp_mil | lamp_red | lamp_amber | lamp_protect}`;
- CAN signals (DBC): `{device, can_id, extended, start_bit, length, byte_order (little_endian | big_endian, DBC bit numbering), signed, factor, offset}`, with `mux_start_bit`, `mux_length`, `mux_value` for a multiplexed signal. A DBC file is imported into points by browse path `dbc` (`args.dbc` = the file's text); the configuration never refers to the file;
- CANopen: `{device, pdo (1–4), start_bit, length, signed, float}` (a TPDO, little endian), `{device, index, subindex, data_kind (u8 … f64, string)}` (read with SDO upload every 5 scans, or the point's `scan_ms`), `{device, field: state}` (from heartbeats).

**Behaviour**: frames are decoded as they arrive (J1939 transport protocol BAM reassembled; CMDT is not used); every scan (default 1 s) the newest value of each point is published with its frame's reception time, once per new frame; a value whose frame stopped coming for `stale_s` is republished once as 68 with flag `STALE`. J1939 "not available" values → 4 `NOT_AVAILABLE`; "error" values → 12 `SENSOR_ERROR`. A device not heard for `silence_s` is unreachable (24). DM1 changes raise `j1939.dtc_active` (medium; high with the red stop or protect lamp) and `j1939.dtc_cleared` (info); CANopen emergency messages raise `canopen.emcy` (medium) or `canopen.emcy_cleared`; a node's state change raises `canopen.state`, a boot-up `device.restart`. SDO aborts: object or sub-index missing → 4 `NOT_FOUND`; write-only → 4 `ACCESS_DENIED`.

**Browse**: `""` → devices and `heard`; `heard` → J1939 source addresses and CANopen nodes on the bus (each with a `device_entry`) and other identifiers; `<j1939 device>` → the built-in parameters it sends, with samples and units, DM1 fields, and other PGNs; `<canopen device>` → state, identity and version objects (0x1000, 0x1008–0x100A, 0x1018), and the TPDO mappings (0x1A00–0x1A03) as PDO points with samples; `<frames device>` → identifiers heard; `dbc` → the signals of a DBC file. `test_connection`: listens `test_listen_s` (3) and reports, per device, what was heard (PGNs and fault count; CANopen state, PDOs, and name and vendor read by SDO when SDO is in use). **Allowed requests** (guard names): `REQUEST_PGN`, `ADDRESS_CLAIM`, `SDO_UPLOAD` (12 rule 7). **Forbidden**: everything else — NMT, SYNC, SDO download, RPDOs, J1939 commands (TSC1 …), DM3 / DM11 (clearing faults), any proprietary frame.

### 15.38 NMEA 2000 — type `nmea2000`

A vessel's (or an offshore platform's, a crane's, a buoy's) NMEA 2000 network through a gateway: `ydraw` (Yacht Devices YDWG / YDEN RAW over TCP or UDP), `actisense` (NGT-1 / NGX, BST binary, serial or TCP), `canet`, `slcan` or `socketcan` (15.37 adapters). Fast packets are reassembled.

**connection**: adapter fields, `configure_gateway` (true: Actisense "receive all"), `allow_requests` (false), `own_address` (252), `silence_s` (10), `stale_s` (10), `test_listen_s` (4).

**address**: `{pgn, field, instance?, source?, match?}` for the built-in PGNs — 126992 system time, 127245 rudder, 127250 heading, 127257 attitude, 127488 / 127489 engine (rapid / dynamic), 127501 switch bank, 127505 fluid level, 127508 battery, 128259 speed, 128267 depth, 129025 / 129026 / 129029 position, COG / SOG, GNSS, 130306 wind, 130310 environment, 130312 / 130314 / 130316 temperature and pressure, 126996 product information, 60928 address claim — with values in degrees, °C, kPa, knots, hours; `instance` picks one engine, tank, battery or sensor; `match` compares other fields (e.g. `{"fluid_type": "fuel"}`). Any other PGN: `{pgn, start_bit, length, factor, offset, signed, source?}`.

**Behaviour**: as 15.37: the newest value every scan with its reception time; "not available" fields → 4 `NOT_AVAILABLE`; a stopped PGN → 68 `STALE`; no message for `silence_s` → the device `network` is unreachable. **Browse**: `pgns` → PGNs heard by instance, `pgn:<n>[:<instance>]` → fields with samples and units, `devices` → devices on the network from address claims and product information (an ISO request first when `allow_requests`). **Allowed requests**: `ISO_REQUEST`, `ADDRESS_CLAIM`, `RECEIVER_SETUP` (12 rule 7). **Forbidden**: every command or group function (126208), every other transmission.

### 15.39 AIS — type `ais`

AIS (ITU-R M.1371) from a receiver or transponder over NMEA 0183 sentences (!AIVDM, !AIVDO for the own ship): `mode` `client` (connect to the receiver's or a data service's TCP port), `udp` (listen on `bind_port` for `allowed_senders`) or `serial` (38400 baud by default). Message types 1–3, 4, 5, 18, 19, 21 and 24 are read; multi-sentence messages are joined; sentences with a wrong checksum are counted and dropped.

**connection**: mode fields, `test_listen_s` (10), `devices[]`: `{id, name, kind (vessel | receiver), mmsi (vessels), silence_s (600; 60 for the receiver)}`.

**address**: `{device, field}`; vessel fields `latitude`, `longitude`, `sog` (kn), `cog`, `heading`, `rot`, `nav_status`, `name`, `callsign`, `imo`, `ship_type`, `destination`, `eta`, `draught` (m), `length`, `beam`, `class`, `aid_type`, `off_position`, `utc`; receiver fields `vessels` (heard in the last 10 minutes), `messages_per_min`, `bad_sentences`.

**Behaviour**: a vessel's values are published when one of its messages arrives, time-stamped at reception; first reception raises `ais.vessel_heard`; not heard for `silence_s` → unreachable (24). **Browse**: `""` → configured devices and every vessel, base station and aid to navigation heard, with a `device_entry`; `<device>` → its fields with samples. **Allowed requests**: `CONNECT`, `RECEIVE`. **Forbidden**: sending anything (no !AIVDM transmission, no receiver configuration).

### 15.40 Teltonika trackers — type `teltonika`

Teltonika FMB / FMC / FMM / FMT trackers in vehicles, trucks, gensets, machines and containers push AVL data (Codec 8 and 8E) to a TCP port of the edge node (2 rule 4). Each configured tracker is a device recognised by its IMEI.

**connection**: `{bind_address, bind_port (5027), allowed_networks[] (CIDR), session_timeout_s (600), test_listen_s (20), devices[]: {id, name, imei (15 digits), silence_s (900)}}`.

**address**: `{device, field}` with `latitude`, `longitude`, `altitude`, `angle`, `satellites`, `speed` (km/h), `priority`; or `{device, io, factor?, offset?, signed?}` for an IO element (built-in scaling for the common FMB IDs: 239 ignition, 240 movement, 66 external voltage, 67 battery voltage, 16 odometer, 24 speed, 72 / 73 temperatures, 85 RPM, 89 fuel level, 110 fuel rate, 113 battery level …; variable-length elements as hex text).

**Behaviour**: each record is published with its own time as a record (7.2 rule 6), so records buffered on the tracker while it was out of coverage arrive later and keep their time; a record without a GPS fix gives the GPS points 64 `NO_GPS_FIX`. Event records raise `teltonika.alarm`, `teltonika.crash` (high), `teltonika.jamming`, `teltonika.towing`, `teltonika.unplug`, `teltonika.overspeeding` (medium). A packet with a wrong CRC is acknowledged with 0 (the tracker resends it) and raises `teltonika.bad_packet`. A tracker silent for `silence_s` is unreachable. **Browse**: `""` → configured trackers (connected, last record) and refused IMEIs with a `device_entry`; `<device>` → GPS fields and the IO elements of its last record with names, units and samples. `test_connection`: with the source running, each tracker's session and last record; before saving, it listens `test_listen_s` seconds for the trackers. **Allowed requests**: `IMEI_REPLY`, `RECORDS_ACK` (12 rule 6). **Forbidden**: Codec 12 / 13 / 14 commands, every other transmission.

### 15.41 OCPP read-only proxy — type `ocpp`

EV chargers (OCPP 1.6J and 2.0.1 over WebSocket) are pointed at the edge node — `ws(s)://<edge>:<bind_port>/<path_prefix>/<ChargePointId>` — instead of their central system, and the connector forwards them to it (12 rule 8). Each configured charger is a device recognised by its charge point id (the last path segment, URL-decoded).

**connection**: `{bind_address, bind_port (9000), path_prefix (""), server_tls?: {cert_ref, key_ref}, upstream: {url (ws:// or wss://, the CSMS's base URL; the charge point id is appended), tls?: {ca_cert_ref, client_cert_ref, client_key_ref, insecure_skip_verify}, forward_authorization (true), connect_timeout_ms (10000)}, unknown_chargers (forward | refuse; forward), allowed_networks[], test_listen_s (30), devices[]: {id, name, charge_point_id, silence_s (900)}}`. Security profiles 1 and 2 (Basic authentication, TLS) pass through: the charger's `Authorization` header goes to the CSMS unchanged; with profile 3 the CSMS sees the proxy's client certificate (`upstream.tls`), not the charger's.

**address**: `{device, connector?, field}` or `{device, connector?, measurand, phase?, location?, factor?, offset?}`. `connector` is the 1.6 connectorId or the 2.0.1 EVSE id (default 1; 0 = the station and its main meter). Fields: `status` (1.6 ChargePointStatus, 2.0.1 ConnectorStatus), `error_code` (1.6), `charging`, `transaction_id`, `session_energy` (Wh since the session's start register), `session_duration` (s), and per charger `online`, `vendor`, `model`, `serial`, `firmware`, `boot_reason` (2.0.1). Measurands are those of OCPP (`Energy.Active.Import.Register` by default, `Power.Active.Import`, `Current.Import`, `Voltage`, `SoC`, `Temperature`, …), matched on phase (none = the total) and location (default `Outlet`); values are converted to Wh, W, A, V, var, varh, Hz, %, °C (1.6 `unit`, 2.0.1 `unitOfMeasure` with its multiplier). Signed meter values are not decoded.

**Behaviour**: values come from the charger's messages and the CSMS's answers (StartTransaction's transaction id): BootNotification, StatusNotification, MeterValues, Start / StopTransaction (1.6), TransactionEvent (2.0.1). Meter values carry the charger's timestamp and are published as records (7.2 rule 6), so values a charger buffered while offline keep their time. A charger that disconnects, or sends nothing for `silence_s`, is unreachable (24). Events: `ocpp.connected` / `ocpp.disconnected`, `ocpp.boot`, `ocpp.fault` (high, a connector Faulted), `ocpp.transaction_started` / `ocpp.transaction_refused` / `ocpp.transaction_ended` (with energy, never the ID tag), `ocpp.csms_request` (info: the CSMS sent a request that changes the charger or a session — remote start / stop, reset, configuration or variables (key names only, never values), availability, unlock, firmware, charging profiles, local list, reservation, certificates), `ocpp.notify_event` (2.0.1 NotifyEvent alerts), `ocpp.firmware_status`, `ocpp.upstream_failed` (medium). Chargers that are not configured are forwarded (or refused) and listed in browse, never published. **Browse**: `""` → configured chargers (connected, OCPP version, vendor, model, firmware, connectors) and unknown charge point ids seen, with a `device_entry`; `<device>` → charger fields, then per connector the fields and every measurand / phase / location received, with samples. `test_connection`: the CSMS's address by TCP (and TLS) only — never a WebSocket, so the CSMS sees no fake charger; then, with the source running, each charger's session; before saving, a temporary proxy on `bind_port` for `test_listen_s` seconds. **Allowed requests**: `UPSTREAM_CONNECT`, `FORWARD` (12 rule 8). **Forbidden**: every OCPP message of the connector's own.

### 15.42 SunSpec — type `sunspec`

Solar inverters, battery systems, meters, trackers and other DER that publish SunSpec information models over Modbus (`transport` `tcp` or `rtu`, as 15.1). Model definitions are those of the SunSpec Alliance (Apache-2.0), built into the connector.

**connection**: `{transport (tcp), host, port (502), serial, devices[]: {id, unit_id, name, base_address? (0 | 40000 | 50000)}, max_registers_per_read (125), inter_request_delay_ms}`.

**address**: `{device, model, point, instance? (1)}` — `model` the SunSpec model id (1 common, 101–103 inverters, 111–113, 120–126, 160 MPPT, 201–204 / 211–214 meters, 302–308 irradiance and environment, 401–404 strings, 501–502 panels, 701–714 DER, 802–803 batteries …), `point` the point name, with repeating groups as `group[n].Point` (e.g. `module[2].DCW` in model 160) and nested groups as `curve[1].pt[3].V`; `instance` picks the second model of the same id on one device.

**Behaviour**: at connection, and again whenever a model is not where it was ('firmware update', event `sunspec.map_changed`), the connector finds `SunS` at the configured base address or at 40000, 0 and 50000, and walks the model chain to the end marker (0xFFFF). Every scan reads whole models (in reads of at most `max_registers_per_read`), so scale factors (`sunssf` points, from the same group or an enclosing one) come from the same reading as their values. Values are published scaled; enumerations as their number (`int`, `enum`) or symbol name (`string`); bit fields as their number (`int`) or the names of the set bits, comma-separated (`string`). A point whose value or scale factor is "not implemented" (0x8000, 0xFFFF, 0x80000000, NaN, accumulator 0 …) → 4 `NOT_IMPLEMENTED`; a model the device does not have → 4 `MODEL_NOT_FOUND`; Modbus exceptions and timeouts as 15.1. **Browse**: `""` → devices; `<device>` → the models found (id, name, instance, address, length); `<device>/<model>.<instance>` → every point with name, unit, sample, "not implemented" and read-write points marked (they are only read). `test_connection`: discovery per device, with manufacturer, model, serial and version from model 1 and the models the points need but the device lacks. **Allowed requests**: `FC3` (read holding registers). **Forbidden**: every write, including to control models (123, 704 …).

### 15.43 Flow collector (NetFlow, IPFIX, sFlow) — type `flow`

Routers, switches, firewalls and load balancers export traffic summaries over UDP: NetFlow v5 and v9 (RFC 3954), IPFIX (RFC 7011, with enterprise and variable-length fields) and sFlow v5 (flow samples with the sampled packet headers, and interface counters). One collector receives all of them (2 rule 4); each configured exporter is a device.

**connection**: `{bind_address ("0.0.0.0"), bind_port (2055), sflow_port?, window_s (60), top_n (5), test_listen_s (10), devices[]: {id, name, host (IP or CIDR), source_id? (NetFlow v9 source id / IPFIX observation domain / sFlow agent, when several share an address), sampling_rate? (overrides what the exporter announces), silence_s (120)}}`.

**address**: `{device, metric, filter?, top_n?}` with `metric` `bytes_per_s`, `bits_per_s`, `packets_per_s`, `flows_per_s`, `conversations` (distinct src/dst/protocol/ports), or `top_sources`, `top_destinations`, `top_conversations`, `top_ports` (text: the `top_n` largest by bytes over the window, `10.0.0.5=12.4 Mbit/s; …`); `filter` `{protocol (tcp | udp | icmp | number), src, dst, host (either side; IP or CIDR), port, src_port, dst_port, in_interface, out_interface, interface}`. Or `{device, interface, counter}` for sFlow interface counters: `in_bps`, `out_bps`, `in_pps`, `out_pps`, `in_utilization`, `out_utilization` (% of the interface speed), `in_errors`, `out_errors`, `in_discards`, `out_discards` (per second), `status` (`up` / `down`), `speed` (bit/s).

**Behaviour**: templates (v9, IPFIX, including options templates that announce the sampling interval) are kept per exporter and observation domain; data records that arrive before their template are counted (`no_template`) and dropped until the template comes. Byte and packet counts are multiplied by the sampling rate (configured, announced by options data, or the sFlow sample's own). Rates are averages over the last `window_s` seconds, computed every `default_scan_ms`; counters from sFlow become rates from consecutive samples (wraps of 32-bit counters handled). An exporter silent for `silence_s` is unreachable (24). Datagrams from addresses that are not configured are dropped, counted and listed in browse with a `device_entry`. **Browse**: `""` → configured exporters (last datagram, protocol and version, templates, sampling) and unknown exporters; `<device>` → metrics, the services and interfaces seen, with samples. `test_connection`: with the source running, each exporter's last datagram; before saving, a temporary socket on the ports for `test_listen_s` seconds. **Allowed requests**: `RECEIVE`. **Forbidden**: every transmission (the collector sends nothing).

### 15.44 WebSocket APIs — type `websocket`

Live JSON feeds pushed over WebSocket (RFC 6455): cloud and vendor platforms, IoT hubs, energy-market and weather streams, building and fleet systems, SCADA web gateways. One device, `server`.

**connection**: `{url (ws:// or wss://), headers{} (no Authorization), subprotocol?, auth (none | basic | bearer | api_key), username, password_ref, token_ref, api_key_name, api_key_ref, api_key_in (header | query), tls?, subscribe[] (≤ 10 fixed messages, 12 rule 9), split_arrays (true), ping_s (30), silence_s (60), connect_timeout_ms (10000), test_listen_s (10), time_zone ("UTC")}`.

**address**: `{pointer, time_pointer?, match?: [{pointer, equals}]}` — JSON pointers (15.12, with `[key=value]` segments for arrays). A point takes its value from every message that matches all its `match` conditions and has the pointer; with `time_pointer`, the message's time (ISO 8601 or Unix seconds / milliseconds) is the value's `ts`.

**Behaviour**: after the handshake the subscribe messages are sent once (secrets filled in) and then the connector only receives. A message that is a JSON array is split into its elements (`split_arrays`); text that is not JSON is counted and ignored. Pings every `ping_s` when the feed is quiet; no message for `silence_s` → unreachable (24) and reconnection with back-off (13), subscribe messages again. **Browse**: messages seen in the last few seconds grouped by their kind (the first of `type`, `event`, `channel`, `topic`, `kind`, `msgType`, `op`, `stream`, `e`), e.g. `kind:/type=telemetry`; a kind → its leaves with samples and the `match` that selects it. `test_connection` opens its own short connection (subscribe messages included) and reports the kinds received and how many points were found. **Allowed requests**: `CONNECT`, `SUBSCRIBE`, `PING` (12 rule 9). **Forbidden**: every other message.

### 15.45 gRPC (gNMI and generic services) — type `grpc`

gRPC over HTTP/2 (TLS with ALPN `h2`, or cleartext HTTP/2 with prior knowledge), with Opcare's own HTTP/2, HPACK, protobuf and reflection code. One device, `server`. Two modes:

- `gnmi` — streaming telemetry from network devices (switches, routers, firewalls, optical, 5G and Wi-Fi gear, industrial switches that speak gNMI) with OpenConfig or vendor YANG paths (gNMI 0.7–0.10).
- `generic` — any gRPC service that offers server reflection (`grpc.reflection.v1`, else `v1alpha`): MES, robot, vision, AI inference, cloud and vendor services. Requests are built from the configuration, responses decoded with the descriptors the server sends.

**connection**: `{mode (gnmi), host, port, tls?: {enabled, ca_cert_ref, client_cert_ref, client_key_ref, insecure_skip_verify}, authority?, auth (none | password | bearer), username, password_ref, token_ref, metadata{} (fixed request metadata; not authorization), encoding (JSON_IETF | JSON | PROTO | ASCII; gnmi), gnmi_method (subscribe | get), data_type (ALL; for Get), target? (gNMI prefix target), updates_only (false), silence_s (0 = off), call_timeout_ms (10000)}`. `password` sends gNMI's `username` / `password` metadata; `bearer` sends `authorization: Bearer …`.

**address** — one of:

- gnmi: `{path, mode? (sample | on_change | target_defined), sample_interval_ms? (else the point's scan), rate? (false), rate_factor? (1)}` — `path` in gNMI path notation, optionally with an origin: `openconfig:/interfaces/interface[name=Ethernet1]/state/counters/in-octets`. Keys are exact (no wildcards). With `rate`, the value is the per-second change of a counter between notifications (using the target's time stamps) times `rate_factor` (8 turns octets into bit/s); a counter that goes down (reset, wrap) skips one value.
- generic: `{method ("package.Service/Method"), request? ({…}, the request message as JSON), pointer}` — `pointer` a JSON pointer into the response (15.12, `[key=value]` segments for repeated messages). Responses are mapped as proto3 JSON: field names as in the `.proto`, enums as names, absent scalars as their defaults, maps as objects, `bytes` as base64, `google.protobuf.Timestamp` as ISO 8601 text, wrapper types as their value.

**Behaviour**: gnmi: `Capabilities` at connection (version, encodings; an encoding the target lacks falls back to JSON_IETF, JSON, PROTO); then one `Subscribe` (`STREAM`, one subscription per path, SAMPLE interval in ns, heartbeat for ON_CHANGE / TARGET_DEFINED when `silence_s` is set) or, with `gnmi_method: get`, a `Get` per scan class (paths the target refuses are asked for one by one, so they cannot spoil the rest). Notifications are flattened into leaves — prefix + path, JSON / JSON_IETF containers expanded, module prefixes dropped, keyed lists as `[name=…]` — and matched on the canonical path; values carry the notification's time stamp. `sync_response` raises `grpc.synced`. generic: methods are checked (12 rule 10) and described by reflection at connection; unary methods are called per scan class with one call per distinct request, server-streaming methods are called once and every message updates their points. gRPC status → quality: UNAUTHENTICATED / PERMISSION_DENIED → `AUTH_FAILED`, device unreachable; NOT_FOUND, INVALID_ARGUMENT, UNIMPLEMENTED → 4 (`PATH_NOT_FOUND` / `GRPC_NOT_FOUND` …); UNAVAILABLE or a lost connection → 24 and reconnection with back-off; a pointer the response lacks → 4 `POINTER_NOT_FOUND`. **Browse**: gnmi: a path (`""` = `/`) → its children by a `Get` (containers and keyed list entries as folders, leaves as variables with samples; counters suggested with `rate`). generic: `""` → services; `svc:<service>` → methods with their kind (unary, server-streaming …), request and response types and whether they may be read; `method:<service>/<method>` → calls it (with `request`, else an empty request) and lists the response's leaves. `test_connection`: gnmi — Capabilities and a Get of each point's path (`paths_found`); generic — the reflection version, services and the point methods checked. **Allowed requests**: `REFLECTION`, `GNMI_CAPABILITIES`, `GNMI_GET`, `GNMI_SUBSCRIBE`, `READ_METHOD` (12 rule 10). **Forbidden**: gNMI `Set`; any method that is not a read method; client-streaming and bidirectional methods.

### 15.46 MTConnect — type `mtconnect`

MTConnect (ANSI/MTC1.4, versions 1.1–2.x), with Opcare's own HTTP/1.1, multipart and XML handling. Two modes:

- `agent` (default) — the agent's REST interface (cppagent, MTConnect.NET, a machine's built-in agent): `probe` for the device model, `current` for a snapshot, then `sample` — a multipart long-poll stream (`interval`, `heartbeat`), or, with `streaming: false`, one `sample` request per scan from the last sequence.
- `adapter` — an SHDR adapter directly over TCP (port 7878), for machines that have no agent.

**connection**: `{mode (agent), url (agent: http(s)://host:5000/…), device? (name or UUID: only that device), streaming (true), interval_ms (1000), heartbeat_ms (10000), count (1000; sample size), auth (none | basic | bearer), username, password_ref, token_ref, tls?: {ca_cert_ref, insecure_skip_verify}, host, port (adapter; 7878), timeout_ms (10000), test_listen_s (3)}`.

**address** — one of:

- agent: `{device, data_item, entry?, cell?, field?}` — `data_item` the data item's `id` or else its `name` within the device (ids are preferred: names are not unique). `entry` (and `cell` for TABLE) picks one entry of a DATA_SET / TABLE representation; `field` for CONDITION: `level` (default), `message`, `native_code`, `active` (number of active conditions).
- adapter: `{key, kind? (value | condition | message | time_series | data_set | table), entry?, cell?, series? (last | mean | min | max), field?}` — `key` as the adapter sends it.

**Behaviour**: time stamps are the agent's (or the adapter's line time stamp); every observation of the stream is published, in sequence order. Values are published as the agent gives them: `UNAVAILABLE` → quality 0 `NOT_AVAILABLE` with no value; samples as numbers, events as text (or numbers for counts such as PART_COUNT, LINE_NUMBER); CONDITION as the worst active level — text `NORMAL` / `WARNING` / `FAULT` for string points, 0 / 1 / 2 for numeric points — with one event per change of a native code. TIME_SERIES publishes the last value (or `series` mean / min / max of the observation). The agent's `instanceId` is watched: when it changes (agent restarted, buffer lost) the connector reads `current` again and raises `mtconnect.agent_restarted`; a sequence the agent no longer has (`OUT_OF_RANGE`, a gap between `nextSequence` and the next `firstSequence`) is resumed from `current` and raises `mtconnect.gap` with the number of observations lost. A data item a point names that is not in the probe → quality 4 `POINT_NOT_FOUND`. HTTP 401 / 403 → `AUTH_FAILED`. Adapter mode answers nothing; it sends `* PING` every `heartbeat_ms` (or the period of the adapter's `* PONG <ms>`) and treats two missed PONGs as a lost connection. **Browse**: agent: `""` → devices; `<device>` and `<device>/<component>/…` → sub-components (Controller, Axes, Systems …) and the data items there, with category, type, units and the current value. adapter: listens `listen_s` seconds and lists the keys received with a sample and their kind. `test_connection`: agent — version, devices, number of data items, the device's availability, buffer size and the points found; adapter — lines received, PONG, keys. **Allowed requests**: `PROBE`, `CURRENT`, `SAMPLE`, `CONNECT`, `PING` (12 rule 11). **Forbidden**: HTTP PUT / POST to the agent; anything but `* PING` to an adapter.

### 15.47 IO-Link — type `iolink`

IO-Link devices (IEC 61131-9) read through their IO-Link master over Ethernet, with Opcare's own IODD and process-data decoding. One master per source; up to 64 devices, one per port. Two master interfaces:

- `json` (default) — the IO-Link Community's JSON integration (REST API v1 / v2, `…/iolink/v1`): masters from Balluff, SICK, Turck, Pepperl+Fuchs, Murrelektronik and others.
- `iotcore` — ifm IoT Core (AL13xx, AL14xx, AL19xx): JSON services by `POST` to the master's root.

**connection**: `{api (json), url, auth (none | basic), username, password_ref, tls?: {ca_cert_ref, insecure_skip_verify}, timeout_ms (5000), devices[{id, port, master? (1), name?, iodd_ref?}]}` — `iodd_ref` names a secret that holds the device's IODD (IODD 1.0.1 or 1.1 XML, from ioddfinder.io-link.com); secrets for IODDs may be up to 4 MiB.

**address** — one of:

- `{device, item}` — a process-data-in item named in the IODD (its `Name` text or its `id`, e.g. `Distance`, `TI_PDV1`); the value is decoded from the IODD's record layout and scaled with its gradient, offset and unit.
- `{device, bit_offset, bit_length?, type (uint | int | float32 | bool | string | octets), gradient?, offset?}` — raw decoding without an IODD; bit offsets as in IODDs (0 = least significant bit of the last byte).
- `{device, index, subindex?}` — an ISDU parameter read (e.g. 16 vendor name, 18 product name, 21 serial number, 0x24 device status); with an IODD the variable is decoded, else published as text or hex.
- `{device, status: true}` — the port status (`DEVICE_ONLINE`, `DEVICE_STARTING`, `COMMUNICATION_LOST`, `NOT_AVAILABLE` …, the IO-Link JSON API's names) as text.

**Behaviour**: each scan reads the process data in of every port that has points (IoT Core: one `getdatamulti` for all of them), the port status, and parameter points at their own scan rate. A port whose device is not online marks its device unreachable (`CONN_CLOSED`) and its points quality 24; process data that the device marks invalid → quality 64 `PD_INVALID` (value kept); data shorter than the item → 4 `PD_TOO_SHORT`; an IODD item that does not exist → 4 `ITEM_NOT_FOUND`. `test_connection` reads the master's identification and, for each configured device, compares the vendor and device ids with its IODD (a mismatch fails the test). **Browse**: `""` → configured devices as folders, plus ports with an unconfigured device (`port:<n>`: vendor id, device id, product name) or none; `<device id>` → its process-data items (from the IODD, else byte by byte), its standard parameters and the port status, with current values. **Allowed requests**: `GET` (JSON), `GETDATA`, `GETDATAMULTI`, `GETTREE`, `IOLREADACYCLIC` (IoT Core) (12 rule 11). **Forbidden**: process data out, parameter writes, system commands (`setdata`, `iolwriteacyclic`, PUT / POST on the JSON API), event subscriptions.

### 15.48 DATEX II — type `datex2`

Road traffic and travel information in DATEX II v2 (CEN/TS 16157, 2.x) and v3 (EN 16157, 3.x) from traffic centres and national access points, read by HTTP GET (gzip and deflate; ETag / If-Modified-Since, a 304 answer changes nothing). Elements are matched by local name and `xsi:type`, so both versions read the same way. Publications read: MeasuredDataPublication, ElaboratedDataPublication, MeasurementSiteTablePublication, SituationPublication, VmsPublication (others: test_connection names them, no values).

**connection**: `{feeds[{id, url, name?}] (1-20), auth (none | basic | bearer | header), username, password_ref, token_ref, header_name, header_value_ref, tls?: {ca_cert_ref, client_cert_ref, client_key_ref, insecure_skip_verify}, lang?, timeout_ms (30000), max_bytes (64 MiB), situation_events (true), max_events_per_poll (200)}`. Each feed is a device. Feeds are polled at the smallest `scan_ms` of their points, else `default_scan_ms` (typically 60000).

**address** — one of (`feed` optional: default the first feed):

- `{feed?, site, index?, quantity?, aggregate?}` — measured or elaborated data of a measurement site (`measurementSiteReference` id) or an elaborated location (elaboratedData id, else its predefined location id). `index` picks one measured value (a lane / vehicle class, per the site table); else `quantity` — `flow` (veh/h), `speed` (km/h), `occupancy` (%), `concentration` (veh/km), `travel_time` (s), `headway` (s), `status`, or the element name of a weather or other value (`airTemperature`, `windSpeed` …) — over all the site's values, combined by `aggregate` (`sum` for flow, `mean` for speed, occupancy and concentration, else `first`).
- `{feed?, situation: active | count | max_severity, record_type?}` — situation records (`active`: validityStatus `active`, or definedByValidityTimeSpec within its overall period); `max_severity` 0 none … 4 highest.
- `{feed?, vms_unit, vms? (1), field: text | working}` — a message sign: the displayed text (lines ` / `, pages ` || `) or vmsWorking.

**Behaviour**: time stamps are the publisher's (measurementTimeDefault, measurementOrCalculationTime). `dataError` true, or a negative speed or travel time → that value is an error: all values in error → quality 0 `DATA_ERROR`; some → the rest combined, quality 64 `PARTIAL`. A site or sign not in the publication → 4 `SITE_NOT_FOUND` / `VMS_NOT_FOUND`. HTTP 401 / 403 → `AUTH_FAILED`; 404 → `ADDR_INVALID`; unreachable → quality 24 on the feed's points. Each situation record becomes event `datex2.situation` when it is first seen active, changes version or stops being published (`attrs`: change new | updated | ended, situation_id, record_id, version, record_type, validity, start, end, severity, and the record's type details such as accidentType); severity from the record's or situation's severity (highest → critical … lowest → info). **Browse**: feeds; a measured / elaborated feed → its sites (named from a site table among the feeds); a site → its quantities (combined, and per index with the site table's lane and value type); a situation feed → counters per record type; a VMS feed → the signs. `test_connection`: publication type, version, publisher, sites / records / signs and value errors. **Allowed requests**: `GET` (12 rule 12). **Forbidden**: anything else.

### 15.49 Public transport — type `transit`

Real-time public transport data: GTFS Realtime 2.0 (protocol buffers: FeedMessage with TripUpdate, VehiclePosition and Alert entities; FULL_DATASET and DIFFERENTIAL) and SIRI 1.x / 2.x XML (Vehicle Monitoring, Estimated Timetable, Stop Monitoring, Situation Exchange), by HTTP GET or SIRI request/response. Both decode into one snapshot of vehicles, trips with their stop calls, and alerts.

**connection**: `{feeds[{id, url, name?, format (auto | gtfs-rt | siri), siri_request?: {type (vm | et | sm | sx), requestor?, stop? (required for sm), line?}}], auth (none | basic | bearer | header | query), username, password_ref, token_ref, header_name, header_value_ref, query_name, query_value_ref, tls?, lang?, timeout_ms (20000), max_bytes (64 MiB), alert_events (true), max_events_per_poll (100)}`. `auth` `query` appends `query_name=<secret>` to the URL (the API key style of many operators).

**address** — one of (`feed` optional):

- `{vehicle, field}` — `lat`, `lon`, `bearing`, `speed` (m/s), `status` (INCOMING_AT, STOPPED_AT, IN_TRANSIT_TO), `stop`, `route`, `trip`, `occupancy`, `delay` (s, from the vehicle's trip), `label`, `age` (s since its report).
- `{trip, stop?, field}` — `delay`, `status` (SCHEDULED, CANCELED, … ; per stop SCHEDULED, SKIPPED, NO_DATA), `vehicle`, `route`, or with `stop` `arrival` / `departure` (epoch seconds; ISO 8601 for `string` points).
- `{route, field}` — `vehicles` in service, `mean_delay`, `max_delay` (s), `alerts` active, `canceled_trips`.
- `{stop, route?, field}` — `next_arrival` (s until the next predicted arrival), `next_route`, `next_trip`, `arrivals_next_hour`.
- `{alerts: active | count, route?, at_stop?}`, `{summary: entities | vehicles | trips | alerts | age}`.

**Behaviour**: values are published every poll (stop countdowns move between feed updates) with the feed's or the vehicle's time stamp. Something not in the feed → quality 0 with a flag (`VEHICLE_NOT_IN_FEED`, `TRIP_NOT_IN_FEED`, `NO_ARRIVALS` …). HTTP 401 / 403 → `AUTH_FAILED`; 429 → `DEVICE_BUSY`. Each alert (GTFS-RT Alert, SIRI PtSituationElement) becomes event `transit.alert` when it starts, changes or ends (`attrs`: change, alert_id, cause, effect, routes, stops, description); severity from SeverityLevel (SEVERE → high, WARNING → medium) or the effect (NO_SERVICE → high; SIGNIFICANT_DELAYS, DETOUR, REDUCED_SERVICE → medium) or SIRI Severity. **Browse**: feeds → routes, vehicles, stops with predictions, trips, feed counters → their fields with samples. **Allowed requests**: `GET`, `SIRI_REQUEST` (12 rule 12).

### 15.50 Air traffic surveillance — type `surveillance`

Aircraft seen by an ADS-B / Mode S receiver or reported by a surveillance system. Inputs (one per source):

- `beast` (TCP, 30005), `avr` (TCP, 30002) — Mode S messages from dump1090, readsb, Radarcape, Mode-S Beast and similar; decoded by the connector: CRC-24, DF 0/4/5/11/16/17/18/20/21; ADS-B identification, airborne and surface position (CPR global decoding from an even/odd pair within 10 s, else local decoding near the aircraft's last position or the receiver), velocity, emergency / squawk (TC 28). Addresses recovered from address/parity (DF 0/4/5/16/20/21) are used only for aircraft already seen in DF 11/17/18.
- `sbs` (TCP, 30003) — SBS-1 BaseStation text messages (already decoded by the receiver).
- `asterix` (UDP, unicast or multicast) — EUROCONTROL ASTERIX CAT021 v2.x (ADS-B), CAT048 v1.21 (monoradar; polar positions converted around `radar`), CAT062 v1.18 (system tracks); every item of these UAPs is framed, other categories are skipped. A CAT062 track with TSE (or CAT048 TRE) is dropped at once.

**connection**: `{input, host, port?, bind_host, multicast_group?, interface, senders? (accepted source addresses), receiver?: {lat, lon} (enables local CPR decoding, `distance`, range checks), radar?: {lat, lon}, max_range_km (500), max_age_s (60), idle_timeout_s (60), timeout_ms, test_listen_s (5), watch? [address or callsign patterns, * and ?]}`.

**address** — one of: `{aircraft: <24-bit address hex>, field}`, `{callsign, field}`, `{track: "<SAC>/<SIC>/<track number>", field}` (fields: `callsign`, `lat`, `lon`, `altitude` (ft, barometric), `geo_altitude` (ft), `ground_speed` (kt), `track`, `heading` (°), `vertical_rate` (ft/min), `squawk`, `emergency`, `on_ground`, `category`, `age` (s), `distance` (km from the receiver), `messages`); or `{summary: aircraft | positions | messages | messages_per_s | max_range_km | emergencies}`.

**Behaviour**: aircraft are kept for `max_age_s` after their last message. An aircraft not in view → quality 0 `NOT_IN_VIEW`; a position older than 30 s → quality 68 `STALE_POSITION`. A position farther than `max_range_km` from the receiver, or more than 50 km from the aircraft's last position, is rejected. Event `surveillance.emergency` (critical for 7500 / 7700 and general or unlawful interference emergencies, else high) when an aircraft declares an emergency (TC 28, CAT021 target status, squawk 7500 / 7600 / 7700) and info when it clears; `surveillance.watch` when a watched aircraft comes into view (medium) and goes out of it (info). **Browse**: receiver counters and the aircraft in view → their fields. `test_connection`: listens `test_listen_s` and reports messages, aircraft, positions and CRC errors. **Allowed requests**: `CONNECT`, `LISTEN` (12 rule 12): nothing is ever sent.

### 15.51 Server management controllers — type `redfish`

DMTF Redfish services of server BMCs and chassis managers (iDRAC, iLO, XClarity, OpenBMC, …) over HTTPS. One source reads many BMCs (`devices`).

**connection**: `{devices: [{id, url (https://bmc), name?, username?, password_ref?}], username?, password_ref? (default credentials for all devices), auth: session (default) | basic, tls?: {ca_cert_ref?, insecure_skip_verify}, timeout_ms (15000), log_events (true), health_events (true), log_scan_ms (60000), max_events_per_poll (100)}`. Every device needs credentials (its own or the connection's).

**address** — one of: `{device, chassis?, sensor: <name or id>, field?: reading | health | state | upper_warning | upper_critical | upper_fatal | lower_warning | lower_critical | units}` (sensors of the Sensors collection and of the older Thermal (temperatures, fans) and Power (voltages, power supplies, power control) resources; `chassis` when a name exists in several chassis); `{device, system? / chassis?, summary: system_health | rollup_health | chassis_health | power_state | power_watts | power_capacity_watts | model | serial | bios_version | firmware_version | manager_health | log_entries}`; `{device, resource: "/redfish/v1/…", pointer: <RFC 6901 JSON pointer>}`. Health values as `string` (OK, Warning, Critical), `int` (0, 1, 2) or `bool` (OK = true).

**Behaviour**: discovery at start and every 10 min (service root, collections, Sensors member list, log services); each cycle reads only the resources the points need (`$expand` of the Sensors collection when the service supports it). A sensor reading whose health is not OK → quality 64 with `HEALTH_WARNING` / `HEALTH_CRITICAL`; a sensor that is absent or disabled → quality 0 `NOT_PRESENT`. Events: `redfish.log` for each new log entry (severity from the entry: OK info, Warning medium, Critical high; entries present at start are not replayed) and `redfish.health` when a sensor's or the system's health changes. Sessions: one login per BMC, re-login on 401, logout on stop. **Browse**: devices → summaries and chassis → sensors (reading and health). `test_connection`: Redfish version, vendor, systems, chassis, sensors, model, serial, power state, health. **Allowed requests** (12 rule 14): `GET`, `SESSION_LOGIN`, `SESSION_LOGOUT`.

### 15.52 BMCs over IPMI — type `ipmi`

IPMI 2.0 over LAN (RMCP+, UDP 623).

**connection**: `{devices: [{id, host, port (623), name?, username?, password_ref?, kg_ref?}], username?, password_ref?, kg_ref?, privilege: user (default) | operator, cipher_suite?: 17 | 3 (default: 17, then 3), timeout_ms (2000), retries (2), sel_events (true), sel_scan_ms (30000), max_events_per_poll (100)}`. IPMI 1.5 sessions are not supported.

**address** — one of: `{device, sensor: <SDR id string>, field?}` or `{device, sensor_number, owner? (0x20), lun? (0), field?}` with field `reading` (converted analog value; discrete sensors: their state bits), `state` (threshold sensors: ok, lower_non_critical … upper_non_recoverable) or `status` (0 ok, 1 non-critical, 2 critical, 3 non-recoverable); `{device, chassis: power_on | power_overload | power_interlock | power_fault | power_control_fault | restore_policy | last_power_event | intrusion | front_panel_lockout | drive_fault | cooling_fault}`; `{device, summary: power_watts (DCMI) | sel_entries | sel_free_bytes | sdr_records | firmware | manufacturer_id | product_id}`.

**Behaviour**: one session per device, kept open; the SDR repository is read after each (re)connection (with reservation, in chunks of 16 bytes). Only sensors owned by the BMC (owner 0x20, LUN 0) are read. A reading outside its thresholds → quality 64 with the state as flag; "reading unavailable" → quality 0 `NOT_AVAILABLE`. SEL: when its last-add time changes the SEL is walked and new records become `ipmi.sel` events (threshold events: critical / non-recoverable high, non-critical medium, deassertions info; others low or medium); records present at start are not replayed. **Browse**: the sensors of the SDR with readings and thresholds, chassis bits and the DCMI power reading. `test_connection`: IPMI version, firmware, manufacturer and product ids, cipher suite, SDR records, power state, SEL entries. **Allowed requests** (12 rule 15).

### 15.53 Metrics exporters — type `prometheus`

Prometheus exporters (node, SNMP, Redfish, IPMI, UPS, PDU, cooling, application) and Prometheus servers' `/federate`, in the Prometheus text format 0.0.4 or OpenMetrics 1.0 text (negotiated with `Accept`; gzip).

**connection**: `{targets: [{id, url, name?}], auth: none | basic | bearer | header (+ username / password_ref, token_ref, header_name / header_value_ref), tls?, timeout_ms (10000), max_bytes (16 MiB)}`.

**address** — one of: `{target?, metric, labels? (a label subset to match), aggregate?: first | sum | mean | min | max | count, rate? (per-second rate of a counter; resets handled), quantile? (0–1: from a histogram's `_bucket` series as PromQL `histogram_quantile`, buckets summed by `le` when `aggregate: sum`; or a summary's quantile)}`; `{target?, summary: up | series | families | bytes | scrape_duration_s | age_s}`. `metric` is a sample name (`node_cpu_seconds_total`) or an OpenMetrics family name (counter → its `_total`, info → its `_info`). Several matching series without `aggregate` → quality 4 `AMBIGUOUS_<n>_SERIES`; NaN → quality 0 `NAN`.

**Behaviour**: each target is scraped at the shortest scan of its points (default 15 s); values carry the sample's time stamp when the exposition gives one, else the scrape time. A failed scrape: `up` = 0, other points quality 24. **Browse**: targets → metric families (type, help, unit) → series, with counter rates and histogram p50 / p90 / p99 offered. **Allowed requests** (12 rule 13): `GET`.

### 15.54 Network and telecom equipment — type `netconf`

NETCONF 1.0 / 1.1 (RFC 6241) over SSH (RFC 6242, port 830): routers, switches, optical transport, RAN and other telecom equipment with YANG models.

**connection**: `{devices: [{id, host, port (830), name?, username?, password_ref?, private_key_ref?, host_key_fingerprint? ("SHA256:…")}], username?, password_ref?, private_key_ref?, namespaces? {prefix: namespace URI}, timeout_ms (30000), max_bytes (32 MiB), notifications (false), stream ("NETCONF"), max_events_per_poll}`.

**address**: `{device, path, datastore?: operational (default, `<get>`) | running (`<get-config>`), aggregate?: first | sum | mean | min | max | count, rate?}`. `path` is a schema-node path, module-qualified on its first node and wherever the namespace changes (RESTCONF / gNMI style), list entries by key predicates: `/ietf-interfaces:interfaces/interface[name='ge-0/0/1']/statistics/in-octets`, `/openconfig-platform:components/component[name='PSU-1']/state/temperature/instant`. Module names are resolved to namespaces from the device's hello (`?module=` capabilities) or the `namespaces` map. Several matching leaves without `aggregate` → quality 4 `AMBIGUOUS_<n>_NODES`; no match → quality 4 `NODE_NOT_FOUND`.

**Behaviour**: one session per device, kept open; each cycle one `<get>` / `<get-config>` per datastore with a subtree filter built from all the device's paths (containment, content-match for keys, selection nodes). base:1.1 chunked framing when both sides offer it. With `notifications`, a second session subscribes (`create-subscription` to `stream`); each `<notification>` → event `netconf.notification` (severity from a `perceived-severity` / `severity` leaf: critical, major high, minor medium, warning low, cleared info; else info). Host key: reported by `test_connection`; when `host_key_fingerprint` is set a different key fails with `TLS_FAILED`. XML with DOCTYPE / ENTITY is refused. **Browse**: devices → modules with data → containers, list entries (named by their key) and leaves (counters also as rates). `test_connection`: session id, NETCONF version, modules, notification support, host key. **Allowed requests** (12 rule 16).

### 15.55 SRT streams — type `srt`

SRT (Secure Reliable Transport, HSv5) contribution and distribution streams carrying MPEG-TS: encoders, gateways, outside-broadcast links, cloud ingest. The connector is a receiver; nothing is decoded.

**connection**: `{streams: [{id, name?, mode: caller (default) | listener, host (caller), port (9000), bind_host ("0.0.0.0", listener), allowed_senders[] (listener: addresses or networks), stream_id?, passphrase_ref? (10–79 characters), key_length: 16 | 24 | 32 (16), latency_ms (120), monitor: continuous (default) | sample}]}`. A listener needs `allowed_senders` and is always `continuous`. **acquisition**: `sample_s` (5) for `sample` streams.

**address**: `{stream, metric}` with metric `online`, `bitrate_kbps`, `packets_received`, `packets_lost`, `packets_dropped`, `packets_retransmitted`, `loss_pct`, `rtt_ms`, `latency_ms`, `codec`, `resolution`, `width`, `height`, `fps`, `audio_codec`, `programs`, `cc_errors`, `encrypted`, `peer_version`, `stream_id`, `uptime_s`.

**Behaviour**: caller streams connect (induction, conclusion with HSREQ, KMREQ and the stream id) and stay connected (`continuous`, values every scan, reconnect with back-off) or connect for `sample_s` each scan (`sample`). Encryption: PBKDF2 key from the passphrase, AES key wrap, AES-CTR; a wrong or missing passphrase → `AUTH_FAILED`, points quality 0 `AUTH`. The receiver ACKs every 10 ms, reports gaps in NAKs, measures the round trip from ACKACK and hands payloads on in sequence order within the latency window. From the MPEG-TS: programmes (PAT / PMT), video codec and picture size (H.264 / H.265 SPS), frame rate (PTS), audio codec, continuity errors. Bitrate and loss % cover the last scan; counters run from the connection. A stream that drops → event `srt.stream_down` (high), `online` false. **Browse**: streams → their metrics with samples. `test_connection`: connects for up to 3 s and reports codec, resolution, frame rate, bitrate, RTT, peer version, encryption and the elementary streams. **Allowed requests** (12 rule 17).

### 15.56 Machine vision cameras — type `gigevision`

GigE Vision 2.x cameras, watched beside the vision application that controls them.

**connection**: `{cameras: [{id, name?, host, port (3956), stream?: {group (the multicast group the application set, or an address of the edge node when the stream is sent to it), port, interface ("0.0.0.0")}}], timeout_ms (1000), retries (2), xml_cache (true)}`.

**address** — one of: `{camera, feature: <GenICam feature name>}` (any readable feature of the camera's own description: temperatures, status flags, counters, exposure, gain, line status …; an enumeration as its entry name for `string`, its value for `int`); `{camera, info: online | manufacturer | model | device_version | serial | user_name | mac | ip | spec_version | control (free / controlled / exclusive) | controller_ip | heartbeat_timeout_ms | stream_destination | stream_packet_size | xml_url}`; `{camera, stream: streaming | fps | frames | frames_incomplete | frames_skipped | packets_lost | bandwidth_mbps | width | height | pixel_format | payload_type}` (needs the camera's `stream`); `{camera, register: <address>}` (a 32-bit bootstrap or manufacturer register by READREG).

**Behaviour**: the GenICam description is read from the camera's memory (first, else second URL register; zipped or plain XML) and cached in `/data`; features are evaluated through the node map (IntReg, MaskedIntReg, FloatReg, StringReg, StructReg, Integer, Float, Boolean, Enumeration, String, Converter, IntConverter, SwissKnife, IntSwissKnife with the GenApi formula language), with one register read per address per cycle. READREG carries several registers when the camera accepts it, else one. Each scan reads the control and stream registers: a change of control → event `gige.control` (info). With `stream` the connector binds the port, joins the group when it is a multicast address, and measures GVSP frames from leaders and trailers (standard and extended IDs); the stream stopping → `gige.stream_down` (medium). A camera in exclusive access refuses even reads: `online` stays true and other points get quality 0 `EXCLUSIVE_ACCESS`. An unknown feature → quality 4 `NODE_NOT_FOUND`. **Browse**: `""` → configured cameras and those that answer a discovery broadcast (or the one `address` given), with a `device_entry`; a camera → `_info`, `_stream` and the root categories; a category → its features with samples, types and units (commands and write-only features left out). `test_connection`: identity, control, GenICam vendor / model / version, feature count, configured features found. **Allowed requests** (12 rule 18).

### 15.57 Medical imaging — type `dicom`

PACS, modalities, RIS / modality worklist servers and DICOM routers (PS3.7, PS3.8; TLS optional), for operations monitoring. Patient privacy (14a) applies: only counts and ages are published.

**connection**: `{ae_title ("OPCARE_DAQ"), nodes[]: [{id, name?, host, port (104), called_ae, tls?: {enabled, ca_cert_ref?, client_cert_ref?, client_key_ref?, insecure_skip_verify}}], timeout_ms (10000), max_pdu (16384), time_zone ("UTC", for `today`), receiver?: {bind_host, port (11112), ae_title, max_pdu (65536), allowed_callers[]: [{host (address or network), ae_title?}]}}`. The receiver is the device `receiver`.

**address** — one of: `{node, metric: online | echo_ms}`; `{node, query: {model: study (default) | patient | worklist, level?: STUDY (default) | SERIES, match: {<keyword>: <value>}}, result?: count (default) | instances | newest_age_min}`; `{receiver: images | studies | series | images_today | studies_today | bytes | images_per_min | last_age_s | associations | rejected, modality?, calling_ae?, station?}`. Match keywords: `Modality`, `ModalitiesInStudy`, `StudyDate`, `StudyTime`, `SeriesDate`, `StationName`, `InstitutionName`, `StudyDescription`, `SeriesDescription`, `BodyPartExamined` and, for worklists, `ScheduledStationAETitle`, `ScheduledProcedureStepStartDate` / `…StartTime` / `…Status` / `…Description`, `ScheduledStationName` — never a patient or person attribute. Dates take DICOM values and ranges or `today`, `yesterday`, `last_7_days`, `this_month` in `time_zone`.

**Behaviour**: each node is polled every scan (default 60 s) in one association: C-ECHO (round trip), then one C-FIND per distinct query; a node that does not answer → event `dicom.node_down` (high), `online` false, other points quality 24. A query stops at `max_matches` (5000) with C-CANCEL and is published with quality 64 `LIMIT`; a service the node does not offer → quality 4 `NOT_SUPPORTED`. `newest_age_min` is the minutes since the newest matching study (or scheduled step). Answers are scrubbed of patient and person attributes before anything is kept. Receiver: accepts Verification and every storage SOP class in Explicit / Implicit VR Little Endian, deflated, Explicit Big Endian and the encapsulated transfer syntaxes; reads each object's header up to the pixel data (at most 2 MiB), counts it per calling AE, modality and station, answers success and keeps nothing; today's counts are kept in `/data` (per source) across restarts; refused callers → `dicom.association_rejected` (medium, at most once per caller in 10 min). **Browse**: nodes → online, echo, studies today (in total and per modality found), newest study, worklist entries today; `receiver` → its metrics and the senders seen. `test_connection`: services accepted, echo, implementation, maximum PDU, studies and worklist entries today; the receiver's port and counters. **Allowed requests** (12 rule 19).

### 15.58 Live streams by WHEP — type `webrtc`

WebRTC live streams offered by WHEP (RFC 9725) endpoints: media servers, camera gateways, encoders. The connector is a receive-only viewer; nothing is decoded.

**connection**: `{endpoints: [{id, name?, url (the WHEP endpoint), token_ref? (bearer), video (true), audio (true), video_codecs? (preference: H264, VP8, VP9, H265, AV1), monitor: continuous (default) | sample}], tls?: {ca_cert_ref?, insecure_skip_verify}, timeout_ms (10000)}`. **acquisition**: `sample_s` (5), `stream_window_s` (5).

**address**: `{endpoint, metric}` with metric `online`, `receiving`, `resolution`, `video_codec`, `video_width`, `video_height`, `video_fps`, `video_bitrate_kbps`, `video_packets_lost`, `video_loss_pct`, `video_jitter_ms`, `video_freezes` (gaps over 0.5 s), `audio_codec`, `audio_bitrate_kbps`, `audio_packets_lost`, `audio_loss_pct`, `audio_jitter_ms`, `connect_ms` (offer to first media), `ice_ms`, `dtls_ms`, `uptime_s`.

**Behaviour**: the offer (recvonly, BUNDLE, rtcp-mux, `a=setup:actpass`, host candidates) is POSTed; 401 / 403 → `AUTH_FAILED`, 404 → `POINT_NOT_FOUND`. ICE as controlling agent with aggressive nomination toward the answer's UDP candidates (ICE-lite endpoints included), consent freshness every 2.5 s; DTLS 1.2 — client when the answer is `a=setup:passive` (the usual case), server when it is `active` — with the peer's certificate checked against the answer's fingerprint; SRTP `AES_CM_128_HMAC_SHA1_80`. Rates cover `stream_window_s`; resolution from H.264 / H.265 SPS, VP8 key frames or the VP9 scalability structure. No media for 10 s or no consent for 30 s ends the session (event `webrtc.stream_down`, high) and it is opened again with back-off; `sample` sessions are opened for `sample_s` each scan. Closing a session sends close_notify and DELETEs it. **Browse**: endpoints → metrics with samples. `test_connection`: opens a session for up to 3 s: server, SRTP profile, timings, codecs, resolution, frame rate, bitrate. **Allowed requests** (12 rule 20).

### 15.59 LoRaWAN devices — type `lorawan`

LoRaWAN end devices (meters, environment, level, tracking, parking, cold chain) read where their network server or their gateways deliver their uplinks.

**connection**: `{source: chirpstack | tts | semtech_udp, broker_url? (mqtt[s]://), protocol_version (3.1.1), client_id?, username?, password_ref?, tls?, keepalive_s (60), chirpstack?: {application_ids: [uuid | "+"]}, tts?: {application_id, tenant ("ttn")}, semtech_udp?: {bind_host ("0.0.0.0"), port (1700), allowed_senders: [network], gateways?: [EUI-64]}, devices: [{id, name?, dev_eui? (network servers), dev_addr? (packet forwarder), decoder: network | cayenne | layout | none, layout?: [{name, offset, type (u8 … s32, f32), endian, scale, add, fport?, bit?, bits?}], app_s_key_ref?, nwk_s_key_ref?, offline_after_s?}]}`. ChirpStack and TTS need `broker_url`; TTS's user defaults to `<application_id>@<tenant>` and its API key is `password_ref`. **acquisition**: `offline_after_s` (3600), `gateway_offline_s` (120), `listen_s` (3).

**address**: `{device, field}` (dot path into the decoded payload), `{device, metric}` with metric `online`, `last_seen_s`, `uplinks`, `joins`, `rssi`, `snr`, `sf`, `frequency_mhz`, `gateways`, `fcnt`, `frames_lost`, `loss_pct`, `fport`, `confirmed`, `adr`, `battery`, `margin` (ChirpStack status), `airtime_ms` (TTS), `mic_ok` (packet forwarder), or `{gateway, metric}` (packet forwarder) with `online`, `last_seen_s`, `uplinks`, `rx_packets`, `rx_ok`, `rx_forwarded`, `ack_pct`, `latitude`, `longitude`.

**Behaviour**: ChirpStack v4 topics `application/<id>/device/+/event/up|join|status`, TTS v3 topics `v3/<app>@<tenant>/devices/+/up|join`; the integration **MUST** publish JSON (protobuf messages are counted as decode errors). Packet forwarder: frames are parsed, the MIC checked with the NwkSKey (a failure drops the frame) and FRMPayload decrypted with the AppSKey; the 32-bit frame counter is rebuilt from its 16 bits; the same uplink through several gateways counts once. Lost uplinks are frame counter gaps; a join (or a counter going back) starts counting again. A field the decoder did not produce is `q=64` flag `NOT_IN_UPLINK`. A device silent for `offline_after_s` is offline (event `lorawan.device_offline`; `lorawan.device_online` when it returns; `lorawan.join` on joins). Values carry the arrival time. **Browse**: devices (fields of the last uplink, metrics with samples), gateways, devices heard but not configured with a `device_entry`. `test_connection`: subscribes for `listen_s` and reports uplinks and devices heard. **Allowed requests** (12 rule 21).

### 15.60 Zigbee — type `zigbee`

Zigbee devices read through the coordinator software that runs the network.

**connection**: `{source: zigbee2mqtt | deconz, broker_url?, protocol_version, client_id?, username?, password_ref?, tls?, keepalive_s, zigbee2mqtt?: {base_topic ("zigbee2mqtt")}, deconz?: {url, api_key_ref, poll_s (60), websocket_url?, tls?}, devices: [{id, name?, friendly_name? | ieee_address? (Zigbee2MQTT), mac? (deCONZ: the start of the resources' uniqueid)}]}`. **acquisition**: `offline_after_s?`, `listen_s` (2).

**address**: `{device, property}` (Zigbee2MQTT property or deCONZ state key; dot path for composite values), `{device, metric}` with metric `online`, `last_seen_s`, `messages`, `linkquality`, `battery`, `interview_ok`, `supported`, `model`, `vendor`, `power_source`, or `{network}` with `bridge_online`, `devices`, `devices_offline`, `permit_join`, `channel`, `pan_id`, `version`.

**Behaviour**: Zigbee2MQTT: `<base>/#` is subscribed; `bridge/devices` gives each device's definition and exposes (binary values are published as booleans by the expose's `value_on` / `value_off`; a property that is not exposed is `q=4` flag `NOT_EXPOSED`), availability messages give `online` (without them a state message means online), `last_seen` is used when Zigbee2MQTT sends it. deCONZ: `/config`, `/sensors` and `/lights` are read every `poll_s` and the WebSocket (port from `/config`) applies changes between polls; the resources of one physical device are merged, temperature and humidity are scaled from hundredths, `reachable` gives `online`. A value of an offline device is `q=64` flag `DEVICE_OFFLINE`. Events: `zigbee.permit_join` (high) when the network opens for joining, `zigbee.device_joined`, `zigbee.device_offline`, `zigbee.device_online`. **Browse**: devices with their properties (unit, settable), the network, devices on the coordinator that are not configured with a `device_entry`. **Allowed requests** (12 rule 22).

### 15.61 Bluetooth LE sensors — type `ble`

Bluetooth LE sensors and beacons read from the advertisements that gateways hear and publish over MQTT.

**connection**: `{broker_url, protocol_version, client_id?, username?, password_ref?, tls?, keepalive_s, gateways: [{id, kind: ruuvi_gateway | theengs | raw_json, mac?, topic? (defaults ruuvi/#, home/+/BTtoMQTT/#; required for raw_json), mac_field? ("mac"), rssi_field? ("rssi"), data_field? ("data"), gateway_field? ("gateway")}], devices: [{id, name?, mac? | ibeacon?: {uuid, major?, minor?} | eddystone?: {namespace, instance?}, decoder: auto | bthome | ruuvi | ibeacon | eddystone, bindkey_ref?, offline_after_s?}]}` (exactly one of `mac`, `ibeacon`, `eddystone`). **acquisition**: `offline_after_s` (300), `gateway_offline_s` (120), `rssi_window_s` (30), `path_loss_exponent` (2), `listen_s` (3).

**address**: `{device, field}` (decoded value), `{device, metric}` with metric `online`, `last_seen_s`, `rssi`, `gateway`, `gateways`, `adverts`, `tx_power`, `distance_m`, `format`, `decode_errors`, or `{gateway, metric}` (a gateway id or MAC) with `online`, `last_seen_s`, `adverts`, `devices`.

**Behaviour**: the raw advertising data is decoded by the connector: BTHome v2 (UUID 0xFCD2; encrypted frames with AES-CCM and the device's bindkey, frames whose counter is not newer are dropped as replays), Ruuvi data format 5 (company 0x0499), iBeacon (Apple 0x004C, type 0x02 0x15) and Eddystone UID / URL / TLM (UUID 0xFEAA; TLM frames are attributed by the MAC of the UID frames). Retained messages are ignored. `rssi` and `gateway` are the strongest gateway over `rssi_window_s`; `distance_m` is estimated from `tx_power` (calibrated at 1 m) with the path-loss exponent. Events `ble.device_offline` / `ble.device_online`. **Browse**: devices with decoded fields, gateways, devices heard but not configured with a `device_entry` (iBeacons by UUID / major / minor). **Allowed requests** (12 rule 23).

### 15.62 Matter and Thread — type `matter`

Matter nodes read through a python-matter-server controller, and the Thread mesh's health from an OpenThread Border Router.

**connection**: `{url (ws[s]://…/ws), token_ref? (bearer, behind a proxy), tls?, otbr?: {url, poll_s (30)}, devices: [{id, name?, node_id, endpoint? (a bridged device)}]}`.

**address**: `{device, measurement, endpoint?}` with measurement `temperature`, `humidity`, `pressure`, `illuminance`, `flow`, `occupancy`, `on_off`, `contact`, `co2`, `pm25`, `pm10`, `tvoc`, `power`, `voltage`, `current`, `energy`, `battery`, `battery_voltage`, `thermostat_temperature`, `heating_setpoint`, `cooling_setpoint`, `cover_position`, `lock_state`, `air_quality`, `level`, `rssi`; `{device, path}` (`endpoint/cluster/attribute`, raw value); `{device, metric}` with `online`, `vendor`, `product`, `software_version`, `serial_number`, `last_update_s`, `updates`, `is_bridge`; `{server}` with `online`, `nodes`, `nodes_offline`, `sdk_version`, `schema_version`, `thread_credentials_set`; `{thread}` with `online`, `state`, `routers`, `partition_id`, `leader_router_id`, `network_name`, `ext_pan_id`, `rloc16`.

**Behaviour**: the server's info message is checked, `start_listening` loads the node cache and the `attribute_updated`, `node_added`, `node_updated`, `node_removed` events keep it current. Measurements are converted from Matter units (hundredths of °C / %, 10 × kPa = hPa, the illuminance log scale, mW, mV, mA, mWh, half-percent battery, hundredths of a percent position) and taken from the device's `endpoint`, or the first endpoint that has the attribute. A missing attribute is `q=4` flag `NO_SUCH_ATTRIBUTE`; values of an unavailable node `q=64` flag `NODE_UNAVAILABLE` (event `matter.node_offline`, `matter.node_online` on return); a removed node's points `q=4` flag `NODE_REMOVED` (event `matter.node_removed`, high). Basic information of a bridged endpoint comes from its Bridged Device Basic Information cluster. Thread: `GET /node` every `poll_s`; a role change is event `thread.role_changed` (high when detached or disabled). **Browse**: nodes with every recognised measurement per endpoint, server and border router metrics, nodes on the fabric that are not configured with a `device_entry`. `test_connection`: server info and node count; border router role and network. **Allowed requests** (12 rule 24).

## 16. Conformance kit

Every connector **MUST** pass these tests in CI against the matching simulator (`tools/simulators/`). The kit starts the connector container, a Mosquitto broker and the simulator, then plays the steps.

| ID | Test | Pass condition |
|---|---|---|
| CT-01 | Manifest | `/opcare/manifest.json` valid; config schema present |
| CT-02 | Start-up | Status `starting` → `waiting_config` within 2 s; container non-root, read-only rootfs works |
| CT-03 | Missing env | Exits with code 2 |
| CT-04 | Last Will | Kill -9 → broker publishes `offline` status |
| CT-05 | Invalid config | State `error`, `last_error.code = CFG_INVALID`, event `config.rejected` |
| CT-06 | Valid config | `running` and first values within `scan_ms` + 5 s; every message valid against its schema |
| CT-07 | Hot reload | New revision with changed points applied within 5 s without reconnect |
| CT-08 | Bad revision | Invalid newer revision rejected; old revision keeps running |
| CT-09 | Deadband & integrity | Unchanged values not re-sent until `integrity_s`; deadband honoured |
| CT-10 | Comm loss | Simulator stopped → every point once with `q: 24`, state `error`/`degraded`, event `conn.lost` |
| CT-11 | Recovery | Simulator restarted → fresh values for every point, reconnect backoff within spec |
| CT-12 | Sequence | `seq` continuous per `boot`; new `boot` after restart |
| CT-13 | Read-only guard | Simulator records zero requests outside the allow-list across all tests; forced write attempt in test mode → `OP_FORBIDDEN` + `guard.blocked` |
| CT-14 | Admin ops | `ping`, `get_diagnostics`, `test_connection`, `browse`, `read_now`, unknown op → correct responses within `timeout_ms` |
| CT-15 | Shutdown | SIGTERM → `stopping` status, exit 0 within 10 s, no Last Will |
| CT-16 | No secrets | Secret values never appear in stdout, status, events or admin responses |
| CT-17 | Quality mapping | Simulator injects each protocol flag → expected `q` per section 15 |
| CT-18 | Load | 5,000 points at 1 s for 10 min: no drops, ≤ 256 MB RAM, ≤ 1 core |

## 17. Versioning

- This spec follows semantic versioning. Messages carry `"spec": "MAJOR.MINOR"`.
- A **minor** change only adds optional fields or new `op`/event types. Connectors and platform **MUST** accept any minor version of the same major.
- A **major** change uses a new topic root (`opcare/v2/…`). The platform supports the current and previous major in parallel during migration.
- The platform publishes configuration with the highest `spec` the connector's manifest declares.

## Appendix A. Checklist for a new connector

1. Copy the connector template (`connectors/_template`) or, for GPL code, the standalone C template.
2. Write `manifest.json` and `config.schema.json` (start from `schemas/protocols/`).
3. Implement: connect/disconnect, acquisition (poll and/or subscribe), quality and timestamp mapping, `test_connection`, `browse` (if supported), `read_now`.
4. Implement the guard allow-list exactly as in section 15; turn off any automatic library writes.
5. Add simulator scenarios for CT-17 (every quality flag).
6. Pass CT-01 … CT-18 in CI.
7. Record licences of all libraries in the SBOM; the main repository build rejects AGPL, BSL and non-commercial licences.
