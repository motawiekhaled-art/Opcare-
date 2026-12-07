"""Container entry point: python -m ocpp_connector"""
from opcare_connector_sdk import run

from .connector import OcppConnector

if __name__ == "__main__":
    run(OcppConnector())
