# NETCONF connector (`netconf`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.54 and 12 rule 16 (draft.20). Routers, switches, optical
transport and other telecom equipment over NETCONF 1.0 / 1.1 (RFC 6241) on SSH (RFC 6242).

- **Points:** YANG schema-node paths, module-qualified like RESTCONF / gNMI, list entries by key:
  `/ietf-interfaces:interfaces/interface[name='ge-0/0/1']/statistics/in-octets`. Module names become namespaces from
  the device's hello (or the connection's `namespaces` map). Read with `<get>` (state and configuration) or
  `<get-config>` on running; all paths of a device in one subtree-filtered request per cycle. Aggregates over
  several nodes (count, sum, mean, min, max) and counter rates.
- **Events:** with `notifications`, an RFC 5277 subscription on its own session; each notification becomes a
  `netconf.notification` event (alarm severities mapped when the notification carries one).
- **Browse:** the modules with data, then the data itself — containers, list entries by their key, leaves.
- **SSH:** password or private key; host keys can be pinned per device (SHA256 fingerprint).
- **Read-only (12 rule 16):** only hello, get, get-config, get-schema, create-subscription and close-session.

Opcare's own NETCONF code; asyncssh (EPL-2.0, used unmodified as a library) for SSH.

Tests: `python -m pytest connectors/netconf/tests -q` with `tools/simulators/netconf_device.py` (an edge router:
ietf-interfaces, ietf-system, optics, link flaps as notifications; base:1.0 and 1.1). In CI (test-only): ncclient talks
to the simulator, yanglint validates its data against the published YANG modules, and the connector reads a
Netopeer2 server.
