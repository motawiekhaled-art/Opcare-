"""Container entry point: python -m grpc_connector"""
from opcare_connector_sdk import run

from .connector import GrpcConnector

if __name__ == "__main__":
    run(GrpcConnector())
