"""AMQP 1.0 receiver (OASIS AMQP 1.0, ISO/IEC 19464), Opcare code: the type system, frames, SASL (PLAIN, ANONYMOUS,
EXTERNAL), open / begin / attach as a receiver, link credit, transfers (multi-frame), dispositions and idle time-out.

Works with Azure Event Hubs and Service Bus (SASL PLAIN with a shared access key name and key), RabbitMQ 4, Apache
ActiveMQ Artemis and Qpid. Only receiving links are ever attached; a sender link (the way to publish) does not exist here.
"""
from __future__ import annotations

import asyncio
import ssl
import struct
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable

from opcare_connector_sdk import ConnectorError

AMQP_HEADER, SASL_HEADER = b"AMQP\x00\x01\x00\x00", b"AMQP\x03\x01\x00\x00"


# ---------------------------------------------------------------- types
class Symbol(str):
    pass


class UInt(int):
    pass


class ULong(int):
    pass


class UByte(int):
    pass


class UShort(int):
    pass


class Timestamp(int):
    """Milliseconds since the Unix epoch."""


class Raw(bytes):
    """Pre-encoded bytes, inserted as they are (e.g. a symbol array)."""


@dataclass
class Described:
    descriptor: object
    value: object


def encode(v) -> bytes:
    if v is None:
        return b"\x40"
    if isinstance(v, Raw):
        return bytes(v)
    if isinstance(v, Described):
        return b"\x00" + encode(v.descriptor) + encode(v.value)
    if isinstance(v, bool):
        return b"\x41" if v else b"\x42"
    if isinstance(v, Timestamp):
        return b"\x83" + struct.pack(">q", v)
    if isinstance(v, UByte):
        return b"\x50" + bytes([v])
    if isinstance(v, UShort):
        return b"\x60" + struct.pack(">H", v)
    if isinstance(v, UInt):
        return b"\x43" if v == 0 else b"\x52" + bytes([v]) if v < 256 else b"\x70" + struct.pack(">I", v)
    if isinstance(v, ULong):
        return b"\x44" if v == 0 else b"\x53" + bytes([v]) if v < 256 else b"\x80" + struct.pack(">Q", v)
    if isinstance(v, int):
        return b"\x55" + struct.pack(">b", v) if -128 <= v < 128 else b"\x81" + struct.pack(">q", v)
    if isinstance(v, float):
        return b"\x82" + struct.pack(">d", v)
    if isinstance(v, uuid.UUID):
        return b"\x98" + v.bytes
    if isinstance(v, Symbol):
        b = v.encode("ascii")
        return (b"\xa3" + bytes([len(b)]) if len(b) < 256 else b"\xb3" + struct.pack(">I", len(b))) + b
    if isinstance(v, str):
        b = v.encode("utf-8")
        return (b"\xa1" + bytes([len(b)]) if len(b) < 256 else b"\xb1" + struct.pack(">I", len(b))) + b
    if isinstance(v, (bytes, bytearray)):
        return (b"\xa0" + bytes([len(v)]) if len(v) < 256 else b"\xb0" + struct.pack(">I", len(v))) + bytes(v)
    if isinstance(v, (list, tuple)):
        if not v:
            return b"\x45"
        body = b"".join(encode(x) for x in v)
        return b"\xc0" + bytes([len(body) + 1, len(v)]) + body if len(body) < 255 else \
            b"\xd0" + struct.pack(">II", len(body) + 4, len(v)) + body
    if isinstance(v, dict):
        body = b"".join(encode(k) + encode(x) for k, x in v.items())
        n = len(v) * 2
        return b"\xc1" + bytes([len(body) + 1, n]) + body if len(body) < 255 and n < 256 else \
            b"\xd1" + struct.pack(">II", len(body) + 4, n) + body
    raise TypeError(f"cannot encode {type(v).__name__} as AMQP")


def symbol_array(items: list[str]) -> bytes:
    """An array of symbols (used for mechanisms and capabilities); arrays carry one constructor for all elements."""
    body = b"".join(struct.pack(">I", len(s)) + s.encode() for s in items)
    return b"\xf0" + struct.pack(">II", len(body) + 5, len(items)) + b"\xb3" + body


_FIXED = {0x40: 0, 0x41: 0, 0x42: 0, 0x43: 0, 0x44: 0, 0x45: 0, 0x50: 1, 0x51: 1, 0x52: 1, 0x53: 1, 0x54: 1, 0x55: 1, 0x56: 1,
          0x60: 2, 0x61: 2, 0x70: 4, 0x71: 4, 0x72: 4, 0x73: 4, 0x74: 4, 0x80: 8, 0x81: 8, 0x82: 8, 0x83: 8, 0x84: 8, 0x94: 16, 0x98: 16}


def decode(b: bytes, i: int = 0):
    """-> (value, next index). Lists -> list, maps -> dict, described -> Described, symbols -> Symbol."""
    c = b[i]
    i += 1
    if c == 0x00:
        d, i = decode(b, i)
        v, i = decode(b, i)
        return Described(d, v), i
    return _value(c, b, i)


def _value(c: int, b: bytes, i: int):
    if c in _FIXED:
        n = _FIXED[c]
        raw = b[i:i + n]
        if len(raw) < n:
            raise ConnectorError("PROTOCOL_ERROR", "truncated AMQP value")
        i += n
        if c == 0x40:
            return None, i
        if c in (0x41, 0x42):
            return c == 0x41, i
        if c == 0x56:
            return raw[0] == 1, i
        if c in (0x43, 0x44):
            return 0, i
        if c == 0x45:
            return [], i
        if c in (0x50, 0x52, 0x53):
            return raw[0], i
        if c in (0x51, 0x54, 0x55):
            return struct.unpack(">b", raw)[0], i
        if c == 0x60:
            return struct.unpack(">H", raw)[0], i
        if c == 0x61:
            return struct.unpack(">h", raw)[0], i
        if c == 0x70:
            return struct.unpack(">I", raw)[0], i
        if c == 0x71:
            return struct.unpack(">i", raw)[0], i
        if c == 0x72:
            return struct.unpack(">f", raw)[0], i
        if c == 0x73:
            return chr(struct.unpack(">I", raw)[0]), i
        if c == 0x80:
            return struct.unpack(">Q", raw)[0], i
        if c == 0x81:
            return struct.unpack(">q", raw)[0], i
        if c == 0x82:
            return struct.unpack(">d", raw)[0], i
        if c == 0x83:
            return Timestamp(struct.unpack(">q", raw)[0]), i
        if c == 0x98:
            return uuid.UUID(bytes=raw), i
        return raw.hex(), i                                         # decimal32/64/128: kept as hex, rarely used
    if c in (0xa0, 0xa1, 0xa3, 0xb0, 0xb1, 0xb3):
        if c < 0xb0:
            n, i = b[i], i + 1
        else:
            n, i = struct.unpack_from(">I", b, i)[0], i + 4
        raw = b[i:i + n]
        i += n
        if c in (0xa0, 0xb0):
            return bytes(raw), i
        return (Symbol(raw.decode("ascii", "replace")) if c in (0xa3, 0xb3) else raw.decode("utf-8", "replace")), i
    if c in (0xc0, 0xc1, 0xd0, 0xd1):
        if c < 0xd0:
            size, count, i = b[i], b[i + 1], i + 2
            end = i + size - 1
        else:
            size, count = struct.unpack_from(">II", b, i)
            i += 8
            end = i + size - 4
        items = []
        for _ in range(count):
            v, i = decode(b, i)
            items.append(v)
        i = end
        if c in (0xc0, 0xd0):
            return items, i
        return {_key(items[k]): items[k + 1] for k in range(0, len(items) - 1, 2)}, i
    if c in (0xe0, 0xf0):
        if c == 0xe0:
            size, count, i = b[i], b[i + 1], i + 2
            end = i + size - 1
        else:
            size, count = struct.unpack_from(">II", b, i)
            i += 8
            end = i + size - 4
        ec = b[i]
        i += 1
        desc = None
        if ec == 0x00:
            desc, i = decode(b, i)
            ec, i = b[i], i + 1
        items = []
        for _ in range(count):
            v, i = _value(ec, b, i)
            items.append(Described(desc, v) if desc is not None else v)
        return items, end
    raise ConnectorError("PROTOCOL_ERROR", f"unknown AMQP constructor 0x{c:02x}")


def _key(k):
    return k if isinstance(k, (str, int, float, bool, bytes)) or k is None else str(k)


def plain(v):
    """A decoded value -> JSON-friendly Python (symbols to str, timestamps to ISO, binary to text or hex)."""
    if isinstance(v, Timestamp):
        return datetime.fromtimestamp(v / 1000, timezone.utc).isoformat().replace("+00:00", "Z")
    if isinstance(v, Described):
        return plain(v.value)
    if isinstance(v, bytes):
        try:
            return v.decode("utf-8")
        except UnicodeDecodeError:
            return v.hex()
    if isinstance(v, uuid.UUID):
        return str(v)
    if isinstance(v, list):
        return [plain(x) for x in v]
    if isinstance(v, dict):
        return {str(plain(k)): plain(x) for k, x in v.items()}
    if isinstance(v, Symbol):
        return str(v)
    return v


# ---------------------------------------------------------------- frames and performatives
OPEN, BEGIN, ATTACH, FLOW, TRANSFER, DISPOSITION, DETACH, END, CLOSE = range(0x10, 0x19)
ERROR = 0x1d
SASL_MECHANISMS, SASL_INIT, SASL_CHALLENGE, SASL_RESPONSE, SASL_OUTCOME = 0x40, 0x41, 0x42, 0x43, 0x44
SOURCE, TARGET, ACCEPTED = 0x28, 0x29, 0x24
SECTIONS = {0x70: "header", 0x71: "delivery_annotations", 0x72: "message_annotations", 0x73: "properties",
            0x74: "application_properties", 0x75: "data", 0x76: "amqp_sequence", 0x77: "amqp_value", 0x78: "footer"}
PROPERTY_NAMES = ["message_id", "user_id", "to", "subject", "reply_to", "correlation_id", "content_type", "content_encoding",
                  "absolute_expiry_time", "creation_time", "group_id", "group_sequence", "reply_to_group_id"]
SASL_OUTCOMES = {1: "authentication failed (user name or key)", 2: "system error", 3: "permanent system error", 4: "temporary system error"}


def perf(code: int, fields: list) -> bytes:
    while fields and fields[-1] is None:                            # trailing nulls may be left out
        fields = fields[:-1]
    return encode(Described(ULong(code), fields))


def frame(body: bytes, channel: int = 0, sasl: bool = False, payload: bytes = b"") -> bytes:
    return struct.pack(">IBBH", 8 + len(body) + len(payload), 2, 1 if sasl else 0, channel) + body + payload


def error_text(err) -> str:
    if isinstance(err, Described) and isinstance(err.value, list) and err.value:
        cond = str(err.value[0])
        desc = err.value[1] if len(err.value) > 1 and err.value[1] else ""
        return f"{cond}{': ' + desc if desc else ''}"
    return "closed by the peer"


def error_code(err) -> str:
    cond = str(err.value[0]) if isinstance(err, Described) and isinstance(err.value, list) and err.value else ""
    if cond in ("amqp:unauthorized-access", "com.microsoft:auth-failed"):
        return "AUTH_FAILED"
    if cond in ("amqp:not-found", "com.microsoft:entity-not-found", "amqp:invalid-field"):
        return "ADDR_INVALID"
    if cond in ("amqp:resource-locked", "amqp:not-allowed", "com.microsoft:argument-out-of-range"):
        return "OP_FORBIDDEN"
    if cond in ("amqp:resource-limit-exceeded", "com.microsoft:server-busy"):
        return "DEVICE_BUSY"
    return "CONN_CLOSED"


@dataclass
class Message:
    address: str
    sections: dict = field(default_factory=dict)

    @property
    def body(self) -> bytes | object:
        """Data sections joined into bytes; an amqp-value as it is (str, number, map …)."""
        if "data" in self.sections:
            return self.sections["data"]
        if "amqp_value" in self.sections:
            return self.sections["amqp_value"]
        return self.sections.get("amqp_sequence")

    @property
    def properties(self) -> dict:
        p = self.sections.get("properties") or []
        return {n: plain(v) for n, v in zip(PROPERTY_NAMES, p) if v is not None}

    @property
    def application_properties(self) -> dict:
        return plain(self.sections.get("application_properties") or {})

    @property
    def annotations(self) -> dict:
        return plain(self.sections.get("message_annotations") or {})


def parse_message(payload: bytes, address: str) -> Message:
    m, i = Message(address), 0
    data = b""
    while i < len(payload):
        v, i = decode(payload, i)
        if not isinstance(v, Described):
            raise ConnectorError("PROTOCOL_ERROR", "AMQP message section without a descriptor")
        d = v.descriptor
        name = SECTIONS.get(d) if isinstance(d, int) else str(d).split(":")[-1].replace("-", "_")
        if name == "data":
            data += v.value
            m.sections["data"] = data
        elif name:
            m.sections[name] = v.value
    return m


@dataclass
class Link:
    handle: int
    address: str
    filter: str | None
    copy: bool
    credit: int
    delivery_count: int = 0
    received: int = 0
    attached: asyncio.Future | None = None


# ---------------------------------------------------------------- client
class Amqp10Client:
    def __init__(self, guard, host: str, port: int, *, tls: ssl.SSLContext | None, auth: str, username: str | None,
                 password: str | None, vhost: str | None = None, idle_timeout_s: int = 60, credit: int = 200,
                 name: str = "opcare-daq", timeout_s: float = 10.0):
        self.guard, self.host, self.port, self.tls = guard, host, port, tls
        self.auth, self.username, self.password = auth, username, password
        self.hostname = vhost or host
        self.idle_timeout_s, self.credit, self.name, self.timeout_s = idle_timeout_s, credit, name, timeout_s
        self.reader = self.writer = None
        self.frames: asyncio.Queue = asyncio.Queue()
        self.closed = asyncio.Event()
        self.close_reason: ConnectorError | None = None
        self.links: dict[int, Link] = {}
        self.remote_open: dict = {}
        self.remote_idle_ms = 0
        self.next_incoming_id = 0
        self.max_frame = 65536
        self.on_message: Callable[[Message], None] = lambda m: None
        self.last_rx = time.monotonic()
        self.tasks: list[asyncio.Task] = []
        self.stats = {"messages": 0, "accepted": 0, "bytes": 0}
        self._partial: dict[int, tuple[int, bool, bytes]] = {}

    async def connect(self) -> dict:
        self.guard.check("CONNECT")
        try:
            self.reader, self.writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port, ssl=self.tls, server_hostname=self.host if self.tls else None), self.timeout_s)
        except ssl.SSLError as exc:
            raise ConnectorError("TLS_FAILED", f"{self.host}:{self.port}: {exc}") from None
        except (OSError, asyncio.TimeoutError) as exc:
            raise ConnectorError("CONN_TIMEOUT" if isinstance(exc, asyncio.TimeoutError) else "CONN_REFUSED",
                                 f"{self.host}:{self.port}: {exc or 'no answer'}") from None
        await self._sasl()
        self.writer.write(AMQP_HEADER)
        hdr = await self._read_exact(8)
        if hdr != AMQP_HEADER:
            raise ConnectorError("PROTOCOL_ERROR", f"{self.host}: the peer answered {hdr!r}, not AMQP 1.0")
        self.tasks.append(asyncio.get_running_loop().create_task(self._read_loop()))
        self._send(perf(OPEN, [self.name, self.hostname, UInt(self.max_frame), UShort(0), UInt(self.idle_timeout_s * 1000)]))
        op = await self._expect(OPEN)
        f = op + [None] * 10
        self.remote_open = {"container_id": f[0], "max_frame_size": f[2], "idle_time_out_ms": f[4],
                            "offered_capabilities": plain(f[7]), "properties": plain(f[9])}
        self.max_frame = min(self.max_frame, f[2] or 4294967295)
        self.remote_idle_ms = f[4] or 0
        self._send(perf(BEGIN, [None, UInt(0), UInt(2147483647), UInt(2147483647), UInt(1023)]))
        bg = await self._expect(BEGIN)
        self.next_incoming_id = bg[1] if len(bg) > 1 and bg[1] is not None else 0
        self.tasks.append(asyncio.get_running_loop().create_task(self._keepalive()))
        return {"container": f[0], "product": (plain(f[9]) or {}).get("product") if isinstance(f[9], dict) else None,
                "max_frame_size": self.max_frame}

    async def _sasl(self) -> None:
        if self.auth == "none":
            return
        self.writer.write(SASL_HEADER)
        hdr = await self._read_exact(8)
        if hdr != SASL_HEADER:
            raise ConnectorError("PROTOCOL_ERROR", f"{self.host}: the peer does not speak AMQP 1.0 SASL (answered {hdr!r})")
        mechs_frame = await self._read_frame()
        mechs = mechs_frame[0]
        offered = [str(x) for x in (mechs[0] if isinstance(mechs[0], list) else [mechs[0]])] if mechs else []
        mech = {"plain": "PLAIN", "anonymous": "ANONYMOUS", "external": "EXTERNAL"}[self.auth]
        if mech not in offered:
            raise ConnectorError("AUTH_FAILED", f"the broker does not offer SASL {mech} (it offers {', '.join(offered)})")
        resp = f"\0{self.username or ''}\0{self.password or ''}".encode() if mech == "PLAIN" else b""
        self.writer.write(frame(perf(SASL_INIT, [Symbol(mech), resp, self.host]), sasl=True))
        outcome = await self._read_frame()
        code = outcome[0][0] if outcome[0] else 0
        if code != 0:
            raise ConnectorError("AUTH_FAILED", f"{self.host}: SASL {SASL_OUTCOMES.get(code, code)}")

    async def _read_exact(self, n: int) -> bytes:
        try:
            return await asyncio.wait_for(self.reader.readexactly(n), self.timeout_s)
        except asyncio.TimeoutError:
            raise ConnectorError("TIMEOUT", f"{self.host}: no AMQP answer") from None
        except (asyncio.IncompleteReadError, OSError):
            raise ConnectorError("CONN_CLOSED", f"{self.host}: the peer closed the connection during the handshake") from None

    async def _read_frame(self) -> tuple:
        size, doff, _t, ch = struct.unpack(">IBBH", await self._read_exact(8))
        rest = await self._read_exact(size - 8)
        body = rest[doff * 4 - 8:]
        if not body:
            return None, ch, b""
        v, i = decode(body)
        return (v.value if isinstance(v, Described) else v), ch, body[i:]

    async def attach(self, address: str, selector: str | None = None, copy: bool = False) -> Link:
        """A receiving link on `address`. `selector` is a JMS / Event Hubs selector filter; copy browses (non-destructive)."""
        self.guard.check("CONSUME")
        handle = len(self.links)
        link = Link(handle, address, selector, copy, self.credit, attached=asyncio.get_running_loop().create_future())
        self.links[handle] = link
        filt = {Symbol("apache.org:selector-filter:string"):
                Described(Symbol("apache.org:selector-filter:string"), selector)} if selector else None
        source = Described(ULong(SOURCE), [address, UInt(0), Symbol("link-detach"), UInt(0), False, None,
                                           Symbol("copy") if copy else None, filt])
        target = Described(ULong(TARGET), [f"{self.name}-{handle}"])
        self._send(perf(ATTACH, [f"{self.name}-{address}-{handle}", UInt(handle), True, UByte(2), UByte(0), source, target]))
        try:
            await asyncio.wait_for(asyncio.shield(link.attached), self.timeout_s)
        except asyncio.TimeoutError:
            raise ConnectorError("TIMEOUT", f"{self.host}: no answer to the attach of '{address}'") from None
        self._flow(link)
        return link

    def _flow(self, link: Link) -> None:
        self._send(perf(FLOW, [UInt(self.next_incoming_id), UInt(2147483647), UInt(0), UInt(2147483647), UInt(link.handle),
                               UInt(link.delivery_count), UInt(link.credit)]))

    # ---------------------------------------------------------------- loop
    def _send(self, body: bytes, channel: int = 0) -> None:
        if self.writer and not self.writer.is_closing():
            self.writer.write(frame(body, channel))

    async def _expect(self, code: int) -> list:
        while True:
            try:
                got, fields = await asyncio.wait_for(self.frames.get(), self.timeout_s)
            except asyncio.TimeoutError:
                raise ConnectorError("TIMEOUT", f"{self.host}: no AMQP answer (performative 0x{code:02x})") from None
            if got is None:
                raise self.close_reason or ConnectorError("CONN_CLOSED", f"{self.host}: connection closed")
            if got == code:
                return fields

    async def _read_loop(self) -> None:
        try:
            while True:
                size, doff, _t, ch = struct.unpack(">IBBH", await self.reader.readexactly(8))
                rest = await self.reader.readexactly(size - 8)
                self.last_rx = time.monotonic()
                body = rest[doff * 4 - 8:]
                if not body:
                    continue                                          # empty frame: the peer's heartbeat
                v, i = decode(body)
                if not isinstance(v, Described):
                    continue
                code, fields = v.descriptor, v.value or []
                if code == TRANSFER:
                    self._transfer(fields, body[i:])
                elif code == ATTACH:
                    self._attached(fields)
                elif code == DETACH:
                    self._detached(fields)
                elif code in (CLOSE, END):
                    err = fields[0] if fields else None
                    self.close_reason = ConnectorError(error_code(err) if err else "CONN_CLOSED",
                                                       f"{self.host}: {error_text(err) if err else 'the broker closed the connection'}")
                    if code == CLOSE:
                        self._send(perf(CLOSE, []))
                    self.writer.close()
                    break
                elif code != FLOW and code != DISPOSITION:
                    await self.frames.put((code, fields))
        except (asyncio.IncompleteReadError, OSError):
            if self.close_reason is None:
                self.close_reason = ConnectorError("CONN_CLOSED", f"{self.host}: connection closed")
        except ConnectorError as exc:
            self.close_reason = self.close_reason or exc
        finally:
            self.closed.set()
            for link in self.links.values():
                if link.attached and not link.attached.done():
                    link.attached.set_exception(self.close_reason or ConnectorError("CONN_CLOSED", "connection closed"))
                    link.attached.exception()
            await self.frames.put((None, None))

    def _attached(self, f: list) -> None:
        f = f + [None] * 12
        link = self.links.get(f[1])
        if link is None or link.attached.done():
            return
        if f[5] is None:                                              # no source: the broker refused; a detach follows
            return
        link.delivery_count = f[9] or 0
        link.attached.set_result(True)

    def _detached(self, f: list) -> None:
        f = f + [None] * 3
        link = self.links.get(f[0])
        err = f[2]
        exc = ConnectorError(error_code(err) if err else "CONN_CLOSED",
                             f"{self.host}: link '{link.address if link else f[0]}' detached: {error_text(err) if err else 'by the broker'}")
        if link and not link.attached.done():
            link.attached.set_exception(exc)
            link.attached.exception()
            return
        self.close_reason = exc                                       # a working link was taken away: reconnect
        self.writer.close()

    def _transfer(self, f: list, payload: bytes) -> None:
        f = f + [None] * 11
        handle, delivery_id, settled, more = f[0], f[1], bool(f[4]), bool(f[5])
        self.next_incoming_id += 1
        if f[9]:                                                      # aborted
            self._partial.pop(handle, None)
            return
        if handle in self._partial:
            did, s, buf = self._partial[handle]
            delivery_id, settled, payload = did, s or settled, buf + payload
        if more:
            self._partial[handle] = (delivery_id, settled, payload)
            return
        self._partial.pop(handle, None)
        link = self.links.get(handle)
        if link is None:
            return
        link.delivery_count += 1
        link.received += 1
        self.stats["messages"] += 1
        self.stats["bytes"] += len(payload)
        try:
            self.on_message(parse_message(payload, link.address))
        finally:
            if not settled:
                self.guard.check("ACKNOWLEDGE")
                self._send(perf(DISPOSITION, [True, UInt(delivery_id), None, True, Described(ULong(ACCEPTED), [])]))
                self.stats["accepted"] += 1
            if link.received % max(1, link.credit // 2) == 0:     # top the credit up again
                self._flow(link)

    async def _keepalive(self) -> None:
        try:
            while True:
                period = (self.remote_idle_ms / 2000) if self.remote_idle_ms else 30
                await asyncio.sleep(max(0.5, period))
                if self.writer.is_closing():
                    return
                self.writer.write(struct.pack(">IBBH", 8, 2, 0, 0))
                if self.idle_timeout_s and time.monotonic() - self.last_rx > self.idle_timeout_s * 2:
                    self.close_reason = ConnectorError("TIMEOUT", f"{self.host}: nothing from the broker for {self.idle_timeout_s * 2} s")
                    self.writer.close()
                    return
        except asyncio.CancelledError:
            pass

    async def close(self) -> None:
        if self.writer and not self.writer.is_closing():
            try:
                self._send(perf(CLOSE, []))
                self.writer.close()
            except OSError:
                pass
        for t in self.tasks:
            t.cancel()
        self.closed.set()
