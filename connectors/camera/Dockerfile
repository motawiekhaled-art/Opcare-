# Build from the repository root:
#   docker build -f connectors/camera/Dockerfile -t opcare/connector-camera:1.0.0 .
# Run read-only, non-root, no listening ports (spec OSS-DAQ-CON-001 section 2); browse sends one WS-Discovery probe
# from a free UDP port:
#   docker run --read-only --tmpfs /tmp -v camera-data:/data --env-file source.env opcare/connector-camera:1.0.0
FROM python:3.12-slim

LABEL org.opencontainers.image.title="Opcare DAQ IP camera connector (ONVIF / RTSP)" \
      org.opencontainers.image.version="1.0.0" \
      org.opencontainers.image.licenses="LicenseRef-Opcare-Proprietary"

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPCARE_SCHEMA_DIR=/opcare/schemas

# SDK dependencies only: paho-mqtt (EPL-2.0/EDL-1.0, local broker), jsonschema + referencing (MIT).
# ONVIF, RTSP and H.264/H.265 header reading are Opcare code (standard library only); no ffmpeg, GStreamer, OpenCV,
# zeep or onvif package is installed, and no video is decoded or stored.
RUN pip install --no-cache-dir "paho-mqtt>=2.1,<3" "jsonschema>=4.18" "referencing>=0.30"

COPY connectors/sdk-python/opcare_connector_sdk /app/opcare_connector_sdk
COPY connectors/camera/camera_connector /app/camera_connector
COPY docs/connector-spec/schemas /opcare/schemas
COPY docs/connector-spec/schemas/protocols/camera.config.schema.json /opcare/config.schema.json
COPY connectors/camera/opcare/manifest.json /opcare/manifest.json

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin opcare && mkdir -p /data && chown 10001 /data
USER 10001
WORKDIR /app
ENTRYPOINT ["python", "-m", "camera_connector"]
