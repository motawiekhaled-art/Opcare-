"""Container entry point: python -m ble_connector"""
from opcare_connector_sdk import run

from .connector import BleConnector

if __name__ == "__main__":
    run(BleConnector())
