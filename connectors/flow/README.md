# Flow collector (`flow`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.43 and 2 rule 4 (draft.17). Routers, switches, firewalls and
load balancers export **NetFlow v5 / v9, IPFIX or sFlow v5** to one UDP collector on the edge node; each configured
exporter is a device.

- Traffic metrics per exporter over a sliding window: bytes, bits, packets and flows per second, distinct
  conversations, and top sources / destinations / conversations / ports, each with an optional filter (protocol,
  host or CIDR, ports, interfaces) — e.g. "Modbus traffic to the PLC subnet in bit/s".
- sFlow interface counters as rates: in/out bit/s, packets/s, utilisation, errors, discards, status, speed.
- Templates (v9, IPFIX, options templates with the sampling interval), enterprise and variable-length fields; sampled
  counts multiplied by the sampling rate. Datagrams from exporters that are not configured are dropped and listed in
  browse.
- **Read-only:** the collector only receives (guard `RECEIVE`); it sends nothing.

**Opcare's own decoders** (`flows.py`), standard library only.

Tests: `python -m pytest connectors/flow/tests -q`: the decoders, and the connector with
`tools/simulators/flow_exporter.py` (NetFlow v5 / v9, IPFIX and sFlow exporters, a missing template, an unknown
exporter). With the `netflow` package (MIT) and tshark (GPL, a separate program) installed, as in CI, the same
datagrams are decoded by both and every field must agree (test-only, never in the image).
