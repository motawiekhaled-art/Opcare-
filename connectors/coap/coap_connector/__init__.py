"""Opcare DAQ CoAP connector with its own CoAP and DTLS 1.2 PSK code (spec OSS-DAQ-CON-001 section 15.25)."""
from .connector import CoapConnector

__all__ = ["CoapConnector"]
