# Build from the repository root:
#   docker build -f connectors/ais/Dockerfile -t opcare/connector-ais:1.0.0 .
# Run read-only, non-root (spec OSS-DAQ-CON-001 section 2). In mode udp it binds the one UDP port bind_port (spec 2 rule 4): publish it, e.g. -p 10110:10110/udp:
#   docker run --read-only --tmpfs /tmp -v ais-data:/data --env-file source.env opcare/connector-ais:1.0.0
FROM python:3.12-slim

LABEL org.opencontainers.image.title="Opcare DAQ AIS connector" \
      org.opencontainers.image.version="1.0.0" \
      org.opencontainers.image.licenses="LicenseRef-Opcare-Proprietary"

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPCARE_SCHEMA_DIR=/opcare/schemas

# SDK dependencies: paho-mqtt (EPL-2.0/EDL-1.0, for the local broker), jsonschema + referencing (MIT).
# pyserial (BSD) for serial receivers. The AIVDM parser and six-bit decoder are Opcare's own code.
RUN pip install --no-cache-dir "paho-mqtt>=2.1,<3" "jsonschema>=4.18" "referencing>=0.30" "pyserial>=3.5"

COPY connectors/sdk-python/opcare_connector_sdk /app/opcare_connector_sdk
COPY connectors/ais/ais_connector /app/ais_connector
COPY docs/connector-spec/schemas /opcare/schemas
COPY docs/connector-spec/schemas/protocols/ais.config.schema.json /opcare/config.schema.json
COPY connectors/ais/opcare/manifest.json /opcare/manifest.json

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin opcare && mkdir -p /data && chown 10001 /data
USER 10001
WORKDIR /app
ENTRYPOINT ["python", "-m", "ais_connector"]
