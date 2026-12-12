# Build from the repository root:
#   docker build -f connectors/ipmi/Dockerfile -t opcare/connector-ipmi:1.0.0 .
# Run read-only, non-root (spec OSS-DAQ-CON-001 section 2). It sends UDP to the BMCs (port 623) and opens no listening port:
#   docker run --read-only --tmpfs /tmp -v ipmi-data:/data --env-file source.env opcare/connector-ipmi:1.0.0
FROM python:3.12-slim

LABEL org.opencontainers.image.title="Opcare DAQ IPMI connector" \
      org.opencontainers.image.version="1.0.0" \
      org.opencontainers.image.licenses="LicenseRef-Opcare-Proprietary"

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPCARE_SCHEMA_DIR=/opcare/schemas

# SDK dependencies: paho-mqtt (EPL-2.0/EDL-1.0, for the local broker), jsonschema + referencing (MIT).
# RMCP+ (RAKP, HMAC, AES-CBC) and IPMI messages are Opcare's own code; cryptography (Apache-2.0 / BSD) provides AES.
RUN pip install --no-cache-dir "paho-mqtt>=2.1,<3" "jsonschema>=4.18" "referencing>=0.30" "cryptography>=42"

COPY connectors/sdk-python/opcare_connector_sdk /app/opcare_connector_sdk
COPY connectors/ipmi/ipmi_connector /app/ipmi_connector
COPY docs/connector-spec/schemas /opcare/schemas
COPY docs/connector-spec/schemas/protocols/ipmi.config.schema.json /opcare/config.schema.json
COPY connectors/ipmi/opcare/manifest.json /opcare/manifest.json

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin opcare && mkdir -p /data && chown 10001 /data
USER 10001
WORKDIR /app
ENTRYPOINT ["python", "-m", "ipmi_connector"]
