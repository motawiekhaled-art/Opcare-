"""AMQP 0-9-1 consumer (RabbitMQ, LavinMQ, Qpid), Opcare code: frames, field tables, the connection handshake with
SASL PLAIN / AMQPLAIN / EXTERNAL / ANONYMOUS, heartbeats, one channel, Basic.Qos, a temporary queue bound to an
exchange or an existing queue, Basic.Consume, deliveries (header and body frames) and Basic.Ack.

Never published: Basic.Publish, Exchange.Declare / Delete, Queue.Purge / Delete, durable queues. The only broker state
it creates is an exclusive, auto-delete, server-named queue (with its bindings) that disappears with the connection.
"""
from __future__ import annotations

import asyncio
import ssl
import struct
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable

from opcare_connector_sdk import ConnectorError

FRAME_METHOD, FRAME_HEADER, FRAME_BODY, FRAME_HEARTBEAT, FRAME_END = 1, 2, 3, 8, 0xCE
PROTOCOL_HEADER = b"AMQP\x00\x00\x09\x01"
REPLY_TEXT = {320: "connection forced (broker shutting down)", 402: "invalid path (virtual host)", 403: "access refused",
              404: "not found (queue or exchange)", 405: "resource locked (exclusive queue in use)", 406: "precondition failed",
              501: "frame error", 502: "syntax error", 503: "command invalid", 504: "channel error", 530: "not allowed", 540: "not implemented",
              541: "internal error"}


# ---------------------------------------------------------------- encoding
def shortstr(s: str | bytes) -> bytes:
    b = s.encode() if isinstance(s, str) else s
    return bytes([len(b)]) + b


def longstr(s: str | bytes) -> bytes:
    b = s.encode() if isinstance(s, str) else s
    return struct.pack(">I", len(b)) + b


def table(d: dict) -> bytes:
    out = b""
    for k, v in d.items():
        out += shortstr(k) + field_value(v)
    return struct.pack(">I", len(out)) + out


def field_value(v) -> bytes:
    if isinstance(v, bool):
        return b"t" + bytes([1 if v else 0])
    if isinstance(v, int):
        return b"I" + struct.pack(">i", v) if -2 ** 31 <= v < 2 ** 31 else b"l" + struct.pack(">q", v)
    if isinstance(v, float):
        return b"d" + struct.pack(">d", v)
    if isinstance(v, dict):
        return b"F" + table(v)
    if isinstance(v, (list, tuple)):
        body = b"".join(field_value(x) for x in v)
        return b"A" + struct.pack(">I", len(body)) + body
    if v is None:
        return b"V"
    return b"S" + longstr(str(v) if not isinstance(v, bytes) else v)


class Reader:
    def __init__(self, b: bytes, i: int = 0):
        self.b, self.i = b, i

    def take(self, n: int) -> bytes:
        if self.i + n > len(self.b):
            raise ConnectorError("PROTOCOL_ERROR", "truncated AMQP frame")
        self.i += n
        return self.b[self.i - n:self.i]

    def u8(self): return self.take(1)[0]
    def u16(self): return struct.unpack(">H", self.take(2))[0]
    def u32(self): return struct.unpack(">I", self.take(4))[0]
    def u64(self): return struct.unpack(">Q", self.take(8))[0]
    def shortstr(self): return self.take(self.u8()).decode("utf-8", "replace")
    def longstr(self): return self.take(self.u32())

    def table(self) -> dict:
        end = self.u32()
        end += self.i
        out = {}
        while self.i < end:
            k = self.shortstr()
            out[k] = self.value()
        return out

    def value(self):
        t = self.take(1)
        if t == b"t":
            return bool(self.u8())
        if t == b"b":
            return struct.unpack(">b", self.take(1))[0]
        if t == b"B":
            return self.u8()
        if t in (b"s", b"U"):
            return struct.unpack(">h", self.take(2))[0]
        if t == b"u":
            return self.u16()
        if t == b"I":
            return struct.unpack(">i", self.take(4))[0]
        if t == b"i":
            return self.u32()
        if t in (b"l", b"L"):
            return struct.unpack(">q", self.take(8))[0]
        if t == b"f":
            return struct.unpack(">f", self.take(4))[0]
        if t == b"d":
            return struct.unpack(">d", self.take(8))[0]
        if t == b"D":
            scale, v = self.u8(), struct.unpack(">i", self.take(4))[0]
            return v / 10 ** scale
        if t == b"S":
            raw = self.longstr()
            try:
                return raw.decode("utf-8")
            except UnicodeDecodeError:
                return raw
        if t == b"x":
            return self.longstr()
        if t == b"A":
            end = self.u32() + self.i
            out = []
            while self.i < end:
                out.append(self.value())
            return out
        if t == b"T":
            return datetime.fromtimestamp(self.u64(), timezone.utc).isoformat()
        if t == b"F":
            return self.table()
        if t == b"V":
            return None
        raise ConnectorError("PROTOCOL_ERROR", f"unknown AMQP field type {t!r}")


def frame(ftype: int, channel: int, payload: bytes) -> bytes:
    return struct.pack(">BHI", ftype, channel, len(payload)) + payload + bytes([FRAME_END])


def method(channel: int, cls: int, meth: int, args: bytes = b"") -> bytes:
    return frame(FRAME_METHOD, channel, struct.pack(">HH", cls, meth) + args)


PROPS = ["content_type", "content_encoding", "headers", "delivery_mode", "priority", "correlation_id", "reply_to", "expiration",
         "message_id", "timestamp", "type", "user_id", "app_id", "cluster_id"]


def parse_properties(r: Reader) -> dict:
    flags, out = r.u16(), {}
    for k, name in enumerate(PROPS):
        if not flags & (1 << (15 - k)):
            continue
        if name == "headers":
            out[name] = r.table()
        elif name in ("delivery_mode", "priority"):
            out[name] = r.u8()
        elif name == "timestamp":
            out[name] = r.u64()
        else:
            out[name] = r.shortstr()
    return out


@dataclass
class Delivery:
    routing_key: str
    exchange: str
    delivery_tag: int
    redelivered: bool
    properties: dict = field(default_factory=dict)
    body: bytes = b""
    consumer_tag: str = ""


# ---------------------------------------------------------------- client
class Amqp091Client:
    """One connection, one channel. on_message(Delivery) is called for each message; acks are sent after it returns."""

    def __init__(self, guard, host: str, port: int, *, tls: ssl.SSLContext | None, auth: str, username: str | None, password: str | None,
                 vhost: str = "/", heartbeat_s: int = 30, prefetch: int = 200, name: str = "opcare-daq", timeout_s: float = 10.0):
        self.guard, self.host, self.port, self.tls = guard, host, port, tls
        self.auth, self.username, self.password, self.vhost = auth, username, password, vhost
        self.heartbeat_s, self.prefetch, self.name, self.timeout_s = heartbeat_s, prefetch, name, timeout_s
        self.reader = self.writer = None
        self.frames: asyncio.Queue = asyncio.Queue()
        self.closed = asyncio.Event()
        self.close_reason: ConnectorError | None = None
        self.server: dict = {}
        self.tasks: list[asyncio.Task] = []
        self.on_message: Callable[[Delivery], None] = lambda d: None
        self.queue_name = ""
        self.last_rx = time.monotonic()
        self.stats = {"messages": 0, "acks": 0, "bytes": 0}
        self.frame_max = 131072

    async def connect(self) -> None:
        self.guard.check("CONNECT")
        try:
            self.reader, self.writer = await asyncio.wait_for(asyncio.open_connection(self.host, self.port, ssl=self.tls,
                                                                                    server_hostname=self.host if self.tls else None), self.timeout_s)
        except ssl.SSLError as exc:
            raise ConnectorError("TLS_FAILED", f"{self.host}:{self.port}: {exc}") from None
        except (OSError, asyncio.TimeoutError) as exc:
            raise ConnectorError("CONN_TIMEOUT" if isinstance(exc, asyncio.TimeoutError) else "CONN_REFUSED", f"{self.host}:{self.port}: {exc or 'no answer'}") from None
        self.writer.write(PROTOCOL_HEADER)
        self.tasks.append(asyncio.get_running_loop().create_task(self._read_loop()))
        start = await self._expect(0, 10, 10)
        r = Reader(start, 4)
        r.u8(), r.u8()
        self.server = r.table()
        mechs = r.longstr().decode().split()
        mech = {"plain": "PLAIN", "external": "EXTERNAL", "anonymous": "ANONYMOUS"}[self.auth]
        if mech == "PLAIN" and "PLAIN" not in mechs and "AMQPLAIN" in mechs:
            mech = "AMQPLAIN"
        if mech not in mechs:
            raise ConnectorError("AUTH_FAILED", f"the broker does not offer {mech} (it offers {', '.join(mechs)})")
        resp = {"PLAIN": f"\0{self.username or ''}\0{self.password or ''}".encode(), "EXTERNAL": b"", "ANONYMOUS": b"",
                "AMQPLAIN": table({"LOGIN": self.username or "", "PASSWORD": self.password or ""})[4:]}[mech]
        props = {"product": "Opcare DAQ", "platform": "Python", "connection_name": self.name,
                 "capabilities": {"consumer_cancel_notify": True, "connection.blocked": True, "authentication_failure_close": True}}
        self._send(method(0, 10, 11, table(props) + shortstr(mech) + longstr(resp) + shortstr("en_US")))
        tune = await self._expect(0, 10, 30, auth_step=True)
        r = Reader(tune, 4)
        r.u16()                                                   # channel-max: one channel is enough
        fmax, hb = r.u32(), r.u16()
        self.frame_max = min(fmax or 131072, 131072)
        self.heartbeat_s = min(self.heartbeat_s, hb) if hb and self.heartbeat_s else (self.heartbeat_s or hb)
        self._send(method(0, 10, 31, struct.pack(">HIH", 1, self.frame_max, self.heartbeat_s)))
        self._send(method(0, 10, 40, shortstr(self.vhost) + shortstr("") + b"\x00"))
        await self._expect(0, 10, 41)
        self._send(method(1, 20, 10, shortstr("")))
        await self._expect(1, 20, 11)
        if self.heartbeat_s:
            self.tasks.append(asyncio.get_running_loop().create_task(self._heartbeat()))

    async def consume_temporary(self, exchange: str, binding_keys: list[str], headers_match: dict | None = None) -> str:
        """An exclusive, auto-delete, server-named queue bound to the exchange: a copy of the stream for us only."""
        self.guard.check("CONSUME")
        self._send(method(1, 60, 10, struct.pack(">IHB", 0, self.prefetch, 0)))
        await self._expect(1, 60, 11)
        self._send(method(1, 50, 10, struct.pack(">H", 0) + shortstr("") + bytes([0b01100]) + table({})))   # exclusive + auto-delete
        r = Reader(await self._expect(1, 50, 11), 4)
        self.queue_name = r.shortstr()
        for key in binding_keys or ["#"]:
            self._send(method(1, 50, 20, struct.pack(">H", 0) + shortstr(self.queue_name) + shortstr(exchange) + shortstr(key) + b"\x00"
                              + table(headers_match or {})))
            await self._expect(1, 50, 21)
        return await self._consume()

    async def consume_existing(self, queue: str) -> str:
        """An existing queue (checked with a passive declare: never created). Its messages are consumed: other
        consumers of the same queue do not get them."""
        self.guard.check("CONSUME")
        self._send(method(1, 60, 10, struct.pack(">IHB", 0, self.prefetch, 0)))
        await self._expect(1, 60, 11)
        self._send(method(1, 50, 10, struct.pack(">H", 0) + shortstr(queue) + bytes([0b00001]) + table({})))   # passive
        await self._expect(1, 50, 11)
        self.queue_name = queue
        return await self._consume()

    async def _consume(self) -> str:
        self._send(method(1, 60, 20, struct.pack(">H", 0) + shortstr(self.queue_name) + shortstr("") + b"\x00" + table({})))
        r = Reader(await self._expect(1, 60, 21), 4)
        return r.shortstr()

    # ---------------------------------------------------------------- frames
    def _send(self, data: bytes) -> None:
        if self.writer and not self.writer.is_closing():
            self.writer.write(data)

    async def _expect(self, channel: int, cls: int, meth: int, auth_step: bool = False) -> bytes:
        while True:
            try:
                ch, payload = await asyncio.wait_for(self.frames.get(), self.timeout_s)
            except asyncio.TimeoutError:
                if auth_step:
                    raise ConnectorError("AUTH_FAILED", f"{self.host}: the broker closed the connection during login (wrong user or password?)") from None
                raise ConnectorError("TIMEOUT", f"{self.host}: no answer to AMQP method {cls}.{meth}") from None
            if payload is None:
                if auth_step:
                    raise ConnectorError("AUTH_FAILED", f"{self.host}: login refused (wrong user or password)")
                raise self.close_reason or ConnectorError("CONN_CLOSED", f"{self.host}: connection closed")
            c, m = struct.unpack_from(">HH", payload)
            if (c, m) in ((10, 50), (20, 40)):
                r = Reader(payload, 4)
                code, text = r.u16(), r.shortstr()
                if (c, m) == (10, 50):
                    self._send(method(0, 10, 51))
                err = ConnectorError("AUTH_FAILED" if code == 403 and auth_step else "OP_FORBIDDEN" if code in (403, 405, 530) else
                                     "ADDR_INVALID" if code == 404 else "CONN_CLOSED", f"{self.host}: {REPLY_TEXT.get(code, code)}: {text}")
                self.close_reason = err
                raise err
            if (ch, c, m) == (channel, cls, meth):
                return payload

    async def _read_loop(self) -> None:
        body_for: Delivery | None = None
        size = 0
        try:
            hdr = await self.reader.readexactly(7)
            while True:
                ftype, ch, ln = struct.unpack(">BHI", hdr)
                payload = await self.reader.readexactly(ln)
                if (await self.reader.readexactly(1))[0] != FRAME_END:
                    raise ConnectorError("PROTOCOL_ERROR", "bad AMQP frame end")
                self.last_rx = time.monotonic()
                if ftype == FRAME_METHOD:
                    c, m = struct.unpack_from(">HH", payload)
                    if (c, m) == (60, 60):                           # Basic.Deliver
                        r = Reader(payload, 4)
                        ctag = r.shortstr()
                        tag, red = r.u64(), bool(r.u8())
                        exchange = r.shortstr()
                        body_for = Delivery(r.shortstr(), exchange, tag, red, consumer_tag=ctag)
                        size = 0
                    elif (c, m) == (60, 30):                         # Basic.Cancel from the broker (queue deleted)
                        self.close_reason = ConnectorError("CONN_CLOSED", f"{self.host}: the broker cancelled the consumer (queue deleted?)")
                        self.writer.close()
                    else:
                        await self.frames.put((ch, payload))
                elif ftype == FRAME_HEADER and body_for is not None:
                    r = Reader(payload, 4)
                    size = r.u64()
                    body_for.properties = parse_properties(r)
                    if size == 0:
                        self._deliver(body_for)
                        body_for = None
                elif ftype == FRAME_BODY and body_for is not None:
                    body_for.body += payload
                    if len(body_for.body) >= size:
                        self._deliver(body_for)
                        body_for = None
                hdr = await self.reader.readexactly(7)
        except (asyncio.IncompleteReadError, OSError, ConnectorError) as exc:
            if self.close_reason is None:
                self.close_reason = exc if isinstance(exc, ConnectorError) else ConnectorError("CONN_CLOSED", f"{self.host}: connection closed")
        finally:
            self.closed.set()
            await self.frames.put((0, None))

    def _deliver(self, d: Delivery) -> None:
        self.stats["messages"] += 1
        self.stats["bytes"] += len(d.body)
        try:
            self.on_message(d)
        finally:
            self.guard.check("ACKNOWLEDGE")
            self._send(method(1, 60, 80, struct.pack(">QB", d.delivery_tag, 0)))
            self.stats["acks"] += 1

    async def _heartbeat(self) -> None:
        try:
            while True:
                await asyncio.sleep(self.heartbeat_s / 2)
                self._send(frame(FRAME_HEARTBEAT, 0, b""))
                if time.monotonic() - self.last_rx > self.heartbeat_s * 2:
                    self.close_reason = ConnectorError("TIMEOUT", f"{self.host}: no heartbeat from the broker for {self.heartbeat_s * 2} s")
                    self.writer.close()
                    return
        except asyncio.CancelledError:
            pass

    async def close(self) -> None:
        if self.writer and not self.writer.is_closing():
            try:
                self._send(method(0, 10, 50, struct.pack(">H", 200) + shortstr("bye") + struct.pack(">HH", 0, 0)))
                self.writer.close()
            except OSError:
                pass
        for t in self.tasks:
            t.cancel()
        self.closed.set()
