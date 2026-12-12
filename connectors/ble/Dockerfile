# Build from the repository root:
#   docker build -f connectors/ble/Dockerfile -t opcare/connector-ble:1.0.0 .
# Run read-only, non-root (outbound connections only, no port to publish):
#   docker run --read-only --tmpfs /tmp -v ble-data:/data --env-file source.env opcare/connector-ble:1.0.0
FROM python:3.12-slim

LABEL org.opencontainers.image.title="Opcare DAQ Bluetooth LE sensor connector" \
      org.opencontainers.image.version="1.0.0" \
      org.opencontainers.image.licenses="LicenseRef-Opcare-Proprietary"

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPCARE_SCHEMA_DIR=/opcare/schemas

# SDK dependencies: paho-mqtt (EPL-2.0/EDL-1.0, the SDK's link to the edge broker), jsonschema + referencing (MIT); cryptography (Apache-2.0 / BSD) for AES-CCM.
# The rest — MQTT towards the gateways and the BTHome / Ruuvi / iBeacon / Eddystone decoders — is Opcare code: no BlueZ, bleak or BLE library.
RUN pip install --no-cache-dir "paho-mqtt>=2.1,<3" "jsonschema>=4.18" "referencing>=0.30" "cryptography>=42"

COPY connectors/sdk-python/opcare_connector_sdk /app/opcare_connector_sdk
COPY connectors/ble/ble_connector /app/ble_connector
COPY docs/connector-spec/schemas /opcare/schemas
COPY docs/connector-spec/schemas/protocols/ble.config.schema.json /opcare/config.schema.json
COPY connectors/ble/opcare/manifest.json /opcare/manifest.json

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin opcare && mkdir -p /data && chown 10001 /data
USER 10001
WORKDIR /app
ENTRYPOINT ["python", "-m", "ble_connector"]
