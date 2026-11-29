"""Container entry point: python -m astm_connector"""
from opcare_connector_sdk import run

from .connector import AstmConnector

if __name__ == "__main__":
    run(AstmConnector())
