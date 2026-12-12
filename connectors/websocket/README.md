# WebSocket API connector (`websocket`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.44 and 12 rule 9 (draft.17). Live **JSON feeds pushed over
WebSocket** (`ws://`, `wss://`): cloud and vendor platforms, IoT hubs, energy-market and weather streams, building
and fleet systems, SCADA web gateways.

- Basic, bearer or API-key authentication (header or query); TLS with a private CA or a client certificate.
- Fixed **subscribe messages** from the configuration, sent once after each connection with `${token}`,
  `${api_key}` or `${password}` filled in from the secrets — then the connector only receives.
- Points take one value from the messages they match (`match`: pointers that must equal given values) with a JSON
  pointer (with `[key=value]` segments for arrays), and their time from a second pointer.
- Browse groups the messages by kind (`type`, `event`, `channel` …) and lists their leaves with samples.
- **Read-only:** besides the handshake, the subscribe messages and control frames (ping, pong, close), nothing is
  sent; received messages are never answered.

**Opcare's own WebSocket code** (the SDK's `opcare_connector_sdk/websocket.py`, standard library only).

Tests: `python -m pytest connectors/websocket/tests -q` with `tools/simulators/ws_feed.py` (bearer, API-key and
in-message authentication, reconnection, non-JSON lines); with the `websockets` library (BSD) installed, as in CI, a
feed served by it is read the same way (test-only, never in the image).
