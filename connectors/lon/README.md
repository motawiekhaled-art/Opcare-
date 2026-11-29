# LonWorks connector (`lon`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.19 (draft.9). Reads LonWorks networks (ISO/IEC 14908-1,
ANSI/CEA-709.1) — HVAC and room controllers, VAV boxes, lighting, meters, fire and access panels — on an IP-852
channel (ISO/IEC 14908-4, ANSI/CEA-852), usually through LonWorks / IP routers (i.LON, SmartServer, Loytec L-IP).

**Opcare's own LonTalk / CEA-852 code**, standard library only; no LonWorks library, LNS or OpenLDV.

| File | Content |
|---|---|
| `lontalk.py` | CN/IP header, LonTalk layer 2 / NPDU (subnet/node and Neuron ID addressing, domains) / SPDU request and response, NV Fetch and Query Status |
| `client.py` | One UDP socket on the channel, one transaction at a time, repeats, routers as the only accepted senders |
| `snvt.py` | SNVT decoding with scales and invalid codes, structured fields, raw types |
| `connector.py` | Per-device scans, browse of network variables by index, read_now, test_connection (Query Status) |

**Site setup:** add the edge node's IP address and port 1628 to the IP-852 channel in its configuration server, and
give the connector a subnet/node address in the site's domain that no node uses.

**Types:** `SNVT_temp_p`, `SNVT_temp`, `SNVT_temp_f`, `SNVT_switch` (fields `value`, `state`, `on`),
`SNVT_lev_percent`, `SNVT_lev_cont`, `SNVT_lev_disc`, `SNVT_hvac_mode`, `SNVT_occupancy`, `SNVT_amp`, `SNVT_amp_f`,
`SNVT_volt`, `SNVT_volt_f`, `SNVT_power`, `SNVT_power_f`, `SNVT_power_kilo`, `SNVT_elec_kwh`, `SNVT_elec_kwh_l`,
`SNVT_elec_whr_f`, `SNVT_freq_hz`, `SNVT_press_p`, `SNVT_press_f`, `SNVT_flow`, `SNVT_flow_f`, `SNVT_lux`, `SNVT_ppm`,
`SNVT_rpm`, `SNVT_count`, `SNVT_count_f`, `SNVT_state` (fields `bits`, `bit0`…`bit15`), `SNVT_time_stamp`, and raw
`raw:u8|s8|u16|s16|u32|s32|f32|hex` for anything else (with the point's scaling). Scales follow the LonMark SNVT
master list; check a value against the device's own display when you add a new type.

- **Read-only (spec 12 and 15.19):** the only requests are Network Variable Fetch and Query Status. Nothing updates
  a variable, binds, commissions, changes a domain or address, sets a node mode or winks. Tests check the network
  receives nothing else.
- **Quality:** the node refuses the fetch → 4 `NV_NOT_FOUND`; wrong size for the type → 4 `TYPE_SIZE`; the type's
  invalid code → 0 `INVALID`; no response → the device is unreachable (24).
- **Not in 1.0:** authenticated IP-852 channels (MD5), the channel's configuration-server protocol (membership is
  set up on the server), NV polls by selector, self-documentation and XIF import.

Tests: `python -m pytest connectors/lon/tests -q` against `tools/simulators/lon_router.py`. There is no free,
permissively licensed LonWorks stack to test against, so the simulator's LonTalk code is written separately from the
connector's, from the same published layouts (LonTalk Protocol Specification 3.0; CEA-852 header as Wireshark decodes
it). **Before the first site goes live, run Test connection and Browse against its router** and compare a few values
with the BMS front end.
