"""Container entry point: python -m netconf_connector"""
from opcare_connector_sdk import run

from .connector import NetconfConnector

if __name__ == "__main__":
    run(NetconfConnector())
