# Build from the repository root:
#   docker build -f connectors/sql/Dockerfile -t opcare/connector-sql:1.0.0 .
# Run read-only, non-root, no listening ports (spec OSS-DAQ-CON-001 section 2); /data keeps the history marks:
#   docker run --read-only --tmpfs /tmp -v sql-data:/data --env-file source.env opcare/connector-sql:1.0.0
FROM python:3.12-slim

LABEL org.opencontainers.image.title="Opcare DAQ SQL database connector (read-only)" \
      org.opencontainers.image.version="1.0.0" \
      org.opencontainers.image.licenses="LicenseRef-Opcare-Proprietary"

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPCARE_SCHEMA_DIR=/opcare/schemas

# SDK: paho-mqtt (EPL-2.0/EDL-1.0), jsonschema + referencing (MIT).
# Database drivers, all pure Python and free for commercial use, no vendor client or ODBC driver needed:
#   pg8000 (BSD-3-Clause)          PostgreSQL / TimescaleDB
#   PyMySQL (MIT)                  MySQL / MariaDB
#   python-tds (MIT)               Microsoft SQL Server (TDS 7.x)
#   oracledb (Apache-2.0 / UPL-1.0) Oracle, thin mode (no Instant Client)
RUN pip install --no-cache-dir "paho-mqtt>=2.1,<3" "jsonschema>=4.18" "referencing>=0.30" \
        "pg8000==1.31.*" "PyMySQL==1.2.*" "python-tds==1.17.*" "oracledb==26.*"

COPY connectors/sdk-python/opcare_connector_sdk /app/opcare_connector_sdk
COPY connectors/sql/sql_connector /app/sql_connector
COPY docs/connector-spec/schemas /opcare/schemas
COPY docs/connector-spec/schemas/protocols/sql.config.schema.json /opcare/config.schema.json
COPY connectors/sql/opcare/manifest.json /opcare/manifest.json

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin opcare && mkdir -p /data && chown 10001 /data
USER 10001
WORKDIR /app
ENTRYPOINT ["python", "-m", "sql_connector"]
