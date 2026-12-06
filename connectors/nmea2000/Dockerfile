# Build from the repository root:
#   docker build -f connectors/nmea2000/Dockerfile -t opcare/connector-nmea2000:1.0.0 .
# Run read-only, non-root (spec OSS-DAQ-CON-001 section 2). Gateways over TCP need nothing; a UDP gateway needs its local_port published (-p 1456:1456/udp):
#   docker run --read-only --tmpfs /tmp -v nmea2000-data:/data --env-file source.env opcare/connector-nmea2000:1.0.0
FROM python:3.12-slim

LABEL org.opencontainers.image.title="Opcare DAQ NMEA 2000 connector" \
      org.opencontainers.image.version="1.0.0" \
      org.opencontainers.image.licenses="LicenseRef-Opcare-Proprietary"

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPCARE_SCHEMA_DIR=/opcare/schemas

# SDK dependencies: paho-mqtt (EPL-2.0/EDL-1.0, for the local broker), jsonschema + referencing (MIT).
# pyserial (BSD) for Actisense and SLCAN adapters. NMEA 2000 decoding, fast packets and the Actisense BST codec are Opcare's own code.
RUN pip install --no-cache-dir "paho-mqtt>=2.1,<3" "jsonschema>=4.18" "referencing>=0.30" "pyserial>=3.5"

COPY connectors/sdk-python/opcare_connector_sdk /app/opcare_connector_sdk
COPY connectors/nmea2000/nmea2000_connector /app/nmea2000_connector
COPY docs/connector-spec/schemas /opcare/schemas
COPY docs/connector-spec/schemas/protocols/nmea2000.config.schema.json /opcare/config.schema.json
COPY connectors/nmea2000/opcare/manifest.json /opcare/manifest.json

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin opcare && mkdir -p /data && chown 10001 /data
USER 10001
WORKDIR /app
ENTRYPOINT ["python", "-m", "nmea2000_connector"]
