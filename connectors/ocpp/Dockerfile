# Build from the repository root:
#   docker build -f connectors/ocpp/Dockerfile -t opcare/connector-ocpp:1.0.0 .
# Run read-only, non-root (spec OSS-DAQ-CON-001 section 2). It binds the one TCP port bind_port for the chargers (spec 2 rule 4)
# and connects out to the central system: publish the port, e.g. -p 9000:9000:
#   docker run --read-only --tmpfs /tmp -v ocpp-data:/data --env-file source.env opcare/connector-ocpp:1.0.0
FROM python:3.12-slim

LABEL org.opencontainers.image.title="Opcare DAQ OCPP proxy connector" \
      org.opencontainers.image.version="1.0.0" \
      org.opencontainers.image.licenses="LicenseRef-Opcare-Proprietary"

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPCARE_SCHEMA_DIR=/opcare/schemas

# SDK dependencies: paho-mqtt (EPL-2.0/EDL-1.0, for the local broker), jsonschema + referencing (MIT).
# Nothing else: WebSocket (the SDK's) and OCPP-J are Opcare's own code on the standard library.
RUN pip install --no-cache-dir "paho-mqtt>=2.1,<3" "jsonschema>=4.18" "referencing>=0.30"

COPY connectors/sdk-python/opcare_connector_sdk /app/opcare_connector_sdk
COPY connectors/ocpp/ocpp_connector /app/ocpp_connector
COPY docs/connector-spec/schemas /opcare/schemas
COPY docs/connector-spec/schemas/protocols/ocpp.config.schema.json /opcare/config.schema.json
COPY connectors/ocpp/opcare/manifest.json /opcare/manifest.json

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin opcare && mkdir -p /data && chown 10001 /data
USER 10001
WORKDIR /app
ENTRYPOINT ["python", "-m", "ocpp_connector"]
