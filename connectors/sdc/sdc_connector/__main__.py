"""Container entry point: python -m sdc_connector"""
from opcare_connector_sdk import run

from .connector import SdcConnector

if __name__ == "__main__":
    run(SdcConnector())
