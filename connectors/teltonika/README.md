# Teltonika connector (`teltonika`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.40 (draft.15). Fleet trackers (Teltonika FMB / FMC / FMM / FMT)
connect to a TCP port of the edge node and push AVL records (Codec 8 and 8E).

- Configured trackers are devices, recognised by IMEI; others are refused and listed in browse to be added.
- Position, speed, heading, satellites and IO elements (ignition, voltages, odometer, fuel, CAN / OBD data,
  temperatures) with built-in scaling; each record keeps its own time, so records buffered out of coverage are
  published when they arrive. Alarms, crashes, jamming, towing, unplugging and overspeeding are events.

**Opcare's own AVL code** (`avl.py`, CRC-16/IBM) on the standard library.

- **Read-only (spec 12 and 15.40):** only the IMEI reply and the record count the protocol requires; never Codec 12
  commands.

Tests: `python -m pytest connectors/teltonika/tests -q`: the codec against the example packets of Teltonika's protocol
documentation, and the connector with `tools/simulators/teltonika_sim.py` trackers (including an outage with buffered
records).
