"""Opcare DAQ file connector: CSV, JSON and JSON Lines files from folders, FTP, FTPS and SFTP, read-only
(spec OSS-DAQ-CON-001 section 15.13)."""
from .connector import FileConnector

__all__ = ["FileConnector"]
