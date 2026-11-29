# ASTM E1394 / LIS2-A2 connector (`astm`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.15 (draft.8). Receives results from clinical-laboratory
analyzers that speak ASTM E1381 / E1394 (CLSI LIS1-A / LIS2-A2): Roche cobas, Siemens Atellica / ADVIA / Dimension,
Abbott Architect / Alinity, Beckman Coulter AU / DxH, Sysmex XN, Mindray BC / BS, bioMérieux VITEK, Ortho VITROS,
blood-gas and point-of-care analyzers, and middleware that speaks the same protocol.

**Opcare's own ASTM stack**; pyserial (BSD-3-Clause) is used only to open RS-232 ports.

| File | Content |
|---|---|
| `protocol.py` | E1381 low-level link (ENQ / ACK / NAK / EOT, STX … ETB/ETX checksum frames, frame numbers, repeats, 30 s timeout) and E1394 records (H, P, O, R, C, Q, L) with delimiters from the header |
| `connector.py` | TCP listen (allowed senders), TCP connect, or serial; framing `e1381` or `none` (raw records over TCP), results to points, privacy, browse, read_now, test_connection |

- **Read-only (spec 12 rule 6):** it only answers the link layer (ACK / NAK). It never sends orders, host queries
  or worklists; analyzer queries (Q records) are counted as `queries_unanswered`.
- **Points** match on the test code (R-3 universal test id, any component), optionally sender and instrument.
  `field` picks `value`, `abnormal_flag`, `status` or `units`. Every result is published (`record`), even when it
  repeats the last value.
- **Quality:** result status `F`/`C`/`R`/`V`/`M` → 192, `P`/`S`/`I`/`Q` → 64, `X`/`N`/`D` → 0; `<` / `>` results flagged `LT` / `GT`.
- **Patient privacy (spec 14a):** P-record ids pseudonymised, names and birth dates dropped.

Tests: `python -m pytest connectors/astm/tests -q` against `tools/simulators/astm_analyzer.py`, over TCP and a
pseudo-terminal serial line, including checksum errors and repeated frames.
