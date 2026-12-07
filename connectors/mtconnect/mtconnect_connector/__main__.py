"""Container entry point: python -m mtconnect_connector"""
from opcare_connector_sdk import run

from .connector import MTConnectConnector

if __name__ == "__main__":
    run(MTConnectConnector())
