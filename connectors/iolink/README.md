# IO-Link connector (`iolink`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.47 and 12 rule 11 (draft.18). IO-Link devices
(IEC 61131-9) read through their IO-Link master over Ethernet; one master per source, one device per port.

- **Master interfaces:** the IO-Link Community's **JSON REST API** (v1 / v2: Balluff, SICK, Turck, Pepperl+Fuchs,
  Murrelektronik …) and **ifm IoT Core** (AL13xx, AL14xx, AL19xx).
- **IODD decoding:** upload the device's IODD (from ioddfinder.io-link.com) as a secret per device and name process
  data items as in the IODD (`{device: "tank-level", item: "Distance"}`), with gradient, offset and unit applied.
  Without an IODD, decode by bit offset and type. ISDU parameters (`index` / `subindex`) and the port status can be
  read too; `test_connection` checks that each port holds the device its IODD describes.
- A port that is not operating marks its device unreachable and its values quality 24.
- **Read-only (12 rule 11):** JSON API — GET only; IoT Core — the read services `getdata`, `getdatamulti`, `gettree`,
  `iolreadacyclic` only. Process data out, parameters and port settings are never written.

| Module | Contents |
|---|---|
| `iodd.py` | IODD 1.0.1 / 1.1 parser (datatypes, record items, single values, standard units) and process-data decoding |
| `masters.py` | the JSON REST and IoT Core clients (read services only) |
| `connector.py` | the connector (browse, test_connection, read_now) |

**All Opcare's own code**, standard library only. IODDs with a DOCTYPE or ENTITY are refused.

Tests: `python -m pytest connectors/iolink/tests -q` with `tools/simulators/iolink_master.py` (a master with three
sensors, both interfaces, unplugging). Independent checks, as in CI (test-only, never in the image): iodd-parser (MIT,
built from the official IODD XSDs) on the simulator's and real vendor IODDs (`OPCARE_IODD_SAMPLES=1`), and the
simulator's answers against the IO-Link Community's OpenAPI description (`OPCARE_IOLINK_OPENAPI`, cloned in CI only).
