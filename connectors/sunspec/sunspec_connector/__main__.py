"""Container entry point: python -m sunspec_connector"""
from opcare_connector_sdk import run

from .connector import SunSpecConnector

if __name__ == "__main__":
    run(SunSpecConnector())
