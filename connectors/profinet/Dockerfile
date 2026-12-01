# Build from the repository root:
#   docker build -f connectors/profinet/Dockerfile -t opcare/connector-profinet:1.0.0 .
# Run read-only, non-root (spec OSS-DAQ-CON-001 section 2):
#   docker run --read-only --tmpfs /tmp -v profinet-data:/data --network host --cap-drop ALL --cap-add NET_RAW \
#     --env-file source.env opcare/connector-profinet:1.0.0
# DCP is raw Ethernet (EtherType 0x8892) on the PROFINET interface: the host network and CAP_NET_RAW only (spec 2 rule 4).
FROM python:3.12-slim

LABEL org.opencontainers.image.title="Opcare DAQ PROFINET connector" \
      org.opencontainers.image.version="1.0.0" \
      org.opencontainers.image.licenses="LicenseRef-Opcare-Proprietary"

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPCARE_SCHEMA_DIR=/opcare/schemas

# SDK dependencies only. DCP and DCE/RPC Read Implicit are Opcare code (standard library only); no PROFINET library
# (p-net, pnio-dcp, scapy) is installed.
# paho-mqtt (EPL-2.0/EDL-1.0, local broker), jsonschema + referencing (MIT).
RUN pip install --no-cache-dir "paho-mqtt>=2.1,<3" "jsonschema>=4.18" "referencing>=0.30"

COPY connectors/sdk-python/opcare_connector_sdk /app/opcare_connector_sdk
COPY connectors/profinet/profinet_connector /app/profinet_connector
COPY docs/connector-spec/schemas /opcare/schemas
COPY docs/connector-spec/schemas/protocols/profinet.config.schema.json /opcare/config.schema.json
COPY connectors/profinet/opcare/manifest.json /opcare/manifest.json

RUN apt-get update && apt-get install -y --no-install-recommends libcap2-bin && setcap cap_net_raw+ep "$(readlink -f /usr/local/bin/python3)" \
    && apt-get purge -y libcap2-bin && apt-get autoremove -y && rm -rf /var/lib/apt/lists/*
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin opcare && mkdir -p /data && chown 10001 /data
USER 10001
WORKDIR /app
ENTRYPOINT ["python", "-m", "profinet_connector"]
