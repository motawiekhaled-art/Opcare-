# Build from the repository root:
#   docker build -f connectors/hl7/Dockerfile -t opcare/connector-hl7:1.0.0 .
# Run read-only, non-root (spec OSS-DAQ-CON-001 section 2):
#   docker run --read-only --tmpfs /tmp -p 2575:2575 -v hl7-data:/data --env-file source.env opcare/connector-hl7:1.0.0
# In listen mode it binds connection.bind_port (spec section 2 rule 4 exception) and accepts only the configured senders.
FROM python:3.12-slim

LABEL org.opencontainers.image.title="Opcare DAQ HL7 v2 (MLLP) connector" \
      org.opencontainers.image.version="1.0.0" \
      org.opencontainers.image.licenses="LicenseRef-Opcare-Proprietary"

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPCARE_SCHEMA_DIR=/opcare/schemas

# SDK dependencies only. The HL7 v2 parser and MLLP framing are Opcare code (standard library only).
# paho-mqtt (EPL-2.0/EDL-1.0, local broker), jsonschema + referencing (MIT).
RUN pip install --no-cache-dir "paho-mqtt>=2.1,<3" "jsonschema>=4.18" "referencing>=0.30"

COPY connectors/sdk-python/opcare_connector_sdk /app/opcare_connector_sdk
COPY connectors/hl7/hl7_connector /app/hl7_connector
COPY docs/connector-spec/schemas /opcare/schemas
COPY docs/connector-spec/schemas/protocols/hl7.config.schema.json /opcare/config.schema.json
COPY connectors/hl7/opcare/manifest.json /opcare/manifest.json

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin opcare && mkdir -p /data && chown 10001 /data
USER 10001
WORKDIR /app
ENTRYPOINT ["python", "-m", "hl7_connector"]
