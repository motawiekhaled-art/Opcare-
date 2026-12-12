"""Container entry point: python -m redfish_connector"""
from opcare_connector_sdk import run

from .connector import RedfishConnector

if __name__ == "__main__":
    run(RedfishConnector())
