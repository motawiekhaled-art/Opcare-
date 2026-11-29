# KNX IP connector (`knx`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.18 (draft.9). Reads KNX installations (ISO/IEC 14543-3):
lighting, blinds, HVAC and room controllers, weather stations, energy meters and presence detectors (ABB, Siemens,
Schneider Electric, Gira, Jung, MDT, Theben, Hager …) through a KNX IP interface (tunnelling) or a KNX IP router
(routing).

**Opcare's own KNXnet/IP code**, standard library only; no KNX library is used in the product or its image.

| File | Content |
|---|---|
| `knxip.py` | KNXnet/IP frames (description, connect, connection state, disconnect, tunnelling, routing), HPAI / CRI / CRD, cEMI L_Data, group and individual addresses, datapoint types (1–20, 29, 232, 251) |
| `link.py` | Tunnelling client over UDP (sequence counters, acks, repeats, heartbeat, "route back" for NAT) and routing on the multicast group (busy flow control); paced group reads |
| `connector.py` | Group telegrams to points, group reads at start / every scan, browse of the group addresses heard with likely DPTs, read_now, test_connection |

- **Read-only (spec 12 and 15.18):** the only telegram built is `A_GroupValue_Read`. There is no code for group
  writes or responses, property or memory services, or programming. Tests check the interface receives nothing else.
- **Bus load:** reads are paced (`reads_per_s`, default 5). Most values arrive as the devices' own telegrams.
- **Quality:** wrong length for the DPT → 4 `DPT_MISMATCH`; 2-byte float 0x7FFF → 0 `INVALID`; a group no device
  answers reads for → 0 `NO_RESPONSE` until a telegram arrives; lost tunnel → 24.
- **Tunnels:** an interface has a few tunnels (often 1–8). If they are all in use the connector reports
  `E_NO_MORE_CONNECTIONS`: free one, or add one in ETS.
- **Not in 1.0:** KNX IP Secure and KNX Data Secure (encrypted frames are counted, not decoded), TCP tunnelling,
  reading an ETS project file (the configuration screen imports the ETS group-address export instead).

Tests: `python -m pytest connectors/knx/tests -q` — unit tests, tunnelling and routing against
`tools/simulators/knx_gateway.py`, and xknx devices (MIT, test-only) over routing. The CI job *building-interop*
also runs the connector through knxd (GPL, test-only) as the tunnelling server.
