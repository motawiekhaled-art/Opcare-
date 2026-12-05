# CoAP connector (`coap`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.25 (draft.12). Reads constrained devices and gateways that
serve CoAP (RFC 7252): sensor nodes, Thread / 6LoWPAN border routers, smart meters, building controllers. Over UDP
(port 5683) or DTLS 1.2 with a pre-shared key (port 5684).

**Opcare's own CoAP, DTLS, CBOR and SenML code** in the SDK (`opcare_connector_sdk/coap.py`, `dtls.py`). The only
dependency is `cryptography` (Apache-2.0 / BSD) for AES-128 in DTLS; no CoAP or DTLS library (aiocoap, tinydtls,
Californium) is in the product or its image.

| File | Content |
|---|---|
| `opcare_connector_sdk/coap.py` | Messages and options, confirmable retransmission, deduplication, Observe (RFC 7641), block-wise (RFC 7959), link format (RFC 6690), CBOR (RFC 8949), SenML JSON / CBOR (RFC 8428) |
| `opcare_connector_sdk/dtls.py` | DTLS 1.2 PSK client and server (RFC 6347, RFC 4279): cookies, flights and retransmission, fragmentation, replay window; TLS_PSK_WITH_AES_128_CCM_8 and TLS_PSK_WITH_AES_128_CBC_SHA256 |
| `connector.py` | Points to GETs and observations, values from text / JSON / CBOR / SenML, response codes to quality, browse from `/.well-known/core`, test_connection |

- **Read-only (spec 12 and 15.25):** only GET (with or without Observe) is sent. No POST, PUT, DELETE, FETCH or PATCH.
- **Observe:** `observe: true` takes notifications as values; a device that does not support Observe is polled. An
  observation silent for longer than its Max-Age + 30 s is registered again.
- **Wrong key:** a DTLS handshake with a wrong key gets no answer to our Finished (the device drops it silently); the
  error says the key or identity is the likely cause.

Tests: `python -m pytest connectors/coap/tests -q` — codec and CBOR (RFC 8949 vectors), SenML, link format, the
connector over UDP and DTLS against `tools/simulators/coap_device.py`. Independent peers, test-only: OpenSSL
`s_server` / `s_client` for DTLS (`connectors/sdk-python/tests/test_dtls.py`) and aiocoap (MIT) as a CoAP server for the
connector and a client of the simulator. The CI job *iot-interop* installs them.
