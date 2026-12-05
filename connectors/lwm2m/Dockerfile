# Build from the repository root:
#   docker build -f connectors/lwm2m/Dockerfile -t opcare/connector-lwm2m:1.0.0 .
# Run read-only and non-root. As an LwM2M server it listens on its configured UDP ports (spec section 2 rule 4),
# 5683 (CoAP) and 5684 (CoAP over DTLS) by default, which devices register with:
#   docker run --read-only --tmpfs /tmp -p 5683:5683/udp -p 5684:5684/udp -v lwm2m-data:/data --env-file source.env opcare/connector-lwm2m:1.0.0
FROM python:3.12-slim

LABEL org.opencontainers.image.title="Opcare DAQ LwM2M connector" \
      org.opencontainers.image.version="1.0.0" \
      org.opencontainers.image.licenses="LicenseRef-Opcare-Proprietary"

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPCARE_SCHEMA_DIR=/opcare/schemas

# SDK dependencies: paho-mqtt (EPL-2.0/EDL-1.0), jsonschema + referencing (MIT), and cryptography (Apache-2.0 / BSD)
# for AES-128-CCM / CBC in DTLS. CoAP, DTLS, CBOR and SenML are the SDK's own code.
RUN pip install --no-cache-dir "paho-mqtt>=2.1,<3" "jsonschema>=4.18" "referencing>=0.30" "cryptography>=42"

COPY connectors/sdk-python/opcare_connector_sdk /app/opcare_connector_sdk
COPY connectors/lwm2m/lwm2m_connector /app/lwm2m_connector
COPY docs/connector-spec/schemas /opcare/schemas
COPY docs/connector-spec/schemas/protocols/lwm2m.config.schema.json /opcare/config.schema.json
COPY connectors/lwm2m/opcare/manifest.json /opcare/manifest.json

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin opcare && mkdir -p /data && chown 10001 /data
USER 10001
WORKDIR /app
ENTRYPOINT ["python", "-m", "lwm2m_connector"]
