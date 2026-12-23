# Build from the repository root:
#   docker build -f platform/Dockerfile -t opcare/daq-platform:1.0.0 .
FROM python:3.12-slim

LABEL org.opencontainers.image.title="Opcare DAQ central platform" \
      org.opencontainers.image.version="1.0.0" \
      org.opencontainers.image.licenses="LicenseRef-Opcare-Proprietary"

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPCARE_SCHEMA_DIR=/opcare/schemas PYTHONPATH=/app

# starlette, uvicorn (BSD); paho-mqtt (EPL-2.0/EDL-1.0); psycopg 3 (LGPL-3.0, used unmodified as a library);
# jsonschema, referencing (MIT); cryptography (Apache-2.0 OR BSD-3-Clause, OPC UA client certificates, Web Push);
# reports (roadmap 2.4): reportlab (BSD) for PDF (Arabic joined by the platform itself), XlsxWriter (BSD) for Excel,
# segno (BSD) for the QR stickers; pyHanko (MIT, with asn1crypto MIT, aiohttp Apache-2.0, lxml BSD, tzlocal MIT) to
# certify site acceptance test PDFs and check their signatures (Gate 5). The report font, IBM Plex Sans Arabic, is under the SIL Open Font Licence (fonts/).
# single sign-on (roadmap 7.1): PyJWT (MIT) for OpenID Connect ID tokens, signxml (Apache-2.0, with lxml BSD) for SAML
# signatures, ldap3 (LGPL-3.0, used unmodified as a library) for LDAP / Active Directory.
RUN pip install --no-cache-dir "starlette>=0.40" "uvicorn>=0.30" "paho-mqtt>=2.1,<3" "psycopg[binary]>=3.2" \
    "jsonschema>=4.18" "referencing>=0.30" "cryptography>=42" "tzdata>=2024.1" \
    "reportlab>=4.1" "XlsxWriter>=3.1" "segno>=1.5" "pyhanko>=0.25,<1" "numpy>=1.26" "scikit-learn>=1.4" \
    "PyJWT>=2.8,<3" "signxml>=4,<5" "ldap3>=2.9,<3"

COPY connectors/sdk-python/opcare_connector_sdk /app/opcare_connector_sdk
COPY platform/daq_platform /app/daq_platform
COPY platform/web /app/web
COPY docs/connector-spec/schemas /opcare/schemas
COPY docs/connector-spec/schemas-control /opcare/schemas-control
# the manuals shown inside the product and printed as PDF (roadmap 7.3)
COPY docs/manuals /app/daq_platform/manuals

RUN useradd --uid 10002 --no-create-home --shell /usr/sbin/nologin opcare && mkdir -p /secrets && chown 10002 /secrets
USER 10002
WORKDIR /app
EXPOSE 8080
ENTRYPOINT ["python", "-m", "daq_platform.server"]
