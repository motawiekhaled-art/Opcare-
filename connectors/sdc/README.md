# IEEE 11073 SDC connector (`sdc`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.16 (draft.8). Reads point-of-care medical devices that
implement IEEE 11073-20701 SDC (BICEPS 11073-10207, MDPWS 11073-20702): patient monitors, ventilators, anaesthesia
workstations, infusion pumps and OR integration systems (Dräger, B. Braun, SurgiTAIX, Karl Storz OR1 and others in the
OR.NET ecosystem).

**Opcare's own SOAP / WS-Discovery / BICEPS code**, standard library only. The CI job *medical-interop* runs it against
an sdc11073 provider (MIT, test-only).

| File | Content |
|---|---|
| `soap.py` | SOAP 1.2 envelopes, WS-Addressing, WS-Discovery Probe / Resolve, WS-Transfer Get (metadata), BICEPS GetMdib and GetMdState, safe XML parsing (no DTD / entities) |
| `connector.py` | Device location (EPR via discovery, or a fixed address), MDIB descriptors, GetMdState polling, validity → quality, alert presence → events, browse, read_now, test_connection |

- **Read-only (spec 12):** the only requests are Probe, Resolve, Get (metadata), GetMdib and GetMdState. No
  SetValue, SetString, Activate, SetAlertState or context changes; the connector holds no subscriptions.
- **Points** address a descriptor `handle` on a configured `device`; `field` picks `value`, `validity` or `presence`.
- **Quality:** MeasurementValidity `Vld`/`Vldated` → 192, `Ong`/`Qst`/`Calib` → 64, `Inv`/`NA` → 0; device lost → 24.
- **Patient privacy (spec 14a):** context states (patient, location) are never read.
- **TLS:** SDC devices normally require mutual TLS; give the client certificate, key and CA in `connection.tls`.

Tests: `python -m pytest connectors/sdc/tests -q` against `tools/simulators/sdc_monitor.py`.
