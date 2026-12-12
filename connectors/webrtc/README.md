# WebRTC connector (`webrtc`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.58 and 12 rule 20 (draft.21). Watches low-latency live
streams offered by WHEP (WebRTC-HTTP Egress Protocol, RFC 9725) — MediaMTX, Janus, Wowza, OvenMediaEngine,
Millicast / Dolby, Cloudflare Stream, camera gateways and encoders — as a receive-only viewer.

- **Session:** the SDP offer POSTed to the endpoint (bearer token when set), ICE as controlling agent with host
  candidates and consent freshness, DTLS 1.2 (ECDHE X25519 / P-256, ECDSA or RSA certificates checked against the
  SDP fingerprint, AES-128-GCM, extended master secret) and SRTP (AES_CM_128_HMAC_SHA1_80); DELETE of the session
  when it is closed.
- **Measurements:** online, receiving, time to answer / ICE / DTLS / first media; video codec, resolution (H.264
  and H.265 SPS, VP8 key frames, VP9 scalability structure), frame rate, bitrate, packets lost, loss %, jitter,
  freezes; audio codec, bitrate, loss and jitter. `webrtc.stream_down` when a session drops.
- **Monitoring:** `continuous` (the session stays open) or `sample` (open, measure `sample_s`, close).
- **Read-only (12 rule 20):** one POST of the offer and one DELETE of that session; on the media path only STUN and
  the DTLS handshake. No RTP or RTCP is ever sent — not even receiver reports, NACK or PLI.

**All Opcare's own code**; `cryptography` provides the primitives.

Tests: `python -m pytest connectors/webrtc/tests -q` with `tools/simulators/whep_server.py` (a WHEP media server:
ICE-lite, DTLS server, H.264 and Opus over SRTP, loss, stream stop, bearer token). In CI (test-only): aiortc serves
H.264 and VP8 over WHEP (OpenSSL DTLS, libsrtp), and MediaMTX (pion) serves a stream ffmpeg publishes to it.
