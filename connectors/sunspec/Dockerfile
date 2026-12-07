# Build from the repository root:
#   docker build -f connectors/sunspec/Dockerfile -t opcare/connector-sunspec:1.0.0 .
# Run read-only, non-root, no listening ports (spec OSS-DAQ-CON-001 section 2):
#   docker run --read-only --tmpfs /tmp -v sunspec-data:/data --env-file source.env opcare/connector-sunspec:1.0.0
FROM python:3.12-slim

LABEL org.opencontainers.image.title="Opcare DAQ SunSpec connector" \
      org.opencontainers.image.version="1.0.0" \
      org.opencontainers.image.licenses="LicenseRef-Opcare-Proprietary"

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPCARE_SCHEMA_DIR=/opcare/schemas

# SDK dependencies: paho-mqtt (EPL-2.0/EDL-1.0), jsonschema + referencing (MIT).
# pyserial-asyncio (BSD) is only needed for Modbus RTU on a local serial port.
# The Modbus link is the Modbus connector's read-only code; the SunSpec decoder is Opcare's own; the model
# definitions (sunspec_connector/models.json) come from the SunSpec Alliance's models repository (Apache-2.0).
RUN pip install --no-cache-dir "paho-mqtt>=2.1,<3" "jsonschema>=4.18" "referencing>=0.30" "pyserial-asyncio>=0.6"

COPY connectors/sdk-python/opcare_connector_sdk /app/opcare_connector_sdk
COPY connectors/modbus/modbus_connector /app/modbus_connector
COPY connectors/sunspec/sunspec_connector /app/sunspec_connector
COPY docs/connector-spec/schemas /opcare/schemas
COPY docs/connector-spec/schemas/protocols/sunspec.config.schema.json /opcare/config.schema.json
COPY connectors/sunspec/opcare/manifest.json /opcare/manifest.json

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin opcare && mkdir -p /data && chown 10001 /data
USER 10001
WORKDIR /app
ENTRYPOINT ["python", "-m", "sunspec_connector"]
