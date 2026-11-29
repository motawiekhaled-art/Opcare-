"""Container entry point: python -m lon_connector"""
from opcare_connector_sdk import run

from .connector import LonConnector

if __name__ == "__main__":
    run(LonConnector())
