"""Opcare DAQ EtherNet/IP connector with its own CIP stack (spec OSS-DAQ-CON-001 section 15.20)."""
from .connector import EnipConnector

__all__ = ["EnipConnector"]
