# Build from the repository root:
#   docker build -f connectors/webrtc/Dockerfile -t opcare/connector-webrtc:1.0.0 .
# Run read-only, non-root, no listening ports: the HTTP offer goes out, and media arrives on the UDP port the connector
# opened for the session (ICE host candidate), as for any WebRTC viewer behind a firewall:
#   docker run --read-only --tmpfs /tmp -v webrtc-data:/data --env-file source.env opcare/connector-webrtc:1.0.0
FROM python:3.12-slim

LABEL org.opencontainers.image.title="Opcare DAQ WebRTC (WHEP) connector" \
      org.opencontainers.image.version="1.0.0" \
      org.opencontainers.image.licenses="LicenseRef-Opcare-Proprietary"

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPCARE_SCHEMA_DIR=/opcare/schemas

# SDK dependencies: paho-mqtt (EPL-2.0/EDL-1.0), jsonschema + referencing (MIT); cryptography (Apache-2.0 / BSD) for
# ECDH, ECDSA, AES and X.509. WHEP, SDP, ICE / STUN, DTLS 1.2, SRTP and RTP are Opcare code; no aiortc, libwebrtc,
# libsrtp, GStreamer or pion is installed and no media is decoded or stored.
RUN pip install --no-cache-dir "paho-mqtt>=2.1,<3" "jsonschema>=4.18" "referencing>=0.30" "cryptography>=42"

COPY connectors/sdk-python/opcare_connector_sdk /app/opcare_connector_sdk
COPY connectors/webrtc/webrtc_connector /app/webrtc_connector
COPY docs/connector-spec/schemas /opcare/schemas
COPY docs/connector-spec/schemas/protocols/webrtc.config.schema.json /opcare/config.schema.json
COPY connectors/webrtc/opcare/manifest.json /opcare/manifest.json

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin opcare && mkdir -p /data && chown 10001 /data
USER 10001
WORKDIR /app
ENTRYPOINT ["python", "-m", "webrtc_connector"]
