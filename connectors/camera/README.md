# IP camera connector (`camera`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.7 (draft.6). Registers an IP camera, NVR channel or encoder
and watches its health and events; **it does not analyse, record or decode video**. Works with ONVIF Profile S / T
cameras (Axis, Hikvision, Dahua, Hanwha, Bosch, Uniview, Milestone-compatible encoders …) and with any camera that
offers an RTSP stream (`onvif: false` with `rtsp_url`).

**Opcare's own ONVIF, RTSP and H.264 / H.265 header code**, standard library only; no video or ONVIF library is used
in the product or its image.

| File | Content |
|---|---|
| `http.py` | Minimal HTTP/1.1 client with TLS and Digest / Basic authentication (also used for RTSP Digest) |
| `onvif.py` | SOAP 1.2 client with WS-UsernameToken PasswordDigest: device information, capabilities / services, profiles, stream URI, event topics, pull-point subscription (create, pull, renew, unsubscribe); DOCTYPE refused |
| `rtsp.py` | RTSP client: OPTIONS, DESCRIBE (SDP), SETUP with RTP interleaved on TCP, PLAY for a few seconds, TEARDOWN; counts frames and bytes, reads parameter sets |
| `h26x.py` | Picture size, profile and level from H.264 and H.265 sequence parameter sets |
| `discovery.py` | WS-Discovery Probe for NetworkVideoTransmitter and ProbeMatch parsing |
| `connector.py` | The connector: stream checks (`online`, `fps`, `bitrate_kbps`, `resolution`, `codec`), ONVIF events as tags with the camera's time stamps, browse (discovery, metrics, profiles, event topics), read_now, test_connection |

- **Read-only (spec 12 and 15.7):** only the ONVIF operations and RTSP methods of the allow-list exist; nothing
  changes camera settings, moves PTZ, switches relays, reboots or updates firmware. Tests check the cameras receive
  nothing else.
- **Bandwidth:** the stream is played only `stream_sample_s` seconds every `default_scan_ms`, then torn down.
- **Quality:** an unreachable stream sets `online` to false (good quality) and the other metrics to 24;
  authentication errors give 0 with `AUTH`.

Tests: `python -m pytest connectors/camera/tests -q` — unit tests and end-to-end runs against
`tools/simulators/onvif_camera.py` (ONVIF with WS-UsernameToken or HTTP Digest, events, RTSP with a synthetic H.264
stream, WS-Discovery). The CI job *camera-interop* also checks real H.264 and H.265 streams from ffmpeg through
mediamtx (MIT), and checks the simulated camera with onvif-zeep-async (MIT), the ONVIF client Home Assistant uses;
all test-only.
