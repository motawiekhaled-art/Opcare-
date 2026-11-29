"""Container entry point: python -m rest_connector"""
from opcare_connector_sdk import run

from .connector import RestConnector

if __name__ == "__main__":
    run(RestConnector())
