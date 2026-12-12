# Air traffic surveillance connector (`surveillance`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.50, 2 rule 4 and 12 rule 12 (draft.19). Aircraft seen by an
ADS-B / Mode S receiver, or reported by an air traffic surveillance system in ASTERIX.

- **Receivers (TCP):** Beast binary (30005), AVR raw (30002) and SBS-1 BaseStation (30003) from dump1090, readsb,
  dump1090-fa, Radarcape, Mode-S Beast … Mode S decoding is ours: CRC-24, DF 0/4/5/11/16/17/18/20/21, ADS-B
  identification, airborne and surface position (CPR global and local), velocity, emergency status.
- **ASTERIX (UDP, unicast or multicast):** CAT021 v2.x ADS-B reports, CAT048 v1.21 radar plots / tracks (polar →
  WGS-84 around the radar), CAT062 v1.18 system tracks; every item of these UAPs framed, others skipped.
- **Points:** an aircraft by 24-bit address, callsign or track number (altitude, position, speed, track, vertical
  rate, squawk, emergency, distance, age) or the receiver (aircraft in view, messages per second, range).
- **Events:** `surveillance.emergency` (7500 / 7600 / 7700, ADS-B emergency status) and `surveillance.watch` for a
  watch list of addresses or callsign patterns.
- **Passive (12 rule 12):** nothing is ever sent to the receiver, the network or the radio channel.

| Module | Contents |
|---|---|
| `modes.py` | Mode S / ADS-B: CRC, altitude codes, squawk, CPR, ES messages |
| `feeds.py` | Beast framing, AVR and SBS-1 parsing |
| `asterix.py` | data blocks, FSPEC, UAPs and items of CAT021 / 048 / 062 (and an encoder for tests) |
| `connector.py` | the aircraft table, inputs, events, browse, test_connection |

**All Opcare's own code**, standard library only.

Tests: `python -m pytest connectors/surveillance/tests -q` — the worked examples of "The 1090 MHz Riddle", CPR at
places all over the world, and `tools/simulators/aircraft_sim.py` (five flights around Cairo, one squawking 7700)
over Beast, AVR, SBS and ASTERIX. In CI (test-only, GPL tools never in an image): pyModeS decodes the simulator's
messages, and the CroatiaControl ASTERIX decoder is compared with ours on its recorded samples and our blocks.
