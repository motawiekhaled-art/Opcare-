# EtherNet/IP connector (`enip`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.20 (draft.10). Reads PLCs and devices that speak CIP over
EtherNet/IP: Rockwell ControlLogix, CompactLogix and Micro800 (Logix tags), MicroLogix, SLC 500 and PLC-5 (PCCC data
files), and drives, I/O adapters, meters and robots by CIP class / instance / attribute.

**Opcare's own EtherNet/IP, CIP and PCCC code**, standard library only; no EtherNet/IP library is used in the product
or its image.

| File | Content |
|---|---|
| `cip.py` | Encapsulation (List Identity, RegisterSession, SendRRData), CIP paths (logical, symbolic, element, port), Read Tag (fragmented), Multiple Service Packet, attributes, symbol and template lists, data types, PCCC typed logical read |
| `client.py` | One TCP session per device: Unconnected Send routing to a chassis slot, tag batching by reply size, fragmented reads for large arrays, read-only check of every request; UDP List Identity for discovery |
| `connector.py` | Points to reads per scan group, bit and member addressing, quality, browse (tags, programs, structures, arrays, PCCC files, identity), read_now, test_connection |

- **Read-only (spec 12 and 15.20):** the services built are Read Tag, Read Tag Fragmented, Multiple Service Packet
  (reads only inside), Get Attribute Single / List, Get Instance Attribute List and PCCC typed logical read. There
  is no code for Write Tag, Set Attribute, PCCC writes or mode changes. Tests check the device receives nothing else.
- **No CIP connections:** all reads are unconnected messages, so the connector never uses one of the controller's
  connections (a ControlLogix has a limited number).
- **External Access:** a Logix tag set to External Access "None" reads as 4 `PRIVILEGE`.
- **Not in 1.0:** whole structures as one value (address their members), CIP Security (TLS on 2221), connected
  (class 3) messaging and I/O (class 1).

Tests: `python -m pytest connectors/enip/tests -q` — unit tests and the connector against
`tools/simulators/logix_plc.py` (Logix and SLC personalities, routing, fragmented arrays, discovery). With cpppo
(GPL, test-only) installed, the connector also reads cpppo's Logix server; with pycomm3 (MIT, test-only) installed,
pycomm3 reads the simulator, to check the simulator itself behaves like a controller. The CI job *plc-interop*
installs both.
