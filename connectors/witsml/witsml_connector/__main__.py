"""Container entry point: python -m witsml_connector"""
from opcare_connector_sdk import run

from .connector import WitsmlConnector

if __name__ == "__main__":
    run(WitsmlConnector())
