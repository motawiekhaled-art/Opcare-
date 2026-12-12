# Build from the repository root:
#   docker build -f connectors/lorawan/Dockerfile -t opcare/connector-lorawan:1.0.0 .
# Run read-only, non-root. MQTT sources need no port; a packet-forwarder source binds its one UDP port (spec 2 rule 4):
#   docker run --read-only --tmpfs /tmp -v lorawan-data:/data -p 1700:1700/udp --env-file source.env opcare/connector-lorawan:1.0.0
FROM python:3.12-slim

LABEL org.opencontainers.image.title="Opcare DAQ LoRaWAN connector" \
      org.opencontainers.image.version="1.0.0" \
      org.opencontainers.image.licenses="LicenseRef-Opcare-Proprietary"

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPCARE_SCHEMA_DIR=/opcare/schemas

# SDK dependencies: paho-mqtt (EPL-2.0/EDL-1.0, the SDK's link to the edge broker), jsonschema + referencing (MIT);
# cryptography (Apache-2.0 / BSD) for AES and AES-CMAC. The MQTT client towards the network server, LoRaWAN frames,
# the Semtech UDP protocol and the Cayenne LPP / layout decoders are Opcare code: no ChirpStack, TTS or LoRaWAN library.
RUN pip install --no-cache-dir "paho-mqtt>=2.1,<3" "jsonschema>=4.18" "referencing>=0.30" "cryptography>=42"

COPY connectors/sdk-python/opcare_connector_sdk /app/opcare_connector_sdk
COPY connectors/lorawan/lorawan_connector /app/lorawan_connector
COPY docs/connector-spec/schemas /opcare/schemas
COPY docs/connector-spec/schemas/protocols/lorawan.config.schema.json /opcare/config.schema.json
COPY connectors/lorawan/opcare/manifest.json /opcare/manifest.json

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin opcare && mkdir -p /data && chown 10001 /data
USER 10001
WORKDIR /app
ENTRYPOINT ["python", "-m", "lorawan_connector"]
