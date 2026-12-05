# IEC 62056-21 readout connector (`iec62056`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.29 (draft.13). Reads meters that answer the IEC 62056-21
(formerly IEC 61107) data readout — many generations of electricity meters, heat meters and gas volume correctors —
through an optical probe, a serial line or a transparent TCP gateway. Modes A and C (C switches to the agreed speed).

Each scan signs on (`/?address!`), acknowledges with option 0 (data readout), checks the block check character and
publishes the configured codes (`1.8.0`, `1-0:32.7.0*255`, `C.1.0`, …), with the value or a later bracket of the line
(`value_index`). Several meters on one line are addressed by their device address and take turns.

**Opcare's own code**; `pyserial` (BSD) for serial lines only.

| File | Content |
|---|---|
| `readout.py` | Identification, BCC, data block parsing, the sign-on / baud switch / readout session |
| `connector.py` | Devices, points, browse (every code of a readout), test_connection |

- **Read-only (spec 12 and 15.29):** never programming mode (option 1), passwords or write / execute commands.

Tests: `python -m pytest connectors/iec62056/tests -q` against `tools/simulators/iec62056_meter.py` (TCP and serial,
two meters on one line). Independent client, test-only: iec62056-21 (BSD) reads the simulator.
