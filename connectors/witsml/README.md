# WITSML connector (`witsml`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.34 (draft.14). Reads drilling logs from a WITSML 1.4.1.1 (or
1.3.1.1) store through the SOAP Store API.

- Each configured log is a device; points name curve mnemonics (`@index` is the index curve).
- Time-indexed logs are read incrementally from the last row the connector has (kept in `/data`), following partial
  results (result 2), so outages are back-filled up to `backfill_h`; rows are published as records with their own time.
  Depth-indexed logs publish their newest row.
- Browse walks wells → wellbores → logs (each with a `device_entry`) → curves; `test_connection` reports the server's
  version and capabilities and each log's header.

**Opcare's own Store API client** (`witsml_connector/store.py`) on the Python standard library (HTTP, XML); no SOAP
library.

- **Read-only (spec 12 and 15.34):** `WMLS_GetVersion`, `WMLS_GetCap`, `WMLS_GetFromStore` only.

Tests: `python -m pytest connectors/witsml/tests -q` against the WITSML store of `tools/simulators/drilling_rig.py`
(Basic authentication, a 48-hour time log and a depth log, row limits that force partial results).
