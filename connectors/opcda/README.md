# OPC Classic connector (`opcda`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.36 (draft.14). Reads OPC Data Access 2.05a / 3.0 and OPC
Historical Data Access 1.20 servers over COM/DCOM. COM needs Windows, so this connector has **no container image**: it
runs in the **Opcare edge bridge** (`edge/edge_agent/bridge.py`, installed as the Windows service `OpcareBridge` by
`bridges/opc-classic/install-bridge.ps1`) on the OPC server's computer, which joins the site as its own edge node
(spec 2 rule 8 and 6 rule 9: the source's `edge_id`).

- **DA**: one group, synchronous reads from cache or device every scan with the server's time stamp and quality;
  server status every 30 s; browse of the address space with data types, access rights and samples.
- **HDA**: `ReadRaw` from the last time stamp the connector has (kept in the bridge's data directory), following
  `OPC_S_MOREDATA`, so history is back-filled after an outage and published as records.

**Opcare's own COM client** (`opcda_connector/com.py`): the OPC DA / HDA custom interfaces declared with comtypes
(MIT) from the OPC Foundation IDL (MIT). The DCOM proxy/stubs are the OPC Foundation Core Components on the server's
computer (normally installed with the OPC server).

- **Read-only (spec 12 and 15.36):** no Write, WriteVQT, HDA insert / replace / delete or annotations; the Write slot
  of `IOPCSyncIO` is declared as `_never_Write` and never called.

Tests: `python -m pytest connectors/opcda/tests -q` runs everywhere against `tools/simulators/opc_classic.py`. On
Windows CI (job *opc-classic*) `test_opcda_com.py` reads the OPC Foundation's OPC DA test server (built from
OPC-Classic-CoreComponents) and Opcare's OPC HDA test server (`tools/simulators/windows/hda_test_server.py`) over real
COM.
