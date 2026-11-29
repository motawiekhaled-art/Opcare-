# Build from the repository root:
#   docker build -f connectors/fhir/Dockerfile -t opcare/connector-fhir:1.0.0 .
# Run read-only, non-root (spec OSS-DAQ-CON-001 section 2):
#   docker run --read-only --tmpfs /tmp -v fhir-data:/data --env-file source.env opcare/connector-fhir:1.0.0
FROM python:3.12-slim

LABEL org.opencontainers.image.title="Opcare DAQ FHIR R4 connector" \
      org.opencontainers.image.version="1.0.0" \
      org.opencontainers.image.licenses="LicenseRef-Opcare-Proprietary"

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPCARE_SCHEMA_DIR=/opcare/schemas

# SDK dependencies plus cryptography (Apache-2.0 / BSD) to sign SMART Backend Services client assertions.
# paho-mqtt (EPL-2.0/EDL-1.0, local broker), jsonschema + referencing (MIT).
RUN pip install --no-cache-dir "paho-mqtt>=2.1,<3" "jsonschema>=4.18" "referencing>=0.30"
RUN pip install --no-cache-dir "cryptography>=42"

COPY connectors/sdk-python/opcare_connector_sdk /app/opcare_connector_sdk
COPY connectors/fhir/fhir_connector /app/fhir_connector
COPY docs/connector-spec/schemas /opcare/schemas
COPY docs/connector-spec/schemas/protocols/fhir.config.schema.json /opcare/config.schema.json
COPY connectors/fhir/opcare/manifest.json /opcare/manifest.json

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin opcare && mkdir -p /data && chown 10001 /data
USER 10001
WORKDIR /app
ENTRYPOINT ["python", "-m", "fhir_connector"]
