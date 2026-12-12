"""HTTP/2 (RFC 9113) for gRPC, Opcare's own code on asyncio streams, client and server roles: the connection preface,
SETTINGS, HEADERS / CONTINUATION with HPACK (hpack.py), DATA with flow control (both connection and stream windows),
WINDOW_UPDATE, PING, RST_STREAM and GOAWAY. No server push, no priorities, no h2c upgrade (gRPC uses TLS with ALPN
"h2", or cleartext HTTP/2 with prior knowledge).
"""
from __future__ import annotations

import asyncio
import struct

from . import hpack

PREFACE = b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n"
DATA, HEADERS, PRIORITY, RST_STREAM, SETTINGS, PUSH_PROMISE, PING, GOAWAY, WINDOW_UPDATE, CONTINUATION = range(10)
END_STREAM, ACK, END_HEADERS, PADDED, PRIO = 0x1, 0x1, 0x4, 0x8, 0x20
S_HEADER_TABLE_SIZE, S_ENABLE_PUSH, S_MAX_CONCURRENT, S_INITIAL_WINDOW, S_MAX_FRAME, S_MAX_HEADER_LIST = 1, 2, 3, 4, 5, 6
OUR_WINDOW = 1 << 24
MAX_FRAME = 16384
ERRORS = {0: "NO_ERROR", 1: "PROTOCOL_ERROR", 2: "INTERNAL_ERROR", 3: "FLOW_CONTROL_ERROR", 5: "STREAM_CLOSED", 6: "FRAME_SIZE_ERROR",
          7: "REFUSED_STREAM", 8: "CANCEL", 9: "COMPRESSION_ERROR", 11: "ENHANCE_YOUR_CALM", 13: "HTTP_1_1_REQUIRED"}


class H2Error(Exception):
    pass


class Stream:
    def __init__(self, conn: "Connection", sid: int):
        self.conn, self.id = conn, sid
        self.headers: asyncio.Future = asyncio.get_running_loop().create_future()
        self.trailers: list[tuple[str, str]] | None = None
        self.data: asyncio.Queue = asyncio.Queue()
        self.send_window = conn.peer_initial_window
        self.window_open = asyncio.Event()
        self.window_open.set()
        self.closed_remote = False
        self.closed_local = False
        self.reset: int | None = None

    async def send_headers(self, headers: list[tuple[str, str]], end_stream: bool = False) -> None:
        await self.conn.send_headers(self, headers, end_stream)

    async def send_data(self, data: bytes, end_stream: bool = False) -> None:
        await self.conn.send_data(self, data, end_stream)

    async def read(self) -> bytes | None:
        """The next DATA payload, or None when the peer ended the stream. Raises H2Error on reset."""
        item = await self.data.get()
        if isinstance(item, Exception):
            raise item
        return item

    async def reset_stream(self, code: int = 8) -> None:
        if not (self.closed_local and self.closed_remote):
            await self.conn.frame(RST_STREAM, 0, self.id, struct.pack(">I", code))
        self.closed_local = self.closed_remote = True


class Connection:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, client: bool, on_stream=None):
        self.r, self.w, self.client, self.on_stream = reader, writer, client, on_stream
        self.dec = hpack.Decoder()
        self.streams: dict[int, Stream] = {}
        self.next_id = 1 if client else 2
        self.peer_initial_window = 65535
        self.peer_max_frame = MAX_FRAME
        self.send_window = 65535
        self.window_open = asyncio.Event()
        self.window_open.set()
        self.lock = asyncio.Lock()
        self.closed = asyncio.Event()
        self.close_reason: Exception | None = None
        self.task: asyncio.Task | None = None
        self.settings_acked = asyncio.Event()
        self.goaway_last: int | None = None
        self._hdr: tuple[int, int, bytearray] | None = None     # stream, flags, header block being collected

    async def start(self) -> None:
        if self.client:
            self.w.write(PREFACE)
        else:
            got = await asyncio.wait_for(self.r.readexactly(len(PREFACE)), 10)
            if got != PREFACE:
                raise H2Error("not an HTTP/2 connection preface")
        await self.frame(SETTINGS, 0, 0, struct.pack(">HIHIHI", S_ENABLE_PUSH, 0, S_INITIAL_WINDOW, OUR_WINDOW, S_MAX_CONCURRENT, 1000)
                         if self.client else struct.pack(">HIHI", S_INITIAL_WINDOW, OUR_WINDOW, S_MAX_CONCURRENT, 1000))
        await self.frame(WINDOW_UPDATE, 0, 0, struct.pack(">I", OUR_WINDOW - 65535))
        self.task = asyncio.create_task(self._reader())

    async def frame(self, ftype: int, flags: int, sid: int, payload: bytes = b"") -> None:
        async with self.lock:
            if self.w.is_closing():
                raise H2Error("connection closed")
            self.w.write(struct.pack(">I", len(payload))[1:] + bytes([ftype, flags]) + struct.pack(">I", sid & 0x7FFFFFFF) + payload)
            await self.w.drain()

    def new_stream(self) -> Stream:
        if self.closed.is_set():
            raise self.close_reason or H2Error("connection closed")
        s = Stream(self, self.next_id)
        self.next_id += 2
        self.streams[s.id] = s
        return s

    async def send_headers(self, s: Stream, headers: list[tuple[str, str]], end_stream: bool) -> None:
        block = hpack.encode(headers)
        first, rest = block[:self.peer_max_frame], block[self.peer_max_frame:]
        flags = (END_STREAM if end_stream else 0) | (0 if rest else END_HEADERS)
        async with self.lock:                                     # header blocks must not interleave
            self.w.write(struct.pack(">I", len(first))[1:] + bytes([HEADERS, flags]) + struct.pack(">I", s.id) + first)
            while rest:
                part, rest = rest[:self.peer_max_frame], rest[self.peer_max_frame:]
                self.w.write(struct.pack(">I", len(part))[1:] + bytes([CONTINUATION, 0 if rest else END_HEADERS]) + struct.pack(">I", s.id) + part)
            await self.w.drain()
        if end_stream:
            s.closed_local = True

    async def send_data(self, s: Stream, data: bytes, end_stream: bool) -> None:
        view = memoryview(data)
        while True:
            n = min(len(view), self.peer_max_frame)
            while n and (self.send_window <= 0 or s.send_window <= 0):
                self.window_open.clear()
                s.window_open.clear()
                waits = {asyncio.ensure_future(self.window_open.wait()), asyncio.ensure_future(s.window_open.wait()),
                         asyncio.ensure_future(self.closed.wait())}
                _, pending = await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
                for f in pending:
                    f.cancel()
                if self.closed.is_set():
                    raise self.close_reason or H2Error("connection closed")
                if s.reset is not None:
                    raise H2Error(f"stream reset ({ERRORS.get(s.reset, s.reset)})")
            n = min(n, self.send_window, s.send_window) if n else 0
            chunk, view = bytes(view[:n]), view[n:]
            self.send_window -= n
            s.send_window -= n
            last = not len(view)
            await self.frame(DATA, END_STREAM if (end_stream and last) else 0, s.id, chunk)
            if last:
                break
        if end_stream:
            s.closed_local = True

    async def close(self, code: int = 0) -> None:
        if not self.w.is_closing():
            try:
                await self.frame(GOAWAY, 0, 0, struct.pack(">II", max(self.next_id - 2, 0), code))
            except (H2Error, ConnectionError, OSError):
                pass
            self.w.close()
        if self.task:
            self.task.cancel()
        self._fail(H2Error("connection closed"))

    def _fail(self, exc: Exception) -> None:
        if not self.closed.is_set():
            self.close_reason = exc
            self.closed.set()
        for s in self.streams.values():
            if not s.headers.done():
                s.headers.set_exception(exc)
            if not s.closed_remote:
                s.data.put_nowait(exc)
                s.closed_remote = True
        self.window_open.set()

    async def _reader(self) -> None:
        try:
            while True:
                head = await self.r.readexactly(9)
                length = int.from_bytes(head[:3], "big")
                ftype, flags, sid = head[3], head[4], struct.unpack(">I", head[5:])[0] & 0x7FFFFFFF
                if length > OUR_WINDOW:
                    raise H2Error("frame too large")
                payload = await self.r.readexactly(length)
                await self._on_frame(ftype, flags, sid, payload)
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            self._fail(H2Error("connection closed by the peer"))
        except (H2Error, hpack.HpackError) as exc:
            self._fail(H2Error(str(exc)))
            self.w.close()
        except asyncio.CancelledError:
            raise

    def _unpad(self, flags: int, payload: bytes) -> bytes:
        if flags & PADDED:
            pad = payload[0]
            payload = payload[1:len(payload) - pad]
        return payload

    async def _on_frame(self, ftype: int, flags: int, sid: int, payload: bytes) -> None:
        if self._hdr is not None and ftype != CONTINUATION:
            raise H2Error("header block interrupted")
        if ftype == SETTINGS:
            if flags & ACK:
                self.settings_acked.set()
                return
            for i in range(0, len(payload) - 5, 6):
                k, v = struct.unpack_from(">HI", payload, i)
                if k == S_INITIAL_WINDOW:
                    delta = v - self.peer_initial_window
                    self.peer_initial_window = v
                    for s in self.streams.values():
                        s.send_window += delta
                        s.window_open.set()
                elif k == S_MAX_FRAME:
                    self.peer_max_frame = v
            await self.frame(SETTINGS, ACK, 0)
        elif ftype == PING:
            if not flags & ACK:
                await self.frame(PING, ACK, 0, payload)
        elif ftype == WINDOW_UPDATE:
            inc = struct.unpack(">I", payload)[0] & 0x7FFFFFFF
            if sid == 0:
                self.send_window += inc
                self.window_open.set()
            elif sid in self.streams:
                self.streams[sid].send_window += inc
                self.streams[sid].window_open.set()
        elif ftype == GOAWAY:
            last, code = struct.unpack_from(">II", payload)
            self.goaway_last = last & 0x7FFFFFFF
            self._fail(H2Error(f"the server closed the connection (GOAWAY {ERRORS.get(code, code)})"))
        elif ftype == RST_STREAM:
            s = self.streams.get(sid)
            if s:
                s.reset = struct.unpack(">I", payload)[0]
                err = H2Error(f"stream reset by the peer ({ERRORS.get(s.reset, s.reset)})")
                if not s.headers.done():
                    s.headers.set_exception(err)
                if not s.closed_remote:
                    s.data.put_nowait(err)
                    s.closed_remote = True
                s.window_open.set()
        elif ftype in (HEADERS, CONTINUATION):
            if ftype == HEADERS:
                block = self._unpad(flags, payload)
                if flags & PRIO:
                    block = block[5:]
                self._hdr = (sid, flags, bytearray(block))
            else:
                if self._hdr is None or self._hdr[0] != sid:
                    raise H2Error("unexpected CONTINUATION")
                self._hdr[2].extend(payload)
            if flags & END_HEADERS:
                hsid, hflags, block = self._hdr
                self._hdr = None
                headers = self.dec.decode(bytes(block))
                await self._on_headers(hsid, hflags, headers)
        elif ftype == DATA:
            s = self.streams.get(sid)
            if length := len(payload):
                await self.frame(WINDOW_UPDATE, 0, 0, struct.pack(">I", length))
                if s and not (flags & END_STREAM):
                    await self.frame(WINDOW_UPDATE, 0, sid, struct.pack(">I", length))
            if s is None:
                return
            data = self._unpad(flags, payload)
            if data:
                s.data.put_nowait(data)
            if flags & END_STREAM:
                s.closed_remote = True
                s.data.put_nowait(None)
        elif ftype == PUSH_PROMISE:
            raise H2Error("server push was disabled")

    async def _on_headers(self, sid: int, flags: int, headers: list) -> None:
        s = self.streams.get(sid)
        if s is None:
            if self.client or sid % 2 == 0:
                return
            s = Stream(self, sid)
            self.streams[sid] = s
            s.headers.set_result(headers)
            if self.on_stream:
                asyncio.create_task(self.on_stream(s))
        elif not s.headers.done():
            s.headers.set_result(headers)
        else:
            s.trailers = headers
        if flags & END_STREAM:
            s.closed_remote = True
            s.data.put_nowait(None)
