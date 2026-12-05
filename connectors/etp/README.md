# ETP 1.2 connector (`etp`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.35 (draft.14). Streams real-time channels from an Energistics
Transfer Protocol 1.2 store (WITSML 2.0 stores, rig-site aggregators, OSDU real-time services).

- Each configured data object (a Log or ChannelSet URI) is a device; points name channel mnemonics.
- Session as customer of Discovery (3) and ChannelSubscribe (21): `GetResources`, `GetChannelMetadata`,
  `SubscribeChannels` from the last index published (kept in `/data`), so time-indexed data missed in an outage is
  back-filled up to `backfill_h` and published as records with the channel's own time.
- Basic or bearer authentication, TLS with an optional site CA.

**Opcare's own code**, standard library only: `ws.py` (WebSocket, RFC 6455), `avro.py` (Avro binary encoding driven by
`etp12.avsc.json`, the ETP 1.2 schema from Energistics etptypes, Apache-2.0) and `etp.py` (the session).

- **Read-only (spec 12 and 15.35):** Core session messages, Discovery and ChannelSubscribe reads only; never Store,
  ChannelDataLoad, Transaction or any producer role.

Tests: `python -m pytest connectors/etp/tests -q` against `tools/simulators/etp_store.py`. Independent peers, test-only:
fastavro with the etptypes schemas decodes our messages byte for byte, and a websockets client built on etptypes reads
our simulated store — in the CI job *oil-gas-interop*.
