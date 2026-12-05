"""Container entry point: python -m wits0_connector"""
from opcare_connector_sdk import run

from .connector import Wits0Connector

if __name__ == "__main__":
    run(Wits0Connector())
