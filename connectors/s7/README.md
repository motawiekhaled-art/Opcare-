# Siemens S7 connector (`s7`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.22 (draft.11). Reads SIMATIC CPUs over S7 communication
(S7comm on ISO-on-TCP, port 102): S7-300, S7-400, ET 200 CPUs, S7-1200, S7-1500, LOGO! 0BA7 and later, S7-200
SMART, WinAC and PLCSIM Advanced.

**Opcare's own S7comm code**, standard library only; no S7 library is used in the product or its image.

| File | Content |
|---|---|
| `s7.py` | TPKT / COTP connection, Setup Communication, Read Var with many items per PDU, Read SZL (identity, operating mode), List Blocks, addresses (DB1.DBD0, MW10, I0.0, T5, C3) and S7 data types |
| `connector.py` | Points to reads, browse (data blocks and their size, M / I / Q), CPU state, test_connection; the scan loop, read planning and quality come from `opcare_connector_sdk/areas.py` |

- **Read-only (spec 12 and 15.22):** only Setup Communication, Read Var, Read SZL and List Blocks are built. No
  Write Var, PLC stop / start, block upload / download, or clock setting. Tests check the CPU receives nothing else.
- **S7-1200 / S7-1500:** allow *PUT/GET communication from remote partner* in the CPU's Protection & Security
  settings, and switch off *Optimized block access* for the data blocks to read (absolute addresses exist only in
  standard blocks). Without PUT/GET every value reads 4 `ACCESS_DENIED` with the reason.
- **Rack and slot:** S7-300 rack 0 slot 2, S7-1200 / S7-1500 rack 0 slot 1 (or 0); LOGO! and S7-200 use TSAPs
  (`local_tsap` 0100, `remote_tsap` 0200, as set in the LOGO! Soft Comfort connection).
- **Efficient:** addresses close together are one Read Var item, and several items share one request within the PDU
  the CPU negotiated; a refused merged item is read again address by address.
- **Not in 1.0:** S7comm-plus (symbolic access to optimized blocks — use OPC UA on S7-1500 for those), DTL and WSTRING
  types, S7-200 (classic) PPI.

Tests: `python -m pytest connectors/s7/tests -q` — unit tests and the connector against `tools/simulators/s7_plc.py`
(real-format SZL records, an "optimized" DB, a CPU without PUT/GET). With python-snap7 (MIT, test-only) installed, the
connector also reads python-snap7's S7 server, and python-snap7's client reads the simulator. The CI job
*native-plc-interop* installs it.
