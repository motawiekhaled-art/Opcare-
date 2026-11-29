"""Opcare DAQ HL7 v2 / MLLP receiver: observations and alarms from clinical device gateways (spec section 15.14)."""
from .connector import Hl7Connector

__all__ = ["Hl7Connector"]
