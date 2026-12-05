"""Entry point: python -m opcda_connector (inside the OPC Classic bridge on Windows)"""
from opcare_connector_sdk import run

from .connector import OpcdaConnector

if __name__ == "__main__":
    run(OpcdaConnector())
