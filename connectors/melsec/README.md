# Mitsubishi MELSEC connector (`melsec`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.23 (draft.11). Reads MELSEC Q, L, iQ-R and iQ-F (FX5) CPUs
over the MC protocol (3E frame, binary code) on TCP or UDP, through their built-in Ethernet ports or Ethernet modules.

**Opcare's own MC protocol code**, standard library only; no MELSEC library is used in the product or its image.

| File | Content |
|---|---|
| `mc.py` | 3E binary frames, Batch Read in word units, Read CPU Model Name, device codes and number bases, data types, end codes |
| `connector.py` | Points to reads, browse by device type, test_connection; scan loop, read planning and quality from `opcare_connector_sdk/areas.py` |

- **Read-only (spec 12 and 15.23):** only Batch Read (word units) and Read CPU Model Name are built. No batch or
  random write, remote RUN / STOP / RESET, password unlock or file commands. Tests check the CPU receives nothing else.
- **On the PLC (GX Works):** add an MC protocol connection in the Ethernet port settings — binary code, TCP (or
  UDP), a port such as 5007 — and write the parameters to the CPU.
- **Devices:** as in GX Works (D100, D100.F, M10, X1F, W1A0, ZR20000, TN5, CN3, SD203); X, Y, B, W, SB, SW, DX, DY and
  ZR numbers are hexadecimal. Bit devices are read 16 points per word, word devices up to 960 words per request.
- **Not in 1.0:** iQ-R extended devices (LT, LC, LZ, RD) and 4-byte device numbers, ASCII code, 1E frames (FX3 with
  FX3U-ENET), 4E frames.

Tests: `python -m pytest connectors/melsec/tests -q` — unit tests and the connector over TCP and UDP against
`tools/simulators/melsec_plc.py`. With pymcprotocol (MIT, test-only) installed, it reads the simulator as an
independent MC protocol client. The CI job *native-plc-interop* installs it.
