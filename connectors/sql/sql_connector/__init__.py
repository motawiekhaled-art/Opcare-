"""Opcare DAQ SQL database connector: read-only queries on SQL Server, PostgreSQL, MySQL / MariaDB and Oracle
(spec OSS-DAQ-CON-001 section 15.11)."""
from .connector import SqlConnector

__all__ = ["SqlConnector"]
