"""Container entry point: python -m ais_connector"""
from opcare_connector_sdk import run

from .connector import AisConnector

if __name__ == "__main__":
    run(AisConnector())
