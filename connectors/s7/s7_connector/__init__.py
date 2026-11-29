"""Opcare DAQ Siemens S7 connector with its own S7comm stack (spec OSS-DAQ-CON-001 section 15.22)."""
from .connector import S7Connector

__all__ = ["S7Connector"]
