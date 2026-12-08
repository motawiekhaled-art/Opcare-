"""Container entry point: python -m transit_connector"""
from opcare_connector_sdk import run

from .connector import TransitConnector

if __name__ == "__main__":
    run(TransitConnector())
