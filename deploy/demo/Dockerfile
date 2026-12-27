# The public demo compound (store reviewers, sales): the Opcare Gardens twin with the platform, demo payment pages,
# seeded content; in memory, fresh every night at 03:30 Cairo time. Build from the repository root:
#   docker compose -f deploy/demo/docker-compose.yml up -d --build
FROM python:3.12-slim
WORKDIR /opcare
COPY requirements-demo.txt .
RUN pip install --no-cache-dir -r requirements-demo.txt
COPY connectors connectors
COPY platform platform
COPY edge edge
COPY docs/connector-spec docs/connector-spec
COPY docs/manuals docs/manuals
COPY pilots pilots
COPY tools/simulators tools/simulators
COPY tools/demo tools/demo
COPY deploy/demo deploy/demo
RUN useradd --create-home --uid 10001 demo
USER demo
ENV OPCARE_TIMEZONE=Africa/Cairo PYTHONUNBUFFERED=1
EXPOSE 8090 8091
CMD ["python", "deploy/demo/demo.py"]
HEALTHCHECK --interval=60s --timeout=10s --start-period=600s --retries=3 CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8090/api/health', timeout=8)"
