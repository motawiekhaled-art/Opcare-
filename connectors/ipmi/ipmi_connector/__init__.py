"""Opcare IPMI connector: BMC sensors, chassis status, DCMI power and SEL events over IPMI 2.0 RMCP+ (spec 15.52)."""
from .connector import IpmiConnector

__all__ = ["IpmiConnector"]
