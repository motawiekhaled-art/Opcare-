"""Container entry point: python -m camera_connector"""
from opcare_connector_sdk import run

from .connector import CameraConnector

if __name__ == "__main__":
    run(CameraConnector())
