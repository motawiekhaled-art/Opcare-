# NMEA 2000 connector (`nmea2000`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.38 (draft.15). Reads a vessel's NMEA 2000 network through a
Yacht Devices YDWG / YDEN (RAW over TCP or UDP), an Actisense NGT-1 / NGX (serial or TCP), a CAN-to-Ethernet gateway,
an SLCAN adapter or SocketCAN.

- Built-in PGNs for engines (127488, 127489), tanks (127505), batteries (127508), navigation (129025, 129026, 129029,
  127250, 128259, 128267), wind and environment (130306, 130310, 130312 …), rudder, attitude, switch banks; values in
  degrees, °C, kPa, knots, hours. Points pick an instance (engine, tank, battery) and can match other fields.
- Fast packets reassembled; devices listed from address claims and product information.

**Opcare's own code** (`pgns.py`, `link.py` with the Actisense BST codec, `opcare_connector_sdk/canbus.py`);
`pyserial` (BSD) only.

- **Read-only (spec 12 and 15.38):** listens only; an ISO request for device information only in browse and only with
  `allow_requests`; an Actisense gateway is set to pass every PGN.

Tests: `python -m pytest connectors/nmea2000/tests -q` against `tools/simulators/marine_sim.py` (a twin-engine supply
vessel behind a YDWG and an NGT-1). Independent decoder, test-only: canboat's analyzer (Apache-2.0) decodes the same
messages and agrees — in the CI job *vehicle-marine-interop*.
