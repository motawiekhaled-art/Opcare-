"""Container entry point: python -m iolink_connector"""
from opcare_connector_sdk import run

from .connector import IoLinkConnector

if __name__ == "__main__":
    run(IoLinkConnector())
