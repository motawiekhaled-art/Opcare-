"""Container entry point: python -m fins_connector"""
from opcare_connector_sdk import run

from .connector import FinsConnector

if __name__ == "__main__":
    run(FinsConnector())
