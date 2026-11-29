"""Container entry point: python -m sql_connector"""
from opcare_connector_sdk import run

from .connector import SqlConnector

if __name__ == "__main__":
    run(SqlConnector())
