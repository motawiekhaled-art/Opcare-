# LwM2M server connector (`lwm2m`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.26 (draft.12). OMA Lightweight M2M 1.0 / 1.1 / 1.2 devices
(NB-IoT and LTE-M meters, trackers, sensors) register with this connector, which is their LwM2M server over CoAP
(UDP 5683) and CoAP over DTLS 1.2 PSK (UDP 5684).

**Opcare's own code** on the SDK's CoAP and DTLS (see `connectors/coap/README.md`); `cryptography` is the only
dependency. No Leshan, Wakaama or Anjay code is in the product.

| File | Content |
|---|---|
| `codec.py` | TLV, LwM2M JSON, SenML JSON / CBOR and text payloads; names and types of the OMA objects (Server, Device, Connectivity, Firmware, Location) and the IPSO smart objects |
| `connector.py` | Registration interface (Register, Update, De-register, lifetime), security checks, Read with format fallback, Observe, queue mode, browse by object / instance / resource, test_connection |

- **Read-only (spec 12 and 15.26):** it answers registrations and sends Read and Observe only. No Write,
  Write-Attributes, Execute, Create, Delete, Bootstrap or firmware update.
- **Listening ports (spec 2 rule 4):** the container binds its two UDP ports; map them with
  `-p 5683:5683/udp -p 5684:5684/udp`. Only configured endpoints are served (others get 4.03 and appear in browse so
  they can be added); over DTLS an endpoint must register with its own PSK identity.
- **Queue mode:** devices with binding `UQ` are read only while awake (93 s after any message from them).
- **No bootstrap server:** devices are provisioned with this server's address, their endpoint name and PSK.

Tests: `python -m pytest connectors/lwm2m/tests -q` — codecs, registration, values, browse, security, lifetime expiry
and queue mode against `tools/simulators/lwm2m_device.py`. With `LESHAN_CLIENT_JAR` set (CI job *iot-interop*), the
Eclipse Leshan demo client (EPL-2.0, test-only) registers with the connector over DTLS as an independent device.
