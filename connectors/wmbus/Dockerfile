# Build from the repository root:
#   docker build -f connectors/wmbus/Dockerfile -t opcare/connector-wmbus:1.0.0 .
# Run read-only, non-root, no listening ports (spec OSS-DAQ-CON-001 section 2). A local serial port or USB stick must be
# mapped into the container, e.g. --device /dev/ttyUSB0 (and the user given access to it with --group-add dialout):
#   docker run --read-only --tmpfs /tmp -v wmbus-data:/data --env-file source.env opcare/connector-wmbus:1.0.0
FROM python:3.12-slim

LABEL org.opencontainers.image.title="Opcare DAQ wireless M-Bus connector" \
      org.opencontainers.image.version="1.0.0" \
      org.opencontainers.image.licenses="LicenseRef-Opcare-Proprietary"

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPCARE_SCHEMA_DIR=/opcare/schemas

# SDK dependencies: paho-mqtt (EPL-2.0/EDL-1.0, for the local broker), jsonschema + referencing (MIT); cryptography (Apache-2.0/BSD) for AES and CMAC; pyserial (BSD) for the receiver stick.
# Telegram decoding and the receiver protocols are the connector's own code.
RUN pip install --no-cache-dir "paho-mqtt>=2.1,<3" "jsonschema>=4.18" "referencing>=0.30" "cryptography>=42" "pyserial>=3.5"

COPY connectors/sdk-python/opcare_connector_sdk /app/opcare_connector_sdk
COPY connectors/wmbus/wmbus_connector /app/wmbus_connector
COPY docs/connector-spec/schemas /opcare/schemas
COPY docs/connector-spec/schemas/protocols/wmbus.config.schema.json /opcare/config.schema.json
COPY connectors/wmbus/opcare/manifest.json /opcare/manifest.json

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin opcare && mkdir -p /data && chown 10001 /data
USER 10001
WORKDIR /app
ENTRYPOINT ["python", "-m", "wmbus_connector"]
