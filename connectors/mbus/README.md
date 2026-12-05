# Wired M-Bus connector (`mbus`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.30 (draft.13). Reads heat, water, gas and electricity meters
on a wired M-Bus segment (EN 13757-2 and -3) through a level converter on a serial port (2400 baud 8E1 by default) or
an M-Bus-to-Ethernet gateway.

- Primary (0–250) and secondary (8-digit identification) addressing; SND_NKE, REQ_UD2 with FCB toggling while the
  meter has more records (multi-telegram reads), collision detection.
- Records are decoded from DIF/DIFE/VIF/VIFE (with the FB and FD extension tables) and named by quantity, storage,
  tariff, subunit and function; values are normalised to kWh, kW, m³, m³/h, °C, K, bar, V, A, …
- Browse searches the bus by primary address and by secondary address (wildcards, digit by digit) and offers each meter
  found as a device to add.

**Opcare's own M-Bus code** (`opcare_connector_sdk/mbus.py`, shared with the wireless connector); `pyserial` (BSD) only.

| File | Content |
|---|---|
| `link.py` | Short and long frames, selection, the master (reset, select, read, primary and secondary scans) |
| `connector.py` | Devices, points, scans, browse, test_connection |

- **Read-only (spec 12 and 15.30):** only SND_NKE, REQ_UD2 and secondary selection / deselection (rule 12.7); never
  application reset, data writes, baud-rate or address changes.

Tests: `python -m pytest connectors/mbus/tests -q` against `tools/simulators/mbus_meters.py` (four meters, one only
reachable by secondary address, one with two telegrams). Independent peers, test-only: libmbus (BSD) reads the
simulator; pyMeterBus (BSD) decodes the same telegrams — in the CI job *metering-interop*.
