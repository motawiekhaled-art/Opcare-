# AIS connector (`ais`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.39 (draft.15). Receives AIS from a receiver or transponder:
!AIVDM / !AIVDO over TCP (client), UDP (allowed senders only) or a serial line.

- Message types 1–3, 4, 5, 18, 19, 21, 24: positions, static and voyage data, base stations, aids to navigation.
- Configured vessels (by MMSI) are devices; a receiver device reports vessels in range and message rates; every vessel
  heard is listed in browse to be added.

**Opcare's own code** (`ais.py`: sentences, checksums, multi-sentence messages, six-bit decoding); `pyserial` (BSD)
for serial receivers only.

- **Read-only (spec 12 and 15.39):** receives only.

Tests: `python -m pytest connectors/ais/tests -q` against the AIS feed of `tools/simulators/marine_sim.py`.
Independent peer, test-only: pyais (MIT) decodes what we encode and encodes what we decode — in the CI job
*vehicle-marine-interop*.
