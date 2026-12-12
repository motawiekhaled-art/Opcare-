"""Container entry point: python -m webrtc_connector"""
from opcare_connector_sdk import run

from .connector import WebRtcConnector

if __name__ == "__main__":
    run(WebRtcConnector())
