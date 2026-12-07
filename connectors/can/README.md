# CAN connector (`can`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.37 (draft.15). Reads engines, gensets, trucks, machines and
battery systems on a CAN bus through a SocketCAN interface, an SLCAN adapter (serial or TCP), a CAN-to-Ethernet gateway
(13-byte frames over TCP or UDP) or a Yacht Devices RAW gateway.

- **SAE J1939**: built-in parameters by SPN (engine speed, temperatures, pressures, fuel, hours, vehicle speed, battery,
  generator AC quantities …), any other parameter by PGN and bit position, DM1 active faults (lamps, codes, events);
  multi-packet messages (transport protocol, BAM) reassembled; PGNs sent only on request are requested at an interval.
- **DBC files**: browse path `dbc` turns a DBC file into points (Intel and Motorola byte order, signed, multiplexed).
- **CANopen**: node state from heartbeats, emergency messages as events, TPDO signals, object-dictionary entries read
  with SDO upload (expedited and segmented); browse reads identity and TPDO mappings.

**Opcare's own code**: `opcare_connector_sdk/canbus.py` (adapters, J1939 identifiers, BAM and fast packets),
`j1939.py`, `dbc.py`, `canopen.py`; `pyserial` (BSD) only.

- **Read-only (spec 12 and 15.37):** listen-only unless requests are configured; the only frames ever sent are the
  J1939 request (with one address claim) and CANopen SDO upload requests. Never NMT, SYNC, SDO download, RPDOs or
  J1939 commands.

Tests: `python -m pytest connectors/can/tests -q` against `tools/simulators/vehicle_bus.py` (a J1939 genset, a dash
ECU, a CANopen I/O node and a DBC body controller behind canet, SLCAN and YDWG gateways). Independent peers, test-only:
cantools (MIT) agrees with our DBC decoding; on a vcan0 interface (CI), python-can and canopen (MIT) act as a J1939
sender and a CANopen node read over SocketCAN — in the CI job *vehicle-marine-interop*.
