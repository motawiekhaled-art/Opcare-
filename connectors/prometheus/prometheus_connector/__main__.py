"""Container entry point: python -m prometheus_connector"""
from opcare_connector_sdk import run

from .connector import PrometheusConnector

if __name__ == "__main__":
    run(PrometheusConnector())
