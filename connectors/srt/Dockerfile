# Build from the repository root:
#   docker build -f connectors/srt/Dockerfile -t opcare/connector-srt:1.0.0 .
# Run read-only, non-root. Caller streams need no port; a listener stream binds its one UDP port (spec 2 rule 4):
#   docker run --read-only --tmpfs /tmp -v srt-data:/data -p 9000:9000/udp --env-file source.env opcare/connector-srt:1.0.0
FROM python:3.12-slim

LABEL org.opencontainers.image.title="Opcare DAQ SRT stream connector" \
      org.opencontainers.image.version="1.0.0" \
      org.opencontainers.image.licenses="LicenseRef-Opcare-Proprietary"

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPCARE_SCHEMA_DIR=/opcare/schemas

# SDK dependencies: paho-mqtt (EPL-2.0/EDL-1.0), jsonschema + referencing (MIT); cryptography (Apache-2.0 / BSD) for
# AES key wrap and AES-CTR. SRT, MPEG-TS and H.264 / H.265 header reading are Opcare code; no libsrt, ffmpeg or
# GStreamer is installed and no video is decoded or stored.
RUN pip install --no-cache-dir "paho-mqtt>=2.1,<3" "jsonschema>=4.18" "referencing>=0.30" "cryptography>=42"

COPY connectors/sdk-python/opcare_connector_sdk /app/opcare_connector_sdk
COPY connectors/srt/srt_connector /app/srt_connector
COPY docs/connector-spec/schemas /opcare/schemas
COPY docs/connector-spec/schemas/protocols/srt.config.schema.json /opcare/config.schema.json
COPY connectors/srt/opcare/manifest.json /opcare/manifest.json

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin opcare && mkdir -p /data && chown 10001 /data
USER 10001
WORKDIR /app
ENTRYPOINT ["python", "-m", "srt_connector"]
