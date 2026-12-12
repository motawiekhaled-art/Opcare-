"""gRPC over HTTP/2 (the gRPC "PROTOCOL-HTTP2" specification), Opcare's own code on h2.py: length-prefixed messages,
request headers (content-type application/grpc, te: trailers, grpc-timeout, metadata), status from trailers or
Trailers-Only responses, unary, server-streaming and bidirectional calls on the client side, and a small server for
the simulators. Message compression is not used (grpc-encoding identity).
"""
from __future__ import annotations

import asyncio
import ssl
import struct
import urllib.parse

from opcare_connector_sdk import ConnectorError

from . import h2

STATUS = {0: "OK", 1: "CANCELLED", 2: "UNKNOWN", 3: "INVALID_ARGUMENT", 4: "DEADLINE_EXCEEDED", 5: "NOT_FOUND", 6: "ALREADY_EXISTS",
          7: "PERMISSION_DENIED", 8: "RESOURCE_EXHAUSTED", 9: "FAILED_PRECONDITION", 10: "ABORTED", 11: "OUT_OF_RANGE",
          12: "UNIMPLEMENTED", 13: "INTERNAL", 14: "UNAVAILABLE", 15: "DATA_LOSS", 16: "UNAUTHENTICATED"}
CODES = {16: "AUTH_FAILED", 7: "AUTH_FAILED", 12: "OP_UNSUPPORTED", 5: "POINT_NOT_FOUND", 14: "CONN_CLOSED", 4: "TIMEOUT",
         3: "ADDR_INVALID", 8: "DEVICE_BUSY"}
MAX_MESSAGE = 64 * 1024 * 1024


class GrpcError(ConnectorError):
    def __init__(self, status: int, message: str = ""):
        super().__init__(CODES.get(status, "PROTOCOL_ERROR"), f"gRPC {STATUS.get(status, status)}{': ' + message if message else ''}")
        self.status, self.detail = status, message


def frame(msg: bytes) -> bytes:
    return b"\x00" + struct.pack(">I", len(msg)) + msg


class MessageReader:
    """Length-prefixed gRPC messages out of a stream's DATA payloads."""

    def __init__(self, stream: h2.Stream):
        self.s, self.buf, self.done = stream, bytearray(), False

    async def next(self) -> bytes | None:
        while True:
            if len(self.buf) >= 5:
                flag, n = self.buf[0], struct.unpack(">I", self.buf[1:5])[0]
                if n > MAX_MESSAGE:
                    raise ConnectorError("PROTOCOL_ERROR", "gRPC message too large")
                if flag & 1:
                    raise ConnectorError("PROTOCOL_ERROR", "compressed gRPC message (compression was not offered)")
                if len(self.buf) >= 5 + n:
                    msg = bytes(self.buf[5:5 + n])
                    del self.buf[:5 + n]
                    return msg
            if self.done:
                if self.buf:
                    raise ConnectorError("PROTOCOL_ERROR", "gRPC stream ended inside a message")
                return None
            try:
                chunk = await self.s.read()
            except h2.H2Error as exc:
                raise ConnectorError("CONN_CLOSED", str(exc)) from None
            if chunk is None:
                self.done = True
            else:
                self.buf += chunk


def _status_of(headers: list) -> tuple[int | None, str]:
    h = dict(headers or [])
    if "grpc-status" not in h:
        return None, ""
    return int(h["grpc-status"]), urllib.parse.unquote(h.get("grpc-message", ""))


class Call:
    def __init__(self, ch: "Channel", stream: h2.Stream):
        self.ch, self.stream, self.reader = ch, stream, MessageReader(stream)
        self.headers: list | None = None

    async def _check_headers(self) -> None:
        if self.headers is None:
            try:
                self.headers = await self.stream.headers
            except h2.H2Error as exc:
                raise ConnectorError("CONN_CLOSED", str(exc)) from None
            h = dict(self.headers)
            if h.get(":status") not in ("200", None):
                raise ConnectorError("AUTH_FAILED" if h.get(":status") in ("401", "403") else "PROTOCOL_ERROR",
                                     f"HTTP {h.get(':status')} (not a gRPC server?)")
            st, msg = _status_of(self.headers)                      # Trailers-Only: an error at once
            if st is not None and st != 0:
                raise GrpcError(st, msg)

    async def send(self, msg: bytes, end: bool = False) -> None:
        try:
            await self.stream.send_data(frame(msg), end)
        except h2.H2Error as exc:
            raise ConnectorError("CONN_CLOSED", str(exc)) from None

    async def recv(self) -> bytes | None:
        """The next response message, or None at the end (after checking the status)."""
        await self._check_headers()
        msg = await self.reader.next()
        if msg is None:
            st, text = _status_of(self.stream.trailers or self.headers)
            if st is None:
                raise ConnectorError("PROTOCOL_ERROR", "the gRPC response ended without a status")
            if st != 0:
                raise GrpcError(st, text)
        return msg

    async def cancel(self) -> None:
        try:
            await self.stream.reset_stream(8)
        except (h2.H2Error, ConnectionError, OSError):
            pass


class Channel:
    def __init__(self, target: str, tls: ssl.SSLContext | None = None, metadata: dict | None = None, authority: str | None = None,
                 timeout: float = 10.0, guard=None):
        host, _, port = target.rpartition(":")
        self.host, self.port = host.strip("[]") or target, int(port) if port.isdigit() else (443 if tls else 80)
        self.tls, self.metadata, self.timeout, self.guard = tls, metadata or {}, timeout, guard
        self.authority = authority or f"{self.host}:{self.port}"
        self.conn: h2.Connection | None = None

    async def connect(self) -> None:
        ctx = self.tls
        if ctx is not None:
            ctx.set_alpn_protocols(["h2"])
        try:
            r, w = await asyncio.wait_for(asyncio.open_connection(self.host, self.port, ssl=ctx, server_hostname=self.host if ctx else None,
                                                                  limit=2 ** 20), self.timeout)
        except asyncio.TimeoutError:
            raise ConnectorError("CONN_TIMEOUT", f"{self.host}:{self.port}: no answer") from None
        except ssl.SSLError as exc:
            raise ConnectorError("TLS_FAILED", f"{self.host}:{self.port}: {exc}") from None
        except OSError as exc:
            raise ConnectorError("CONN_REFUSED", f"{self.host}:{self.port}: {exc.strerror or exc}") from None
        if ctx is not None and w.get_extra_info("ssl_object").selected_alpn_protocol() != "h2":
            w.close()
            raise ConnectorError("PROTOCOL_ERROR", f"{self.host}:{self.port}: the server does not speak HTTP/2 (ALPN)")
        self.conn = h2.Connection(r, w, client=True)
        try:
            await self.conn.start()
        except (h2.H2Error, ConnectionError, OSError) as exc:
            raise ConnectorError("PROTOCOL_ERROR", f"HTTP/2: {exc}") from None

    async def close(self) -> None:
        if self.conn:
            await self.conn.close()
            self.conn = None

    @property
    def alive(self) -> bool:
        return self.conn is not None and not self.conn.closed.is_set()

    async def open(self, method: str, timeout: float | None = None, guard_name: str | None = None) -> Call:
        """method: '/package.Service/Method'."""
        if self.guard is not None:
            self.guard.check(guard_name or method)
        if not self.alive:
            raise ConnectorError("CONN_CLOSED", "not connected")
        headers = [(":method", "POST"), (":scheme", "https" if self.tls else "http"), (":path", method), (":authority", self.authority),
                   ("content-type", "application/grpc"), ("te", "trailers"), ("user-agent", "opcare-daq-grpc/1.0"), ("grpc-accept-encoding", "identity")]
        if timeout:
            headers.append(("grpc-timeout", f"{max(1, int(timeout * 1000))}m"))
        headers += [(k.lower(), v) for k, v in self.metadata.items()]
        try:
            s = self.conn.new_stream()
            await s.send_headers(headers)
        except h2.H2Error as exc:
            raise ConnectorError("CONN_CLOSED", str(exc)) from None
        return Call(self, s)

    async def unary(self, method: str, request: bytes, timeout: float | None = None, guard_name: str | None = None) -> bytes:
        t = timeout or self.timeout
        call = await self.open(method, t, guard_name)

        async def go():
            await call.send(request, end=True)
            msg = await call.recv()
            if msg is None:
                raise ConnectorError("PROTOCOL_ERROR", f"{method}: no response message")
            while await call.recv() is not None:
                pass
            return msg
        try:
            return await asyncio.wait_for(go(), t)
        except asyncio.TimeoutError:
            await call.cancel()
            raise ConnectorError("TIMEOUT", f"{method}: no answer in {t:.0f} s") from None


# ------------------------------------------------------------------ server (simulators and tests)
class Server:
    """handlers: {'/pkg.Svc/Method': async fn(requests: async iterator of bytes, context) -> async iterator of bytes}.
    context.metadata holds the request headers; raise GrpcError to end with a status."""

    def __init__(self, handlers: dict, check=None):
        self.handlers, self.check = handlers, check
        self.server = None
        self.port = 0
        self.calls: list[str] = []
        self.conns: list[h2.Connection] = []

    async def start(self, host: str = "127.0.0.1", port: int = 0, ssl_ctx: ssl.SSLContext | None = None) -> "Server":
        if ssl_ctx is not None:
            ssl_ctx.set_alpn_protocols(["h2"])
        self.server = await asyncio.start_server(self._conn, host, port, ssl=ssl_ctx, limit=2 ** 20)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    def stop(self) -> None:
        if self.server:
            self.server.close()
        for c in self.conns:
            c.w.close()

    async def _conn(self, r, w) -> None:
        conn = h2.Connection(r, w, client=False, on_stream=self._stream)
        self.conns.append(conn)
        try:
            await conn.start()
            await conn.closed.wait()
        except (h2.H2Error, asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionError, OSError):
            w.close()

    async def _stream(self, s: h2.Stream) -> None:
        hdrs = dict(await s.headers)
        path = hdrs.get(":path", "")
        self.calls.append(path)
        handler = self.handlers.get(path)

        async def trailers_only(status: int, msg: str = "") -> None:
            await s.send_headers([(":status", "200"), ("content-type", "application/grpc"), ("grpc-status", str(status)),
                                  ("grpc-message", urllib.parse.quote(msg))], end_stream=True)
        sent_headers = False
        try:
            if self.check:
                st = self.check(hdrs)
                if st:
                    await trailers_only(st, STATUS.get(st, ""))
                    return
            if handler is None:
                await trailers_only(12, f"unknown method {path}")
                return
            reader = MessageReader(s)

            async def requests():
                while True:
                    m = await reader.next()
                    if m is None:
                        return
                    yield m
            ctx = type("Ctx", (), {"metadata": hdrs})()
            async for out in handler(requests(), ctx):
                if not sent_headers:
                    await s.send_headers([(":status", "200"), ("content-type", "application/grpc")])
                    sent_headers = True
                await s.send_data(frame(out))
            if not sent_headers:
                await s.send_headers([(":status", "200"), ("content-type", "application/grpc")])
            await s.send_headers([("grpc-status", "0")], end_stream=True)
        except GrpcError as exc:
            try:
                if sent_headers:
                    await s.send_headers([("grpc-status", str(exc.status)), ("grpc-message", urllib.parse.quote(exc.detail))], end_stream=True)
                else:
                    await trailers_only(exc.status, exc.detail)
            except (h2.H2Error, ConnectionError, OSError):
                pass
        except (h2.H2Error, ConnectorError, ConnectionError, OSError):
            pass
