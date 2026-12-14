# The Gated Community twin with the platform, for the Gate 2 rehearsal (30 days on one database). Build from the
# repository root:  docker compose -f deploy/pilot-twin/docker-compose.yml up -d --build
FROM python:3.12-slim
WORKDIR /opcare
COPY requirements-demo.txt .
RUN pip install --no-cache-dir -r requirements-demo.txt
COPY connectors connectors
COPY platform platform
COPY edge edge
COPY docs/connector-spec docs/connector-spec
COPY pilots pilots
COPY tools/simulators tools/simulators
COPY tools/demo tools/demo
RUN mkdir -p /data
ENV OPCARE_TIMEZONE=Africa/Cairo PYTHONUNBUFFERED=1
EXPOSE 8090
# two days of history on the first start only; the twin's meters are kept in /data next to the database
CMD ["python", "pilots/gated-community/run.py", "--db", "sqlite:////data/gc.db", "--history-days", "2", "--host", "0.0.0.0", "--port", "8090", "--no-cameras"]
HEALTHCHECK --interval=60s --timeout=10s --retries=3 CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8090/api/health', timeout=8)"
