# Build from the repository root:
#   docker build -f connectors/flow/Dockerfile -t opcare/connector-flow:1.0.0 .
# Run read-only, non-root (spec OSS-DAQ-CON-001 section 2). It binds the UDP port bind_port (and sflow_port) for the exporters (spec 2 rule 4): publish them, e.g. -p 2055:2055/udp -p 6343:6343/udp:
#   docker run --read-only --tmpfs /tmp -v flow-data:/data --env-file source.env opcare/connector-flow:1.0.0
FROM python:3.12-slim

LABEL org.opencontainers.image.title="Opcare DAQ flow collector connector" \
      org.opencontainers.image.version="1.0.0" \
      org.opencontainers.image.licenses="LicenseRef-Opcare-Proprietary"

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPCARE_SCHEMA_DIR=/opcare/schemas

# SDK dependencies: paho-mqtt (EPL-2.0/EDL-1.0, for the local broker), jsonschema + referencing (MIT).
# Nothing else: NetFlow, IPFIX and sFlow decoding are Opcare's own code on the standard library.
RUN pip install --no-cache-dir "paho-mqtt>=2.1,<3" "jsonschema>=4.18" "referencing>=0.30"

COPY connectors/sdk-python/opcare_connector_sdk /app/opcare_connector_sdk
COPY connectors/flow/flow_connector /app/flow_connector
COPY docs/connector-spec/schemas /opcare/schemas
COPY docs/connector-spec/schemas/protocols/flow.config.schema.json /opcare/config.schema.json
COPY connectors/flow/opcare/manifest.json /opcare/manifest.json

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin opcare && mkdir -p /data && chown 10001 /data
USER 10001
WORKDIR /app
ENTRYPOINT ["python", "-m", "flow_connector"]
