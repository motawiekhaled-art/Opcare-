# Build from the repository root:
#   docker build -f connectors/coap/Dockerfile -t opcare/connector-coap:1.0.0 .
# Run read-only, non-root, no listening ports (spec OSS-DAQ-CON-001 section 2); it is a CoAP client:
#   docker run --read-only --tmpfs /tmp -v coap-data:/data --env-file source.env opcare/connector-coap:1.0.0
FROM python:3.12-slim

LABEL org.opencontainers.image.title="Opcare DAQ CoAP connector" \
      org.opencontainers.image.version="1.0.0" \
      org.opencontainers.image.licenses="LicenseRef-Opcare-Proprietary"

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPCARE_SCHEMA_DIR=/opcare/schemas

# SDK dependencies: paho-mqtt (EPL-2.0/EDL-1.0), jsonschema + referencing (MIT), and cryptography (Apache-2.0 / BSD)
# for AES-128-CCM / CBC in DTLS. CoAP, DTLS, CBOR and SenML are the SDK's own code.
RUN pip install --no-cache-dir "paho-mqtt>=2.1,<3" "jsonschema>=4.18" "referencing>=0.30" "cryptography>=42"

COPY connectors/sdk-python/opcare_connector_sdk /app/opcare_connector_sdk
COPY connectors/coap/coap_connector /app/coap_connector
COPY docs/connector-spec/schemas /opcare/schemas
COPY docs/connector-spec/schemas/protocols/coap.config.schema.json /opcare/config.schema.json
COPY connectors/coap/opcare/manifest.json /opcare/manifest.json

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin opcare && mkdir -p /data && chown 10001 /data
USER 10001
WORKDIR /app
ENTRYPOINT ["python", "-m", "coap_connector"]
