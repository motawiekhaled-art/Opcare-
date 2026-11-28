# Build from the repository root:
#   docker build -f connectors/file/Dockerfile -t opcare/connector-file:1.0.0 .
# Run read-only, non-root, no listening ports (spec OSS-DAQ-CON-001 section 2); /data keeps the read positions.
# For a local or mounted folder, mount it read-only:
#   docker run --read-only --tmpfs /tmp -v file-data:/data -v /srv/exports:/exports:ro --env-file source.env \
#       opcare/connector-file:1.0.0
FROM python:3.12-slim

LABEL org.opencontainers.image.title="Opcare DAQ file connector (CSV / JSON; folder, FTP, FTPS, SFTP; read-only)" \
      org.opencontainers.image.version="1.0.0" \
      org.opencontainers.image.licenses="LicenseRef-Opcare-Proprietary"

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPCARE_SCHEMA_DIR=/opcare/schemas

# SDK: paho-mqtt (EPL-2.0/EDL-1.0), jsonschema + referencing (MIT).
# SFTP: asyncssh (EPL-2.0, used unmodified as a library) with cryptography (Apache-2.0 / BSD).
# FTP / FTPS, CSV and JSON are the Python standard library.
RUN pip install --no-cache-dir "paho-mqtt>=2.1,<3" "jsonschema>=4.18" "referencing>=0.30" "asyncssh==2.*"

COPY connectors/sdk-python/opcare_connector_sdk /app/opcare_connector_sdk
COPY connectors/file/file_connector /app/file_connector
COPY docs/connector-spec/schemas /opcare/schemas
COPY docs/connector-spec/schemas/protocols/file.config.schema.json /opcare/config.schema.json
COPY connectors/file/opcare/manifest.json /opcare/manifest.json

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin opcare && mkdir -p /data && chown 10001 /data
USER 10001
WORKDIR /app
ENTRYPOINT ["python", "-m", "file_connector"]
