"""Container entry point: python -m nmea2000_connector"""
from opcare_connector_sdk import run

from .connector import Nmea2000Connector

if __name__ == "__main__":
    run(Nmea2000Connector())
