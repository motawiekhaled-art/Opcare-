"""Container entry point: python -m dlms_connector"""
from opcare_connector_sdk import run

from .connector import DlmsConnector

if __name__ == "__main__":
    run(DlmsConnector())
