"""Container entry point: python -m coap_connector"""
from opcare_connector_sdk import run

from .connector import CoapConnector

if __name__ == "__main__":
    run(CoapConnector())
