"""Container entry point: python -m lorawan_connector"""
from opcare_connector_sdk import run

from .connector import LoRaWanConnector

if __name__ == "__main__":
    run(LoRaWanConnector())
