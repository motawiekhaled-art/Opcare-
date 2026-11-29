"""Container entry point: python -m knx_connector"""
from opcare_connector_sdk import run

from .connector import KnxConnector

if __name__ == "__main__":
    run(KnxConnector())
