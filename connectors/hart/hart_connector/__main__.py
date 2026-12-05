"""Container entry point: python -m hart_connector"""
from opcare_connector_sdk import run

from .connector import HartConnector

if __name__ == "__main__":
    run(HartConnector())
