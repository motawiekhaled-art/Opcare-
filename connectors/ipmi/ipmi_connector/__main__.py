"""Container entry point: python -m ipmi_connector"""
from opcare_connector_sdk import run

from .connector import IpmiConnector

if __name__ == "__main__":
    run(IpmiConnector())
