"""Container entry point: python -m gigevision_connector"""
from opcare_connector_sdk import run

from .connector import GigEVisionConnector

if __name__ == "__main__":
    run(GigEVisionConnector())
