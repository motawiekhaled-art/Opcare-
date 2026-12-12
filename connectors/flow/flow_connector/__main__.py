"""Container entry point: python -m flow_connector"""
from opcare_connector_sdk import run

from .connector import FlowConnector

if __name__ == "__main__":
    run(FlowConnector())
