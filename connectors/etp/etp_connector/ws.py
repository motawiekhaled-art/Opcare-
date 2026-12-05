"""A small WebSocket implementation (RFC 6455), Opcare's own code on asyncio streams: the client side for the ETP
connector (ws:// and wss://, extra headers for authentication, one subprotocol) and the server side used by the
simulated ETP store. Binary and text messages, fragmentation, ping/pong and the closing handshake; no extensions.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import ssl
import struct
import urllib.parse

from opcare_connector_sdk import ConnectorError

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"   # RFC 6455 section 1.3
MAX_MESSAGE = 64 * 1024 * 1024


class Closed(ConnectorError):
    pass


class WebSocket:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, client: bool, subprotocol: str = ""):
        self.r, self.w, self.client, self.subprotocol = reader, writer, client, subprotocol
        self.closed = False
        self.close_code: int | None = None
        self._send_lock = asyncio.Lock()

    async def _frame(self, opcode: int, payload: bytes) -> None:
        head = bytes([0x80 | opcode])
        n = len(payload)
        mask_bit = 0x80 if self.client else 0
        if n < 126:
            head += bytes([mask_bit | n])
        elif n < 65536:
            head += bytes([mask_bit | 126]) + struct.pack(">H", n)
        else:
            head += bytes([mask_bit | 127]) + struct.pack(">Q", n)
        if self.client:
            key = os.urandom(4)
            head += key
            payload = _mask(payload, key)
        async with self._send_lock:
            try:
                self.w.write(head + payload)
                await self.w.drain()
            except (ConnectionError, OSError) as exc:
                self.closed = True
                raise Closed("CONN_CLOSED", f"WebSocket closed: {exc}") from None

    async def send(self, data: bytes | str) -> None:
        if self.closed:
            raise Closed("CONN_CLOSED", "WebSocket closed")
        await self._frame(0x1 if isinstance(data, str) else 0x2, data.encode() if isinstance(data, str) else data)

    async def recv(self) -> bytes | str:
        """The next complete message; answers pings itself. Raises Closed when the connection ends."""
        parts, first = [], None
        total = 0
        while True:
            try:
                h = await self.r.readexactly(2)
                fin, opcode, masked, n = h[0] & 0x80, h[0] & 0x0F, h[1] & 0x80, h[1] & 0x7F
                if n == 126:
                    n = struct.unpack(">H", await self.r.readexactly(2))[0]
                elif n == 127:
                    n = struct.unpack(">Q", await self.r.readexactly(8))[0]
                key = await self.r.readexactly(4) if masked else None
                if n > MAX_MESSAGE:
                    raise Closed("PROTOCOL_ERROR", "WebSocket frame too large")
                payload = await self.r.readexactly(n)
            except (asyncio.IncompleteReadError, ConnectionError, OSError):
                self.closed = True
                raise Closed("CONN_CLOSED", "the WebSocket connection closed") from None
            if key:
                payload = _mask(payload, key)
            if opcode == 0x8:                                             # close
                self.close_code = struct.unpack(">H", payload[:2])[0] if len(payload) >= 2 else 1005
                if not self.closed:
                    try:
                        await self._frame(0x8, payload[:2])
                    except Closed:
                        pass
                self.closed = True
                reason = payload[2:].decode("utf-8", "replace")
                raise Closed("CONN_CLOSED", f"the server closed the WebSocket ({self.close_code}{': ' + reason if reason else ''})")
            if opcode == 0x9:                                             # ping
                await self._frame(0xA, payload)
                continue
            if opcode == 0xA:                                             # pong
                continue
            if opcode in (0x1, 0x2):
                first, parts, total = opcode, [payload], len(payload)
            elif opcode == 0x0 and first is not None:
                parts.append(payload)
                total += len(payload)
            else:
                raise Closed("PROTOCOL_ERROR", f"unexpected WebSocket opcode {opcode}")
            if total > MAX_MESSAGE:
                raise Closed("PROTOCOL_ERROR", "WebSocket message too large")
            if fin:
                data = b"".join(parts)
                return data.decode("utf-8") if first == 0x1 else data

    async def ping(self, data: bytes = b"") -> None:
        await self._frame(0x9, data)

    async def close(self, code: int = 1000, reason: str = "") -> None:
        if not self.closed:
            try:
                await self._frame(0x8, struct.pack(">H", code) + reason.encode()[:120])
            except Closed:
                pass
            self.closed = True
        try:
            self.w.close()
        except OSError:
            pass


def _mask(payload: bytes, key: bytes) -> bytes:
    n = len(payload)
    k = (key * (n // 4 + 1))[:n]
    return (int.from_bytes(payload, "big") ^ int.from_bytes(k, "big")).to_bytes(n, "big") if n else b""


async def connect(url: str, headers: dict | None = None, subprotocol: str = "", ssl_context: ssl.SSLContext | None = None,
                  timeout: float = 10.0) -> WebSocket:
    u = urllib.parse.urlsplit(url)
    secure = u.scheme == "wss"
    port = u.port or (443 if secure else 80)
    path = (u.path or "/") + (f"?{u.query}" if u.query else "")
    try:
        r, w = await asyncio.wait_for(asyncio.open_connection(u.hostname, port, ssl=(ssl_context or ssl.create_default_context()) if secure else None,
                                                              server_hostname=u.hostname if secure else None, limit=2 ** 20), timeout)
    except asyncio.TimeoutError:
        raise ConnectorError("CONN_TIMEOUT", f"{u.hostname}:{port}: no answer") from None
    except ssl.SSLError as exc:
        raise ConnectorError("TLS_FAILED", f"{u.hostname}:{port}: {exc}") from None
    except OSError as exc:
        raise ConnectorError("CONN_REFUSED", f"{u.hostname}:{port}: {exc.strerror or exc}") from None
    key = base64.b64encode(os.urandom(16)).decode()
    lines = [f"GET {path} HTTP/1.1", f"Host: {u.hostname}:{port}", "Upgrade: websocket", "Connection: Upgrade",
             f"Sec-WebSocket-Key: {key}", "Sec-WebSocket-Version: 13"]
    if subprotocol:
        lines.append(f"Sec-WebSocket-Protocol: {subprotocol}")
    lines += [f"{k}: {v}" for k, v in (headers or {}).items()]
    w.write(("\r\n".join(lines) + "\r\n\r\n").encode())
    try:
        await w.drain()
        head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), timeout)
    except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError, OSError):
        w.close()
        raise ConnectorError("CONN_TIMEOUT", f"{u.hostname}:{port}: no WebSocket handshake answer") from None
    status_line, *hdr_lines = head.decode("latin-1").split("\r\n")
    hdrs = {k.strip().lower(): v.strip() for k, _, v in (h.partition(":") for h in hdr_lines if ":" in h)}
    code = int(status_line.split()[1]) if len(status_line.split()) > 1 and status_line.split()[1].isdigit() else 0
    if code != 101:
        w.close()
        if code in (401, 403):
            raise ConnectorError("AUTH_FAILED", f"{u.hostname}: HTTP {code} (credentials refused)")
        raise ConnectorError("PROTOCOL_ERROR", f"{u.hostname}: WebSocket upgrade refused (HTTP {code or status_line[:40]})")
    expect = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
    if hdrs.get("sec-websocket-accept") != expect:
        w.close()
        raise ConnectorError("PROTOCOL_ERROR", f"{u.hostname}: bad Sec-WebSocket-Accept")
    if subprotocol and hdrs.get("sec-websocket-protocol", "") != subprotocol:
        w.close()
        raise ConnectorError("PROTOCOL_ERROR", f"{u.hostname}: the server did not accept the {subprotocol} subprotocol")
    return WebSocket(r, w, client=True, subprotocol=hdrs.get("sec-websocket-protocol", ""))


async def accept(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, subprotocols: tuple[str, ...] = (),
                 check=None) -> tuple[WebSocket | None, dict]:
    """Server side of the handshake. check(headers) -> None to accept or an HTTP status to refuse."""
    try:
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)
    except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError):
        writer.close()
        return None, {}
    req, *hdr_lines = head.decode("latin-1").split("\r\n")
    hdrs = {k.strip().lower(): v.strip() for k, _, v in (h.partition(":") for h in hdr_lines if ":" in h)}
    hdrs[":path"] = req.split()[1] if len(req.split()) > 1 else "/"
    refuse = check(hdrs) if check else None
    if refuse or hdrs.get("upgrade", "").lower() != "websocket" or "sec-websocket-key" not in hdrs:
        code = refuse or 400
        writer.write(f"HTTP/1.1 {code} {'Unauthorized' if code == 401 else 'Bad Request'}\r\nContent-Length: 0\r\n\r\n".encode())
        await writer.drain()
        writer.close()
        return None, hdrs
    offered = [p.strip() for p in hdrs.get("sec-websocket-protocol", "").split(",") if p.strip()]
    chosen = next((p for p in offered if p in subprotocols), "")
    accept_key = base64.b64encode(hashlib.sha1((hdrs["sec-websocket-key"] + GUID).encode()).digest()).decode()
    resp = ["HTTP/1.1 101 Switching Protocols", "Upgrade: websocket", "Connection: Upgrade", f"Sec-WebSocket-Accept: {accept_key}"]
    if chosen:
        resp.append(f"Sec-WebSocket-Protocol: {chosen}")
    writer.write(("\r\n".join(resp) + "\r\n\r\n").encode())
    await writer.drain()
    return WebSocket(reader, writer, client=False, subprotocol=chosen), hdrs
