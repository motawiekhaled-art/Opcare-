"""Container entry point: python -m matter_connector"""
from opcare_connector_sdk import run

from .connector import MatterConnector

if __name__ == "__main__":
    run(MatterConnector())
