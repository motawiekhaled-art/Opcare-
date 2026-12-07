"""Container entry point: python -m teltonika_connector"""
from opcare_connector_sdk import run

from .connector import TeltonikaConnector

if __name__ == "__main__":
    run(TeltonikaConnector())
