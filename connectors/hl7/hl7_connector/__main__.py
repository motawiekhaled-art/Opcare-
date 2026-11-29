"""Container entry point: python -m hl7_connector"""
from opcare_connector_sdk import run

from .connector import Hl7Connector

if __name__ == "__main__":
    run(Hl7Connector())
