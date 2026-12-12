# Build from the repository root:
#   docker build -f connectors/gigevision/Dockerfile -t opcare/connector-gigevision:1.0.0 .
# Run read-only, non-root. GVCP reads go out from a free UDP port; a camera with 'stream' set makes the connector join
# that multicast group on the stream port (spec 2 rule 4), so give it the host network or a macvlan on the camera LAN:
#   docker run --read-only --tmpfs /tmp -v gige-data:/data --network host --env-file source.env opcare/connector-gigevision:1.0.0
FROM python:3.12-slim

LABEL org.opencontainers.image.title="Opcare DAQ GigE Vision connector" \
      org.opencontainers.image.version="1.0.0" \
      org.opencontainers.image.licenses="LicenseRef-Opcare-Proprietary"

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPCARE_SCHEMA_DIR=/opcare/schemas

# SDK dependencies only: paho-mqtt (EPL-2.0/EDL-1.0), jsonschema + referencing (MIT). GVCP, GVSP and the GenICam node
# map are Opcare code (standard library only); no Aravis, eBUS, Spinnaker, Vimba, pylon or GenApi reference library.
RUN pip install --no-cache-dir "paho-mqtt>=2.1,<3" "jsonschema>=4.18" "referencing>=0.30"

COPY connectors/sdk-python/opcare_connector_sdk /app/opcare_connector_sdk
COPY connectors/gigevision/gigevision_connector /app/gigevision_connector
COPY docs/connector-spec/schemas /opcare/schemas
COPY docs/connector-spec/schemas/protocols/gigevision.config.schema.json /opcare/config.schema.json
COPY connectors/gigevision/opcare/manifest.json /opcare/manifest.json

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin opcare && mkdir -p /data && chown 10001 /data
USER 10001
WORKDIR /app
ENTRYPOINT ["python", "-m", "gigevision_connector"]
