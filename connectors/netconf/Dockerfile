# Build from the repository root:
#   docker build -f connectors/netconf/Dockerfile -t opcare/connector-netconf:1.0.0 .
# Run read-only, non-root (spec OSS-DAQ-CON-001 section 2). It connects out to the devices over SSH (port 830) and opens no port:
#   docker run --read-only --tmpfs /tmp -v netconf-data:/data --env-file source.env opcare/connector-netconf:1.0.0
FROM python:3.12-slim

LABEL org.opencontainers.image.title="Opcare DAQ NETCONF connector" \
      org.opencontainers.image.version="1.0.0" \
      org.opencontainers.image.licenses="LicenseRef-Opcare-Proprietary"

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPCARE_SCHEMA_DIR=/opcare/schemas

# SDK dependencies: paho-mqtt (EPL-2.0/EDL-1.0, for the local broker), jsonschema + referencing (MIT).
# NETCONF framing, subtree filters and XML are Opcare's own code; asyncssh (EPL-2.0, used unmodified as a library) with cryptography (Apache-2.0 / BSD) provides SSH.
RUN pip install --no-cache-dir "paho-mqtt>=2.1,<3" "jsonschema>=4.18" "referencing>=0.30" "asyncssh==2.*"

COPY connectors/sdk-python/opcare_connector_sdk /app/opcare_connector_sdk
COPY connectors/netconf/netconf_connector /app/netconf_connector
COPY docs/connector-spec/schemas /opcare/schemas
COPY docs/connector-spec/schemas/protocols/netconf.config.schema.json /opcare/config.schema.json
COPY connectors/netconf/opcare/manifest.json /opcare/manifest.json

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin opcare && mkdir -p /data && chown 10001 /data
USER 10001
WORKDIR /app
ENTRYPOINT ["python", "-m", "netconf_connector"]
