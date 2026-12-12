"""Container entry point: python -m srt_connector"""
from opcare_connector_sdk import run

from .connector import SrtConnector

if __name__ == "__main__":
    run(SrtConnector())
