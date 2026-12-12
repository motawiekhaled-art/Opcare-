# OCPP connector (`ocpp`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.41 and 12 rule 8 (draft.16). A **read-only, transparent
proxy** for EV chargers speaking OCPP 1.6J or 2.0.1.

- Chargers are pointed at the edge node (`ws(s)://<edge>:9000/<prefix>/<ChargePointId>`) instead of their central
  system (CSMS). For each charger the connector opens the same WebSocket to the real CSMS (same charge point id, same
  subprotocols, the charger's own Basic-auth header) and only then accepts the charger, with the subprotocol the CSMS
  chose. Every frame is then forwarded unchanged in both directions and read on the way.
- Values: connector / EVSE status and error code, charging state, transaction id, session energy and duration,
  every measurand (energy register, power, current and voltage per phase, SoC, temperature …) normalised to base
  units with the charger's timestamps, and per charger online, vendor, model, serial and firmware. Events: faults,
  transactions, the CSMS's change requests (remote start / stop, reset, configuration keys, availability, firmware,
  charging profiles), 2.0.1 NotifyEvent alerts.
- **Read-only (spec 12 rule 8):** the connector never builds or answers an OCPP message. If the CSMS is down, the
  charger's connection is refused (HTTP 502) and the charger keeps its data, as it would anyway. ID tags / tokens are
  personal data and never published or logged.
- Unknown charge point ids are forwarded (the CSMS decides) but not published, or refused with
  `unknown_chargers: refuse`; browse lists them to be added.

**Opcare's own code**: WebSocket (`opcare_connector_sdk.websocket`, shared with the ETP connector) and OCPP-J
(`ocpp.py`) on the standard library.

Tests: `python -m pytest connectors/ocpp/tests -q`: framing and message reading, the proxy with
`tools/simulators/ocpp_sim.py` (a CSMS and 1.6J / 2.0.1 chargers: pass-through, Basic auth, a CSMS outage, unknown
chargers), and — with the `ocpp` (MIT) and `websockets` (BSD) libraries installed, as in CI — charge points and a
central system built on mobilityhouse/ocpp talking through the proxy (test-only, never in the image).
