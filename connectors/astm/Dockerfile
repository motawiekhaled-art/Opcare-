# Build from the repository root:
#   docker build -f connectors/astm/Dockerfile -t opcare/connector-astm:1.0.0 .
# Run read-only, non-root (spec OSS-DAQ-CON-001 section 2):
#   docker run --read-only --tmpfs /tmp -p 5001:5001 -v astm-data:/data --env-file source.env opcare/connector-astm:1.0.0
# Serial analyzers: add --device /dev/ttyUSB0 (and --group-add dialout).
FROM python:3.12-slim

LABEL org.opencontainers.image.title="Opcare DAQ ASTM E1394 / LIS2-A2 connector" \
      org.opencontainers.image.version="1.0.0" \
      org.opencontainers.image.licenses="LicenseRef-Opcare-Proprietary"

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPCARE_SCHEMA_DIR=/opcare/schemas

# SDK dependencies plus pyserial (BSD-3-Clause) for RS-232 analyzers. The ASTM stack is Opcare code.
# paho-mqtt (EPL-2.0/EDL-1.0, local broker), jsonschema + referencing (MIT).
RUN pip install --no-cache-dir "paho-mqtt>=2.1,<3" "jsonschema>=4.18" "referencing>=0.30"
RUN pip install --no-cache-dir "pyserial>=3.5,<4"

COPY connectors/sdk-python/opcare_connector_sdk /app/opcare_connector_sdk
COPY connectors/astm/astm_connector /app/astm_connector
COPY docs/connector-spec/schemas /opcare/schemas
COPY docs/connector-spec/schemas/protocols/astm.config.schema.json /opcare/config.schema.json
COPY connectors/astm/opcare/manifest.json /opcare/manifest.json

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin opcare && mkdir -p /data && chown 10001 /data
USER 10001
WORKDIR /app
ENTRYPOINT ["python", "-m", "astm_connector"]
