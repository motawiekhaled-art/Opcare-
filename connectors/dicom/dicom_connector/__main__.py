"""Container entry point: python -m dicom_connector"""
from opcare_connector_sdk import run

from .connector import DicomConnector

if __name__ == "__main__":
    run(DicomConnector())
