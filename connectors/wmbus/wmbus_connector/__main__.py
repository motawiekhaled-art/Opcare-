"""Container entry point: python -m wmbus_connector"""
from opcare_connector_sdk import run

from .connector import WmbusConnector

if __name__ == "__main__":
    run(WmbusConnector())
