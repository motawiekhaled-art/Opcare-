"""Opcare DAQ LwM2M server connector with its own CoAP, DTLS 1.2 PSK and LwM2M code (spec OSS-DAQ-CON-001 section 15.26)."""
from .connector import Lwm2mConnector

__all__ = ["Lwm2mConnector"]
