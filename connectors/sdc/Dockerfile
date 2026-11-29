# Build from the repository root:
#   docker build -f connectors/sdc/Dockerfile -t opcare/connector-sdc:1.0.0 .
# Run read-only, non-root (spec OSS-DAQ-CON-001 section 2):
#   docker run --read-only --tmpfs /tmp --network host -v sdc-data:/data --env-file source.env opcare/connector-sdc:1.0.0
# WS-Discovery uses UDP multicast 239.255.255.250:3702, so discovery needs the host network (or devices with address).
FROM python:3.12-slim

LABEL org.opencontainers.image.title="Opcare DAQ IEEE 11073 SDC connector" \
      org.opencontainers.image.version="1.0.0" \
      org.opencontainers.image.licenses="LicenseRef-Opcare-Proprietary"

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPCARE_SCHEMA_DIR=/opcare/schemas

# SDK dependencies only. SOAP, WS-Discovery and BICEPS handling are Opcare code (standard library only).
# paho-mqtt (EPL-2.0/EDL-1.0, local broker), jsonschema + referencing (MIT).
RUN pip install --no-cache-dir "paho-mqtt>=2.1,<3" "jsonschema>=4.18" "referencing>=0.30"

COPY connectors/sdk-python/opcare_connector_sdk /app/opcare_connector_sdk
COPY connectors/sdc/sdc_connector /app/sdc_connector
COPY docs/connector-spec/schemas /opcare/schemas
COPY docs/connector-spec/schemas/protocols/sdc.config.schema.json /opcare/config.schema.json
COPY connectors/sdc/opcare/manifest.json /opcare/manifest.json

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin opcare && mkdir -p /data && chown 10001 /data
USER 10001
WORKDIR /app
ENTRYPOINT ["python", "-m", "sdc_connector"]
