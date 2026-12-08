"""Container entry point: python -m datex2_connector"""
from opcare_connector_sdk import run

from .connector import Datex2Connector

if __name__ == "__main__":
    run(Datex2Connector())
