# Build from the repository root:
#   docker build -f connectors/enip/Dockerfile -t opcare/connector-enip:1.0.0 .
# Run read-only, non-root (spec OSS-DAQ-CON-001 section 2):
#   docker run --read-only --tmpfs /tmp -v enip-data:/data --env-file source.env opcare/connector-enip:1.0.0
# Browse discovery (List Identity to a broadcast address) needs --network host; tag reads work on the default bridge.
FROM python:3.12-slim

LABEL org.opencontainers.image.title="Opcare DAQ EtherNet/IP connector" \
      org.opencontainers.image.version="1.0.0" \
      org.opencontainers.image.licenses="LicenseRef-Opcare-Proprietary"

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPCARE_SCHEMA_DIR=/opcare/schemas

# SDK dependencies only. The EtherNet/IP / CIP / PCCC stack is Opcare code (standard library only); no EtherNet/IP library
# (pycomm3, pylogix, cpppo, libplctag) is installed.
# paho-mqtt (EPL-2.0/EDL-1.0, local broker), jsonschema + referencing (MIT).
RUN pip install --no-cache-dir "paho-mqtt>=2.1,<3" "jsonschema>=4.18" "referencing>=0.30"

COPY connectors/sdk-python/opcare_connector_sdk /app/opcare_connector_sdk
COPY connectors/enip/enip_connector /app/enip_connector
COPY docs/connector-spec/schemas /opcare/schemas
COPY docs/connector-spec/schemas/protocols/enip.config.schema.json /opcare/config.schema.json
COPY connectors/enip/opcare/manifest.json /opcare/manifest.json

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin opcare && mkdir -p /data && chown 10001 /data
USER 10001
WORKDIR /app
ENTRYPOINT ["python", "-m", "enip_connector"]
