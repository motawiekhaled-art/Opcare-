# Redfish connector (`redfish`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.51 and 12 rule 14 (draft.20). Server and chassis management
controllers (iDRAC, iLO, XClarity, OpenBMC and any DMTF Redfish service) read over HTTPS — one source for a rack or
a row of servers.

- **Discovery:** the service root, Systems, Chassis and Managers collections, each chassis' Sensors collection and
  the older Thermal / Power resources, and the log services' entries. `$expand` is used when the service offers it.
- **Points:** a sensor by name or id (`{device, sensor: "CPU1 Temp"}`; fields reading, health, state, thresholds),
  summaries (system / rollup / chassis / BMC health, power state, power draw and capacity, model, serial, BIOS and
  BMC firmware, log entries) or any property of any resource (`{resource, pointer}`). Health as text, as 0 / 1 / 2
  (OK / Warning / Critical) or as a bool. A reading whose health is not OK is reported with quality "uncertain".
- **Events:** `redfish.log` for new SEL / event log entries (history is not replayed), `redfish.health` when the
  health of the system or a sensor changes.
- **Authentication:** Redfish sessions (login once, X-Auth-Token, logout on stop; a new login when the session
  expires) or basic. BMCs' self-signed certificates: trust the BMC's CA (`tls.ca_cert_ref`) or, knowingly,
  `insecure_skip_verify`.
- **Read-only (12 rule 14):** GET only; the session login (POST to Sessions) and logout (DELETE of that session) are
  the only other requests, guarded as SESSION_LOGIN / SESSION_LOGOUT.

**All Opcare's own code**, standard library only.

Tests: `python -m pytest connectors/redfish/tests -q` with `tools/simulators/redfish_bmc.py` (HTTPS with a
self-signed certificate, sessions, Thermal / Power or Sensors with `$expand`, a fan that fails and is logged). In CI
(test-only): the connector reads the DMTF's public-rackmount1 mockup through the DMTF Redfish Mockup Server, and the
DMTF python-redfish-library logs in to the simulator.
