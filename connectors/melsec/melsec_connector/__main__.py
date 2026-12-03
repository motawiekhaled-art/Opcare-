"""Container entry point: python -m melsec_connector"""
from opcare_connector_sdk import run

from .connector import MelsecConnector

if __name__ == "__main__":
    run(MelsecConnector())
