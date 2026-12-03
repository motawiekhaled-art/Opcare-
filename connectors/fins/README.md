# Omron FINS connector (`fins`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.24 (draft.11). Reads Omron CS1, CJ1, CJ2, CP1 / CP2, CV and
NJ / NX controllers (with FINS enabled) over FINS/UDP or FINS/TCP, port 9600.

**Opcare's own FINS code**, standard library only; no FINS library is used in the product or its image.

| File | Content |
|---|---|
| `fins.py` | FINS header, FINS/TCP framing and node address handshake, Memory Area Read, Controller Data / Status Read, area codes, data types (lowest word first), end codes |
| `connector.py` | Points to reads, browse by area, run mode, test_connection; scan loop, read planning and quality from `opcare_connector_sdk/areas.py` |

- **Read-only (spec 12 and 15.24):** only Memory Area Read, Controller Data Read, Controller Status Read and the
  FINS/TCP node address request are built. No memory writes, RUN / STOP, clock or forced set / reset. Tests check
  the PLC receives nothing else.
- **Node numbers:** over UDP the PLC's node defaults to the last octet of its IP address and ours to the last octet
  of the edge node's (automatic IP address conversion); over TCP the handshake assigns them. Older Ethernet units
  that answer only to UDP port 9600 need an IP address table entry, or use TCP.
- **NJ / NX:** FINS reaches variables only when they have an AT-specified memory address (e.g. D100); otherwise use
  OPC UA.
- **Values:** 32 and 64-bit values are lowest word first, as CX-Programmer and Sysmac Studio store them; BCD and
  UDINT_BCD for BCD counters; STRING first character in the high byte.

Tests: `python -m pytest connectors/fins/tests -q` — unit tests and the connector over UDP and TCP against
`tools/simulators/fins_plc.py`. With the fins package (GPLv2, test-only) installed, it reads the simulator over UDP and
TCP as an independent FINS client. The CI job *native-plc-interop* installs it.
