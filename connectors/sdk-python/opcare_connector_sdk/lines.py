"""Byte streams for meter and field-bus connectors: a TCP connection (a meter's own port or a serial-to-Ethernet
gateway in transparent mode) or a local serial port (pyserial, BSD, in a worker thread).

    stream = await open_stream({"transport": "tcp", "host": "10.1.1.5", "port": 4059})
    stream = await open_stream({"transport": "serial", "serial": {"device": "/dev/ttyUSB0", "baud": 2400, "parity": "E"}})
    await stream.write(b"..."); data = await stream.read(256); await stream.close()

Serial ports are shared by every device on a bus, so open_stream hands out one lock per device path: hold
stream.lock while talking to one device.
"""
from __future__ import annotations

import asyncio
import threading

from .core import ConnectorError

_LOCKS: dict[str, asyncio.Lock] = {}


def bus_lock(key: str) -> asyncio.Lock:
    """One lock per serial device or gateway address, for every device behind it."""
    if key not in _LOCKS:
        _LOCKS[key] = asyncio.Lock()
    return _LOCKS[key]


class TcpStream:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, key: str):
        self.reader, self.writer, self.key = reader, writer, key
        self.lock = bus_lock(key)

    async def read(self, n: int = 4096) -> bytes:
        try:
            return await self.reader.read(n)
        except (ConnectionError, OSError):
            return b""

    async def write(self, data: bytes) -> None:
        try:
            self.writer.write(data)
            await self.writer.drain()
        except (ConnectionError, OSError) as exc:
            raise ConnectorError("CONN_CLOSED", f"{self.key}: {exc}") from None

    def set_baud(self, baud: int) -> None:
        """A transparent TCP gateway keeps its own line settings: nothing to do here."""

    def set_rts(self, on: bool) -> None:
        """No modem control lines on a TCP gateway."""

    async def flush(self) -> None:
        """Written data is already handed to the socket."""

    async def drain_input(self) -> None:
        while True:
            try:
                data = await asyncio.wait_for(self.reader.read(4096), 0.05)
            except asyncio.TimeoutError:
                return
            if not data:
                return

    async def close(self) -> None:
        try:
            self.writer.close()
            await asyncio.wait_for(self.writer.wait_closed(), 2)
        except (ConnectionError, OSError, asyncio.TimeoutError):
            pass


class SerialStream:
    def __init__(self, port, key: str):
        self.port, self.key = port, key
        self.lock = bus_lock(key)
        self._io = threading.Lock()

    async def read(self, n: int = 4096) -> bytes:
        while True:
            data = await asyncio.to_thread(self._read, n)
            if data is None:
                return b""
            if data:
                return data

    def _read(self, n):
        try:
            waiting = self.port.in_waiting
            return self.port.read(max(1, min(n, waiting)) if waiting else 1)
        except (OSError, ValueError):
            return None

    async def write(self, data: bytes) -> None:
        try:
            await asyncio.to_thread(self.port.write, data)
        except (OSError, ValueError) as exc:
            raise ConnectorError("CONN_CLOSED", f"{self.key}: {exc}") from None

    def set_baud(self, baud: int) -> None:
        self.port.baudrate = baud

    def set_rts(self, on: bool) -> None:
        """Half-duplex modems (HART FSK) transmit while RTS is on."""
        try:
            self.port.rts = on
        except (OSError, ValueError, AttributeError):
            pass

    async def flush(self) -> None:
        try:
            await asyncio.to_thread(self.port.flush)
        except (OSError, ValueError):
            pass

    async def drain_input(self) -> None:
        try:
            await asyncio.to_thread(self.port.reset_input_buffer)
        except (OSError, ValueError):
            pass

    async def close(self) -> None:
        try:
            self.port.close()
        except OSError:
            pass


async def open_stream(cfg: dict, timeout_s: float = 10.0):
    """cfg: {"transport": "tcp", "host", "port"} or {"transport": "serial", "serial": {device, baud, data_bits,
    parity, stop_bits}}. Raises ConnectorError CONN_REFUSED / CONN_TIMEOUT."""
    if cfg.get("transport", "tcp") == "serial":
        s = cfg["serial"]
        try:
            import serial
        except ImportError:
            raise ConnectorError("INTERNAL", "pyserial is not installed here (the connector image has it)") from None
        try:
            port = await asyncio.to_thread(lambda: serial.serial_for_url(
                s["device"], baudrate=s.get("baud", 9600), bytesize=s.get("data_bits", 8), parity=s.get("parity", "N"),
                stopbits=s.get("stop_bits", 1), timeout=0.2))
        except (serial.SerialException, OSError, ValueError) as exc:
            raise ConnectorError("CONN_REFUSED", f"cannot open {s['device']}: {exc}") from None
        return SerialStream(port, s["device"])
    host, port = cfg["host"], cfg["port"]
    try:
        r, w = await asyncio.wait_for(asyncio.open_connection(host, port), timeout_s)
    except asyncio.TimeoutError:
        raise ConnectorError("CONN_TIMEOUT", f"{host}:{port}: no answer") from None
    except OSError as exc:
        raise ConnectorError("CONN_REFUSED", f"{host}:{port}: {exc.strerror or exc}") from None
    return TcpStream(r, w, f"{host}:{port}")


def line_key(cfg: dict) -> str:
    """The bus a device is on: its serial device, or the gateway's host:port. Devices on one bus take turns."""
    if cfg.get("transport", "tcp") == "serial":
        return cfg["serial"]["device"]
    return f"{cfg['host']}:{cfg['port']}"
