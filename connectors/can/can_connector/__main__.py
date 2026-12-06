"""Container entry point: python -m can_connector"""
from opcare_connector_sdk import run

from .connector import CanConnector

if __name__ == "__main__":
    run(CanConnector())
