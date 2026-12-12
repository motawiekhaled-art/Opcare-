# SRT stream connector (`srt`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.55 and 12 rule 17 (draft.21). Watches SRT (Secure Reliable
Transport) contribution and distribution streams — encoders, gateways, outside-broadcast vans, cloud ingest — and
reports their health and what they carry. No picture is decoded or stored.

- **SRT:** HSv5 handshake as caller (the connector calls an encoder's listener) or listener (a sender pushes to the
  connector; only from `allowed_senders`, spec 2 rule 4), stream id, passphrase encryption (PBKDF2 key, AES key wrap,
  AES-CTR with 128 / 192 / 256-bit keys), ACK / NAK / ACKACK as a receiver must send them, retransmitted packets put
  back in order within the latency window.
- **Stream metrics:** online, bitrate, packets received / lost / dropped / retransmitted, loss %, round-trip time,
  negotiated latency, encryption, peer SRT version, stream id, connected time.
- **From the MPEG-TS:** programmes, video codec (H.264, H.265, MPEG-2 …), resolution (from the SPS), frame rate (from
  PTS), audio codec, continuity errors.
- **Monitoring:** `continuous` (the connection stays open; values every scan) or `sample` (connect, measure
  `sample_s` seconds, disconnect — for senders that take one receiver at a time). Event `srt.stream_down` when a
  stream drops.
- **Read-only (12 rule 17):** the connector is a receiver: handshake, ACK, NAK, keepalive and shutdown; never a data
  packet.

**All Opcare's own code**; `cryptography` provides AES. No libsrt, ffmpeg or GStreamer in the image.

Tests: `python -m pytest connectors/srt/tests -q` with `tools/simulators/srt_source.py` (an SRT encoder: H.264 + AAC in
MPEG-TS, listener or caller, encryption, stream id, packet loss and retransmission). In CI (test-only): libsrt through
ffmpeg (the connector calls ffmpeg's SRT listener, plain, encrypted and with a wrong passphrase), ffprobe reads the
simulator, and srt-live-transmit pushes a stream into the connector's listener.
