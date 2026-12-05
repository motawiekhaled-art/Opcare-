"""Container entry point: python -m etp_connector"""
from opcare_connector_sdk import run

from .connector import EtpConnector

if __name__ == "__main__":
    run(EtpConnector())
