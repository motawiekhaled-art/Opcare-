"""Opcare DAQ LonWorks connector (LonTalk over IP-852) with its own stack (spec OSS-DAQ-CON-001 section 15.19)."""
from .connector import LonConnector

__all__ = ["LonConnector"]
