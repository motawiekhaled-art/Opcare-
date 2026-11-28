"""Container entry point: python -m bacnet_connector"""
from opcare_connector_sdk import run

from .connector import BacnetConnector

if __name__ == "__main__":
    run(BacnetConnector())
