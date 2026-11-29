"""Container entry point: python -m enip_connector"""
from opcare_connector_sdk import run

from .connector import EnipConnector

if __name__ == "__main__":
    run(EnipConnector())
