"""Container entry point: python -m s7_connector"""
from opcare_connector_sdk import run

from .connector import S7Connector

if __name__ == "__main__":
    run(S7Connector())
