"""Container entry point: python -m surveillance_connector"""
from opcare_connector_sdk import run

from .connector import SurveillanceConnector

if __name__ == "__main__":
    run(SurveillanceConnector())
