"""Container entry point: python -m iec62056_connector"""
from opcare_connector_sdk import run

from .connector import Iec62056Connector

if __name__ == "__main__":
    run(Iec62056Connector())
