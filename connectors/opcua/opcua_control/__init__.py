"""OPC UA control connector (spec 12a and 15.2 "Control requests"): the Write service on a variable's Value and the
Call service on a method. Only the control image (Dockerfile.control) contains this package."""
from .connector import OpcUaControlConnector

__all__ = ["OpcUaControlConnector"]
