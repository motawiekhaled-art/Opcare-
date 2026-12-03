"""Container entry point: python -m lwm2m_connector"""
from opcare_connector_sdk import run

from .connector import Lwm2mConnector

if __name__ == "__main__":
    run(Lwm2mConnector())
