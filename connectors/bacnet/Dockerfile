# Build from the repository root:
#   docker build -f connectors/bacnet/Dockerfile -t opcare/connector-bacnet:1.0.0 .
# Run read-only, non-root (spec OSS-DAQ-CON-001 section 2). Answers come back to the UDP port the connector sends
# from; only with connection.local_port set (e.g. 47808) does it bind a fixed port (section 2 rule 4 exception):
#   docker run --read-only --tmpfs /tmp -v bacnet-data:/data --env-file source.env opcare/connector-bacnet:1.0.0
FROM python:3.12-slim

LABEL org.opencontainers.image.title="Opcare DAQ BACnet/IP connector" \
      org.opencontainers.image.version="1.0.0" \
      org.opencontainers.image.licenses="LicenseRef-Opcare-Proprietary"

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPCARE_SCHEMA_DIR=/opcare/schemas

# SDK dependencies only: paho-mqtt (EPL-2.0/EDL-1.0, local broker), jsonschema + referencing (MIT).
# The BACnet stack is Opcare code (standard library only); no BACnet library (bacpypes, BAC0, bacnet-stack) is installed.
RUN pip install --no-cache-dir "paho-mqtt>=2.1,<3" "jsonschema>=4.18" "referencing>=0.30"

COPY connectors/sdk-python/opcare_connector_sdk /app/opcare_connector_sdk
COPY connectors/bacnet/bacnet_connector /app/bacnet_connector
COPY docs/connector-spec/schemas /opcare/schemas
COPY docs/connector-spec/schemas/protocols/bacnet.config.schema.json /opcare/config.schema.json
COPY connectors/bacnet/opcare/manifest.json /opcare/manifest.json

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin opcare && mkdir -p /data && chown 10001 /data
USER 10001
WORKDIR /app
ENTRYPOINT ["python", "-m", "bacnet_connector"]
