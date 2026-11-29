"""Container entry point: python -m file_connector"""
from opcare_connector_sdk import run

from .connector import FileConnector

if __name__ == "__main__":
    run(FileConnector())
