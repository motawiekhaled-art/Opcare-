# IPMI connector (`ipmi`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.52 and 12 rule 15 (draft.20). Baseboard management
controllers over IPMI 2.0 LAN (RMCP+, UDP 623): servers, storage and appliances without Redfish, or alongside it.

- **Session:** RMCP+ with the RAKP handshake; cipher suite 17 (HMAC-SHA256, AES-CBC-128) with fallback to 3
  (HMAC-SHA1, AES-CBC-128); an optional BMC key (KG); the User privilege unless Operator is configured. IPMI 1.5
  sessions are not supported (MD5 / plain passwords).
- **Points:** sensors from the SDR repository by name or number (full records: converted with M, B and the exponents,
  thresholds; compact records: state bits), their threshold state and status, chassis status bits, the DCMI power
  reading, SEL and SDR counters, firmware and ids. A reading outside its thresholds has quality "uncertain".
- **Events:** `ipmi.sel` for new SEL entries, decoded (sensor name from the SDR, threshold events with their reading);
  history is not replayed.
- **Read-only (12 rule 15):** only the session commands and Get / Reserve commands listed in the guard leave the
  connector — never Chassis Control, Set, Clear SEL or OEM commands.

| Module | Contents |
|---|---|
| `rmcp.py` | RMCP / RMCP+ framing, RAKP, keys, integrity, AES-CBC, IPMI messages, SDR and reading decoding, the client session |
| `connector.py` | devices, SDR reading, polling, SEL events, browse, test_connection, read_now |

Opcare's own code; `cryptography` (Apache-2.0 / BSD) for AES.

Tests: `python -m pytest connectors/ipmi/tests -q` with `tools/simulators/ipmi_bmc.py` (suites 3 and 17, SDRs,
thresholds, chassis, SEL, DCMI, a fan that fails). In CI (test-only): ipmitool reads the simulator with both cipher
suites, and the connector reads OpenIPMI's `ipmi_sim` (configuration in `tests/openipmi`).
