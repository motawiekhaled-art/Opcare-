# FHIR R4 connector (`fhir`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.17 (draft.8). Reads Observations from HL7 FHIR R4 servers:
EHRs (Epic, Oracle Health / Cerner, InterSystems HealthShare, MEDITECH), device-integration platforms that expose
FHIR, and open servers (HAPI FHIR, Microsoft Azure Health Data Services, Google Cloud Healthcare API, AWS HealthLake).

**Opcare code on the standard library**; cryptography (Apache-2.0 / BSD) signs SMART client assertions.

| File | Content |
|---|---|
| `client.py` | GET requests, same-origin paging, no redirects, basic / bearer / OAuth 2.0 client credentials / SMART Backend Services (RS384 or ES384 JWT), OperationOutcome errors |
| `connector.py` | Configured searches (`latest` or `history` with a saved `_lastUpdated` mark), Observation → points (code, component, device), status / interpretation / dataAbsentReason, privacy, browse, read_now, test_connection |

- **Read-only (spec 12):** only `GET` and the token request. No create, update, patch, delete, transaction or
  `$operation`.
- **Points** name a `search` and an Observation `code` (`system|code` or a bare code), optionally a `component`
  (blood pressure) and `device`. `field` picks `value`, `status` or `interpretation`.
- **Quality:** status `final`/`amended`/`corrected` → 192, `preliminary`/`registered` → 64,
  `cancelled`/`entered-in-error` or dataAbsentReason → 0; interpretation codes as flags.
- **Patient privacy (spec 14a):** the subject reference is pseudonymised; no Patient resource is read.

Tests: `python -m pytest connectors/fhir/tests -q` against `tools/simulators/fhir_server.py`; with
`OPCARE_FHIR_HAPI=http://host:8080/fhir` also against a HAPI FHIR server (CI job *medical-interop*).
