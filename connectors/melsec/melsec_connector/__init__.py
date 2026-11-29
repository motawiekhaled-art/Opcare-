"""Opcare DAQ Mitsubishi MELSEC connector with its own MC protocol stack (spec OSS-DAQ-CON-001 section 15.23)."""
from .connector import MelsecConnector

__all__ = ["MelsecConnector"]
