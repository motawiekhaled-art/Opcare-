# Build from the repository root:
#   docker build -f connectors/surveillance/Dockerfile -t opcare/connector-surveillance:1.0.0 .
# Run read-only, non-root (spec OSS-DAQ-CON-001 section 2). It connects out to the receiver's TCP output; with input asterix it binds the one UDP port of its configuration (-p 8600:8600/udp):
#   docker run --read-only --tmpfs /tmp -v surveillance-data:/data --env-file source.env opcare/connector-surveillance:1.0.0
FROM python:3.12-slim

LABEL org.opencontainers.image.title="Opcare DAQ air traffic surveillance (ADS-B / ASTERIX) connector" \
      org.opencontainers.image.version="1.0.0" \
      org.opencontainers.image.licenses="LicenseRef-Opcare-Proprietary"

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPCARE_SCHEMA_DIR=/opcare/schemas

# SDK dependencies: paho-mqtt (EPL-2.0/EDL-1.0, for the local broker), jsonschema + referencing (MIT).
# Nothing else: Mode S / ADS-B decoding (CRC, CPR), Beast / AVR / SBS framing and ASTERIX are Opcare's own code on the standard library.
RUN pip install --no-cache-dir "paho-mqtt>=2.1,<3" "jsonschema>=4.18" "referencing>=0.30"

COPY connectors/sdk-python/opcare_connector_sdk /app/opcare_connector_sdk
COPY connectors/surveillance/surveillance_connector /app/surveillance_connector
COPY docs/connector-spec/schemas /opcare/schemas
COPY docs/connector-spec/schemas/protocols/surveillance.config.schema.json /opcare/config.schema.json
COPY connectors/surveillance/opcare/manifest.json /opcare/manifest.json

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin opcare && mkdir -p /data && chown 10001 /data
USER 10001
WORKDIR /app
ENTRYPOINT ["python", "-m", "surveillance_connector"]
