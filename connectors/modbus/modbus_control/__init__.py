"""Modbus control connector (spec 12a and 15.1 "Control requests"): the read-only Modbus connector plus FC5, FC6, FC15
and FC16 for the points the control document lists. Only the control image (Dockerfile.control) contains this package."""
from .connector import ModbusControlConnector

__all__ = ["ModbusControlConnector"]
