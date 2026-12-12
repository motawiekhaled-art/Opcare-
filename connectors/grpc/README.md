# gRPC connector (`grpc`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.45 and 12 rule 10 (draft.17). gRPC over HTTP/2 (TLS with
ALPN `h2`, or cleartext with prior knowledge), in two modes:

- **`gnmi`** — streaming telemetry from network devices with OpenConfig or vendor YANG paths:
  `openconfig:/interfaces/interface[name=Ethernet1]/state/counters/in-octets`. Capabilities, then one Subscribe
  (STREAM; SAMPLE, ON_CHANGE or TARGET_DEFINED per path) or a Get per scan. JSON / JSON_IETF containers are flattened
  into leaf paths; counters can be published as per-second rates (`rate`, `rate_factor: 8` for bit/s).
- **`generic`** — any gRPC service with **server reflection** (v1, else v1alpha): the request is JSON in the
  configuration, the response is decoded with the descriptors the server sends, and a JSON pointer picks the value
  (`/tanks/[id=TK-2]/level_m`). Unary methods are polled; server-streaming methods stay open.
- Password metadata (gNMI), bearer tokens and fixed metadata; TLS with a private CA or a client certificate.
- **Read-only (12 rule 10):** gNMI `Set` does not exist in the code. A generic method is called only when its name
  starts with a read verb (Get, List, Read, Query, Search, Watch, Subscribe, Stream, Fetch, Describe, Lookup, Find,
  Count, Check, Monitor) and reflection describes it as unary or server-streaming.

| Module | Contents |
|---|---|
| `hpack.py` | HPACK (RFC 7541): static and dynamic tables, Huffman coding |
| `h2.py` | HTTP/2 (RFC 9113): frames, SETTINGS, flow control, client and server roles |
| `protobuf.py` | proto3 wire format, message registries built by hand or from FileDescriptorProto, well-known types |
| `grpc.py` | gRPC over HTTP/2: framing, status, metadata, deadlines; a small server for the simulators |
| `reflection.py` | server reflection client (and server for the simulators) |
| `gnmi.py` | gNMI messages, path notation, TypedValue decoding, notification flattening |
| `connector.py` | the connector |

**All Opcare's own code**, standard library only — no grpcio, protobuf or h2 in the image.

Tests: `python -m pytest connectors/grpc/tests -q` with `tools/simulators/gnmi_target.py` (a switch with OpenConfig
paths) and `tools/simulators/grpc_service.py` (a plant service with reflection, including a write, a client-streaming
and a bidirectional method that must never be called). Interoperability, as in CI (test-only, never in the image):
grpcio + grpcio-reflection (Apache-2.0) serving `tests/plant.proto` and a gNMI server on pygnmi's stubs (BSD-3) for the
connector; pygnmi and grpcio's reflection client against the simulators; hpack (MIT) and the protobuf runtime for
the codecs; grpcurl (MIT) and gnmic (Apache-2.0) command-line clients.
