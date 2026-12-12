# The site's edge agent with every Linux connector, run in-process (one container for a small or medium site).
# Build from the repository root:
#   docker build -f edge/Dockerfile -t opcare/edge-agent:1.0.0 .
# Run as in deploy/docker-compose.yml (host networking, so listeners, multicast and broadcast discovery work).
FROM python:3.12-slim

LABEL org.opencontainers.image.title="Opcare DAQ edge agent (all connectors)" \
      org.opencontainers.image.version="1.0.0" \
      org.opencontainers.image.licenses="LicenseRef-Opcare-Proprietary"

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPCARE_SCHEMA_DIR=/opcare/schemas PYTHONPATH=/app

# The connectors' own dependencies, as in their single images: paho-mqtt (EPL-2.0/EDL-1.0), jsonschema + referencing (MIT),
# cryptography (Apache-2.0 / BSD), pyserial + pyserial-asyncio (BSD), tzdata (Apache-2.0), asyncssh (EPL-2.0), and the pure-
# Python SQL drivers pg8000 (BSD), PyMySQL (MIT), python-tds (MIT), oracledb (Apache-2.0 / UPL, thin mode). Protocol stacks
# are Opcare code; no third-party protocol library is installed.
RUN pip install --no-cache-dir "paho-mqtt>=2.1,<3" "jsonschema>=4.18" "referencing>=0.30" "cryptography>=42" \
        "pyserial>=3.5,<4" "pyserial-asyncio>=0.6" "tzdata>=2024.1" "asyncssh==2.*" \
        "pg8000==1.31.*" "PyMySQL==1.2.*" "python-tds==1.17.*" "oracledb==26.*"

COPY connectors /src/connectors
COPY edge/edge_agent /app/edge_agent
COPY docs/connector-spec/schemas /opcare/schemas
RUN cp -r /src/connectors/sdk-python/opcare_connector_sdk /app/ \
    && for d in /src/connectors/*/*_connector; do case "$d" in */opcda/*) ;; *) cp -r "$d" /app/ ;; esac; done \
    && rm -rf /src && find /app -name tests -prune -exec rm -rf {} + && find /app -name __pycache__ -prune -exec rm -rf {} + \
    && python -c "import sys; sys.path.insert(0, '/app'); from edge_agent.bridge import load_connectors; n = len(load_connectors(['all'])); print(n, 'connectors'); sys.exit(0 if n >= 60 else 1)"

# the same user id as the platform image, so both can use the shared secrets folder of a single-box installation
RUN useradd --uid 10002 --no-create-home --shell /usr/sbin/nologin opcare && mkdir -p /data /secrets && chown 10002 /data /secrets
USER 10002
WORKDIR /app
ENTRYPOINT ["python", "-m", "edge_agent.bridge", "--main", "--connectors", "all", "--data-dir", "/data", "--secrets-dir", "/secrets"]
