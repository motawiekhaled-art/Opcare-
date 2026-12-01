"""Opcare DAQ AMQP consumer connector, 0-9-1 and 1.0, with its own protocol code (spec OSS-DAQ-CON-001 section 15.27)."""
from .connector import AmqpConnector

__all__ = ["AmqpConnector"]
