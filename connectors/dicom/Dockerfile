# Build from the repository root:
#   docker build -f connectors/dicom/Dockerfile -t opcare/connector-dicom:1.0.0 .
# Run read-only, non-root. Queries go out to the PACS / RIS; with 'receiver' set the connector listens on its one TCP
# port for the copies modalities send it (spec 2 rule 4; DICOM's 104 is mapped to 11112 by the edge agent):
#   docker run --read-only --tmpfs /tmp -v dicom-data:/data -p 104:11112 --env-file source.env opcare/connector-dicom:1.0.0
FROM python:3.12-slim

LABEL org.opencontainers.image.title="Opcare DAQ DICOM connector" \
      org.opencontainers.image.version="1.0.0" \
      org.opencontainers.image.licenses="LicenseRef-Opcare-Proprietary"

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPCARE_SCHEMA_DIR=/opcare/schemas

# SDK dependencies only: paho-mqtt (EPL-2.0/EDL-1.0), jsonschema + referencing (MIT); tzdata (Apache-2.0) for the
# time zone of "today". The DICOM upper layer, DIMSE and data sets are Opcare code; no pynetdicom, pydicom, DCMTK or
# fo-dicom is installed, no object is written to disk and no patient data leaves the connector (spec 14a).
RUN pip install --no-cache-dir "paho-mqtt>=2.1,<3" "jsonschema>=4.18" "referencing>=0.30" "tzdata>=2024.1"

COPY connectors/sdk-python/opcare_connector_sdk /app/opcare_connector_sdk
COPY connectors/dicom/dicom_connector /app/dicom_connector
COPY docs/connector-spec/schemas /opcare/schemas
COPY docs/connector-spec/schemas/protocols/dicom.config.schema.json /opcare/config.schema.json
COPY connectors/dicom/opcare/manifest.json /opcare/manifest.json

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin opcare && mkdir -p /data && chown 10001 /data
USER 10001
WORKDIR /app
ENTRYPOINT ["python", "-m", "dicom_connector"]
