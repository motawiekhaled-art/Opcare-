"""Container entry point: python -m websocket_connector"""
from opcare_connector_sdk import run

from .connector import WebSocketConnector

if __name__ == "__main__":
    run(WebSocketConnector())
