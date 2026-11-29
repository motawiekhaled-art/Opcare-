"""Container entry point: python -m profinet_connector"""
from opcare_connector_sdk import run

from .connector import ProfinetConnector

if __name__ == "__main__":
    run(ProfinetConnector())
