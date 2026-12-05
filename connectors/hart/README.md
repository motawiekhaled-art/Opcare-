# HART connector (`hart`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.32 (draft.14). Reads HART 5, 6 and 7 field instruments as a
primary master:

- **HART-IP** (UDP or TCP, port 5094): instruments with an Ethernet port, WirelessHART gateways, HART multiplexers and
  I/O systems; one session per endpoint with Session Initiate and Keep Alive.
- **Sub-devices** behind a gateway: by unique address through the gateway's session (commands 74 / 84 to list them),
  or by I/O card and channel wrapped in command 77.
- **FSK modem** on a serial port (1200 baud 8O1, preambles, echo skipping, RTS control) or a transparent serial
  gateway; point to point or multidrop by polling address (browse scans addresses 0–15).

Values: loop current, PV, SV, TV, QV (command 3), percent of range (command 2), device variables with their own status
(command 9) and the field device status. Quality follows the field device status and the device-variable status;
`hart.config_changed` and `hart.malfunction` events.

**Opcare's own HART code** (`hart_connector/hart.py`: frames, packed ASCII, HART-IP, the command decoders and the
HART common tables); `pyserial` (BSD) only.

- **Read-only (spec 12 and 15.32):** the read commands of `hart.READ_COMMANDS` only; command 77 carries only those.
  No writes, range or damping changes, loop-current fixing, trims, resets or burst-mode setup.

Tests: `python -m pytest connectors/hart/tests -q` against `tools/simulators/hart_devices.py` (a multiplexer with three
sub-devices, a gas analyzer, a multidrop FSK loop). Independent peer, test-only: hartip-py (GPL-3, never shipped) reads
the simulator over HART-IP — in the CI job *oil-gas-interop*.
