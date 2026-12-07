# SunSpec connector (`sunspec`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.42 (draft.16). Solar inverters, battery systems, meters,
trackers and other DER that publish **SunSpec information models** over Modbus TCP or RTU.

- The device's map is discovered ('SunS' at 40000, 0 or 50000, then the model chain), so points name a model and a
  point — `{"model": 103, "point": "W"}`, `{"model": 160, "point": "module[2].DCW"}` — instead of registers.
- Every scan reads whole models, so scale factors come from the same reading as their values; "not implemented"
  values are flagged; enumerations and bit fields as numbers or names. A changed map (firmware update) is
  discovered again.
- **Read-only:** Modbus function code 3 only, through the Modbus connector's read-only link; control models are only
  read.

**Opcare's own SunSpec decoder** (`sunspec.py`). The model definitions (`sunspec_connector/models.json`) are
converted by `tools/gen_models.py` from the SunSpec Alliance's model repository (https://github.com/sunspec/models,
Apache-2.0; the same files ship in pysunspec2).

Tests: `python -m pytest connectors/sunspec/tests -q`: the decoder, and the connector with
`tools/simulators/sunspec_sim.py` (inverter, battery and meter, a map at 0, a firmware update, an offline unit); with
pysunspec2 (Apache-2.0) installed, as in CI, its own client scans the same devices and every value must agree
(test-only, never in the image).
