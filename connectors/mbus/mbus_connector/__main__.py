"""Container entry point: python -m mbus_connector"""
from opcare_connector_sdk import run

from .connector import MbusConnector

if __name__ == "__main__":
    run(MbusConnector())
