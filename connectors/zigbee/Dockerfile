# Build from the repository root:
#   docker build -f connectors/zigbee/Dockerfile -t opcare/connector-zigbee:1.0.0 .
# Run read-only, non-root (outbound connections only, no port to publish):
#   docker run --read-only --tmpfs /tmp -v zigbee-data:/data --env-file source.env opcare/connector-zigbee:1.0.0
FROM python:3.12-slim

LABEL org.opencontainers.image.title="Opcare DAQ Zigbee connector" \
      org.opencontainers.image.version="1.0.0" \
      org.opencontainers.image.licenses="LicenseRef-Opcare-Proprietary"

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPCARE_SCHEMA_DIR=/opcare/schemas

# SDK dependencies: paho-mqtt (EPL-2.0/EDL-1.0, the SDK's link to the edge broker), jsonschema + referencing (MIT).
# The rest — MQTT towards Zigbee2MQTT, deCONZ REST and WebSocket, exposes handling — is Opcare code: no zigbee-herdsman, zigpy or deCONZ library.
RUN pip install --no-cache-dir "paho-mqtt>=2.1,<3" "jsonschema>=4.18" "referencing>=0.30"

COPY connectors/sdk-python/opcare_connector_sdk /app/opcare_connector_sdk
COPY connectors/zigbee/zigbee_connector /app/zigbee_connector
COPY docs/connector-spec/schemas /opcare/schemas
COPY docs/connector-spec/schemas/protocols/zigbee.config.schema.json /opcare/config.schema.json
COPY connectors/zigbee/opcare/manifest.json /opcare/manifest.json

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin opcare && mkdir -p /data && chown 10001 /data
USER 10001
WORKDIR /app
ENTRYPOINT ["python", "-m", "zigbee_connector"]
