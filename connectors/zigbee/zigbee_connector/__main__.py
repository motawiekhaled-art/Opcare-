"""Container entry point: python -m zigbee_connector"""
from opcare_connector_sdk import run

from .connector import ZigbeeConnector

if __name__ == "__main__":
    run(ZigbeeConnector())
