# HL7 v2 over MLLP connector (`hl7`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.14 (draft.8). Receives HL7 v2.x messages over MLLP from
patient-monitor gateways and device integration engines: Philips IntelliBridge / IntelliVue Information Center,
GE CARESCAPE Gateway, Mindray eGateway, Dräger Infinity Gateway, Nihon Kohden, Capsule / Qualcomm, Bernoulli, and
interface engines (Mirth / NextGen Connect, Rhapsody, Cloverleaf) that forward device data.

**Opcare's own parser and MLLP framing**, standard library only. The CI job *medical-interop* checks the parser against
python-hl7 (BSD, test-only).

| File | Content |
|---|---|
| `message.py` | Delimiters from MSH, segments / fields / components / repetitions, escape sequences (`\F\ \S\ \T\ \R\ \E\ \Xhh\ \.br\`), MSH-18 character sets, HL7 DTM timestamps, ACK building |
| `mllp.py` | MLLP framing (VT … FS CR), size limit |
| `connector.py` | Listen mode (fixed port, allowed senders only) or connect mode (to a gateway that serves), ORU^R01 observations (IHE PCD-01), ORU^R40 alarms (IHE PCD-04), point matching, privacy, browse, read_now, test_connection |

- **Read-only (spec 12 rule 6):** the only messages the connector sends are the HL7 acknowledgements the protocol
  requires (`MSA|AA` or `MSA|AE`; `ack: none` for gateways that do not want them). It never sends orders, queries or
  ADT, and nothing goes to a device.
- **Points** match on the observation code (MDC or LOINC, OBX-3), optionally the location (PV1-3, `unit^room^bed`),
  device (OBX-18), sender (MSH-3/4) and sub-id (OBX-4). `field` picks `value`, `abnormal_flags`, `status` or `alarm`.
- **Quality:** OBX-11 `F`/`C`/`R`/`U`/`A` → 192, `P`/`S`/`I`/`O` → 64, others (`X`, `W`, `D`) → 0; abnormal flags and status as point flags.
- **Alarms** (ORU^R40) become `medical.alarm` events with priority as severity, and update `field: "alarm"` points.
- **Patient privacy (spec 14a):** by default patient ids are pseudonymised with HMAC-SHA256 (`p-` + 16 hex), names,
  birth dates and addresses never leave the connector.

Tests: `python -m pytest connectors/hl7/tests -q` against `tools/simulators/hl7_gateway.py`.
