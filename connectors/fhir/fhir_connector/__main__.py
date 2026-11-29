"""Container entry point: python -m fhir_connector"""
from opcare_connector_sdk import run

from .connector import FhirConnector

if __name__ == "__main__":
    run(FhirConnector())
