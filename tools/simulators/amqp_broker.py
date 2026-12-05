"""A small AMQP broker for tests and the demo: 0-9-1 (RabbitMQ style: exchanges, topic / direct / fanout / headers
routing, queues, acks) and 1.0 (SASL PLAIN, receiver links on queue addresses, credit, dispositions), sharing one set of
queues. Not a real broker: one process, in memory, no persistence.

    b = AmqpBroker(users={"daq": "secret"}); await b.start()   # b.port (0-9-1), b.port10 (1.0)
    b.declare_exchange("telemetry", "topic"); b.declare_queue("meters")
    b.publish("telemetry", "site1.pump.temp", b'{"v": 21.5}')     # or b.enqueue("meters", body)
"""
from __future__ import annotations

import asyncio
import os
import struct
import sys
import time
from collections import deque
from dataclasses import dataclass, field

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "connectors", "amqp"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "connectors", "sdk-python"))

from amqp_connector import amqp091 as A  # noqa: E402
from amqp_connector import amqp10 as T  # noqa: E402


def topic_match(pattern: str, key: str) -> bool:
    p, k = pattern.split("."), key.split(".")

    def m(i: int, j: int) -> bool:
        if i == len(p):
            return j == len(k)
        if p[i] == "#":
            return any(m(i + 1, x) for x in range(j, len(k) + 1))
        return j < len(k) and (p[i] == "*" or p[i] == k[j]) and m(i + 1, j + 1)
    return m(0, 0)


@dataclass
class Msg:
    exchange: str
    routing_key: str
    body: bytes
    properties: dict = field(default_factory=dict)
    redelivered: bool = False


@dataclass
class Queue:
    name: str
    exclusive_owner: object = None
    auto_delete: bool = False
    messages: deque = field(default_factory=deque)
    consumers: list = field(default_factory=list)       # callables(msg) -> bool (taken)


class AmqpBroker:
    def __init__(self, users: dict[str, str] | None = None, vhosts=("/",), host: str = "127.0.0.1"):
        self.users = users if users is not None else {"guest": "guest"}
        self.vhosts, self.host = set(vhosts), host
        self.exchanges: dict[str, str] = {"": "direct", "amq.topic": "topic", "amq.fanout": "fanout", "amq.headers": "headers"}
        self.bindings: list[tuple[str, str, str, dict]] = []       # (exchange, queue, key, headers)
        self.queues: dict[str, Queue] = {}
        self.methods: list[tuple[int, int]] = []                   # every 0-9-1 method a client sent
        self.performatives: list[int] = []                         # every 1.0 performative a client sent
        self.acks = 0
        self.dispositions = 0
        self.connections: set = set()
        self.server = self.server10 = None
        self.port = self.port10 = 0
        self.mechanisms = ["PLAIN", "AMQPLAIN"]
        self.n = 0

    async def start(self, port: int = 0, port10: int = 0, ssl=None) -> None:
        """ssl: an ssl.SSLContext to serve amqps (both protocols) instead of plain TCP."""
        self.server = await asyncio.start_server(self._c091, self.host, port, ssl=ssl)
        self.server10 = await asyncio.start_server(self._c10, self.host, port10, ssl=ssl)
        self.port = self.server.sockets[0].getsockname()[1]
        self.port10 = self.server10.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        self.drop()
        for s in (self.server, self.server10):
            if s:
                s.close()

    def drop(self) -> None:
        """Close every client connection (a broker restart, as the clients see it)."""
        for w in list(self.connections):
            w.close()
        self.connections.clear()

    # ---------------------------------------------------------------- routing
    def declare_exchange(self, name: str, kind: str = "topic") -> None:
        self.exchanges[name] = kind

    def declare_queue(self, name: str) -> Queue:
        return self.queues.setdefault(name, Queue(name))

    def bind(self, queue: str, exchange: str, key: str = "#", headers: dict | None = None) -> None:
        self.bindings.append((exchange, queue, key, headers or {}))

    def publish(self, exchange: str, routing_key: str, body: bytes | str, properties: dict | None = None) -> int:
        body = body.encode() if isinstance(body, str) else body
        kind, n = self.exchanges.get(exchange), 0
        targets = []
        if exchange == "":
            targets = [routing_key] if routing_key in self.queues else []
        for ex, q, key, hdrs in self.bindings:
            if ex != exchange:
                continue
            hit = kind == "fanout" or (kind == "direct" and key == routing_key) or (kind == "topic" and topic_match(key, routing_key)) or \
                (kind == "headers" and _headers_match(hdrs, (properties or {}).get("headers") or {}))
            if hit and q not in targets:
                targets.append(q)
        for q in targets:
            self.enqueue(q, body, properties, exchange, routing_key)
            n += 1
        return n

    def enqueue(self, queue: str, body: bytes | str, properties: dict | None = None, exchange: str = "", routing_key: str = "") -> None:
        body = body.encode() if isinstance(body, str) else body
        q = self.queues[queue]
        q.messages.append(Msg(exchange, routing_key or queue, body, dict(properties or {})))
        while len(q.messages) > 10000:                          # like a max-length policy: drop the oldest
            q.messages.popleft()
        self._pump(q)

    def _pump(self, q: Queue) -> None:
        """Hand queued messages to the consumers in turn, while any of them takes one."""
        progress = True
        while q.messages and progress:
            progress = False
            for c in list(q.consumers):
                if q.messages and c(q.messages[0]):
                    q.messages.popleft()
                    progress = True

    # ---------------------------------------------------------------- 0-9-1
    async def _c091(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections.add(writer)
        own_queues: list[str] = []
        unacked: dict[int, tuple[Queue, Msg]] = {}
        consumers: list[tuple[Queue, object]] = []
        prefetch = [0]
        tag = [0]
        try:
            if await reader.readexactly(8) != A.PROTOCOL_HEADER:
                writer.write(A.PROTOCOL_HEADER)
                return
            props = {"product": "Opcare AMQP simulator", "version": "1.0", "capabilities": {"publisher_confirms": True, "consumer_cancel_notify": True}}
            writer.write(A.method(0, 10, 10, b"\x00\x09" + A.table(props) + A.longstr(" ".join(self.mechanisms)) + A.longstr("en_US")))

            async def read_method():
                while True:
                    ftype, ch, ln = struct.unpack(">BHI", await reader.readexactly(7))
                    payload = await reader.readexactly(ln)
                    await reader.readexactly(1)
                    if ftype == A.FRAME_METHOD:
                        c, m = struct.unpack_from(">HH", payload)
                        self.methods.append((c, m))
                        return ch, c, m, A.Reader(payload, 4)
                    if ftype in (A.FRAME_HEADER, A.FRAME_BODY):
                        return ch, ftype, None, payload

            ch, c, m, r = await read_method()
            r.table()
            mech = r.shortstr()
            resp = r.longstr()
            if mech == "PLAIN":
                _, user, pw = resp.split(b"\0")
                user, pw = user.decode(), pw.decode()
            elif mech == "AMQPLAIN":
                t = A.Reader(struct.pack(">I", len(resp)) + resp).table()
                user, pw = t.get("LOGIN", ""), t.get("PASSWORD", "")
            else:
                user = pw = None
            if self.users and self.users.get(user) != pw:
                writer.write(A.method(0, 10, 50, struct.pack(">H", 403) + A.shortstr("ACCESS_REFUSED - Login was refused using authentication mechanism " + mech)
                                      + struct.pack(">HH", 0, 0)))
                await writer.drain()
                return
            writer.write(A.method(0, 10, 30, struct.pack(">HIH", 2047, 131072, 60)))
            pending_pub = None
            while True:
                ch, c, m, r = await read_method()
                if m is None:                                     # content of a Basic.Publish
                    if c == A.FRAME_HEADER:
                        rr = A.Reader(r, 4)
                        size = rr.u64()
                        pending_pub["props"] = A.parse_properties(rr)
                        pending_pub["size"] = size
                    else:
                        pending_pub["body"] += r
                    if pending_pub.get("size") is not None and len(pending_pub["body"]) >= pending_pub["size"]:
                        self.publish(pending_pub["exchange"], pending_pub["key"], pending_pub["body"], pending_pub["props"])
                        pending_pub = None
                    continue
                if (c, m) == (10, 31):
                    continue
                if (c, m) == (10, 40):
                    vhost = r.shortstr()
                    if vhost not in self.vhosts:
                        writer.write(A.method(0, 10, 50, struct.pack(">H", 530) + A.shortstr(f"NOT_ALLOWED - vhost {vhost} not found") + struct.pack(">HH", 10, 40)))
                        await writer.drain()
                        return
                    writer.write(A.method(0, 10, 41, A.shortstr("")))
                elif (c, m) == (10, 50):
                    writer.write(A.method(0, 10, 51))
                    return
                elif (c, m) == (20, 10):
                    writer.write(A.method(ch, 20, 11, A.longstr("")))
                elif (c, m) == (20, 40):
                    writer.write(A.method(ch, 20, 41))
                elif (c, m) == (60, 10):
                    r.u32()
                    prefetch[0] = r.u16()
                    writer.write(A.method(ch, 60, 11))
                elif (c, m) == (40, 10):                          # Exchange.Declare (pika tests use it)
                    r.u16()
                    name, kind = r.shortstr(), r.shortstr()
                    self.exchanges.setdefault(name, kind)
                    writer.write(A.method(ch, 40, 11))
                elif (c, m) == (50, 10):
                    r.u16()
                    name, bits = r.shortstr(), r.u8()
                    passive, exclusive, auto = bits & 1, bits & 4, bits & 8
                    if passive:
                        if name not in self.queues:
                            writer.write(A.method(ch, 20, 40, struct.pack(">H", 404) + A.shortstr(f"NOT_FOUND - no queue '{name}' in vhost '/'")
                                                  + struct.pack(">HH", 50, 10)))
                            continue
                    else:
                        if not name:
                            self.n += 1
                            name = f"amq.gen-{self.n:06d}"
                        q = self.declare_queue(name)
                        if exclusive:
                            q.exclusive_owner = writer
                            own_queues.append(name)
                        q.auto_delete = bool(auto)
                    q = self.queues[name]
                    writer.write(A.method(ch, 50, 11, A.shortstr(name) + struct.pack(">II", len(q.messages), len(q.consumers))))
                elif (c, m) == (50, 20):
                    r.u16()
                    qn, ex, key = r.shortstr(), r.shortstr(), r.shortstr()
                    r.u8()
                    args = r.table()
                    if ex not in self.exchanges:
                        writer.write(A.method(ch, 20, 40, struct.pack(">H", 404) + A.shortstr(f"NOT_FOUND - no exchange '{ex}' in vhost '/'")
                                              + struct.pack(">HH", 50, 20)))
                        continue
                    self.bind(qn, ex, key, args)
                    writer.write(A.method(ch, 50, 21))
                elif (c, m) == (60, 20):
                    r.u16()
                    qn, ctag = r.shortstr(), r.shortstr()
                    bits = r.u8()
                    no_ack = bool(bits & 2)
                    q = self.queues[qn]
                    if q.exclusive_owner not in (None, writer):
                        writer.write(A.method(ch, 20, 40, struct.pack(">H", 405) + A.shortstr("RESOURCE_LOCKED") + struct.pack(">HH", 60, 20)))
                        continue
                    ctag = ctag or f"amq.ctag-{id(writer)}"
                    ch_ = ch

                    def consumer(msg: Msg, ch_=ch_, ctag=ctag, q=q, no_ack=no_ack) -> bool:
                        if writer.is_closing() or (prefetch[0] and not no_ack and len(unacked) >= prefetch[0]):
                            return False
                        tag[0] += 1
                        if not no_ack:
                            unacked[tag[0]] = (q, msg)
                        writer.write(A.method(ch_, 60, 60, A.shortstr(ctag) + struct.pack(">QB", tag[0], 1 if msg.redelivered else 0)
                                              + A.shortstr(msg.exchange) + A.shortstr(msg.routing_key)))
                        writer.write(A.frame(A.FRAME_HEADER, ch_, struct.pack(">HHQ", 60, 0, len(msg.body)) + _props(msg.properties)))
                        for i in range(0, len(msg.body), 4096):
                            writer.write(A.frame(A.FRAME_BODY, ch_, msg.body[i:i + 4096]))
                        return True
                    q.consumers.append(consumer)
                    consumers.append((q, consumer))
                    writer.write(A.method(ch, 60, 21, A.shortstr(ctag)))
                    self._pump(q)
                elif (c, m) == (60, 80):
                    dtag, multiple = r.u64(), r.u8() & 1
                    for t in [t for t in unacked if t == dtag or (multiple and t <= dtag)]:
                        unacked.pop(t)
                        self.acks += 1
                    for q, _ in consumers:
                        self._pump(q)
                elif (c, m) == (60, 40):                          # Basic.Publish (pika uses it to feed the tests)
                    r.u16()
                    pending_pub = {"exchange": r.shortstr(), "key": r.shortstr(), "body": b"", "size": None}
                elif (c, m) == (60, 30):                          # Basic.Cancel
                    writer.write(A.method(ch, 60, 31, A.shortstr(r.shortstr())))
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            pass
        finally:
            for q, cons in consumers:
                if cons in q.consumers:
                    q.consumers.remove(cons)
            for _t, (q, msg) in sorted(unacked.items()):          # unacked go back, flagged as redelivered
                msg.redelivered = True
                q.messages.appendleft(msg)
            for name in own_queues:
                self.queues.pop(name, None)
                self.bindings = [b for b in self.bindings if b[1] != name]
            self.connections.discard(writer)
            writer.close()

    # ---------------------------------------------------------------- 1.0
    async def _c10(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections.add(writer)
        links: dict[int, dict] = {}
        out_id = [0]
        try:
            hdr = await reader.readexactly(8)
            if hdr == T.SASL_HEADER:
                writer.write(T.SASL_HEADER)
                writer.write(T.frame(T.perf(T.SASL_MECHANISMS, [T.Raw(T.symbol_array(["PLAIN", "ANONYMOUS"]))]), sasl=True))
                fields, _ = await _frame10(reader, self.performatives)
                mech, resp = str(fields[0]), fields[1] or b""
                ok = mech == "ANONYMOUS" and not self.users
                if mech == "PLAIN":
                    _, user, pw = resp.split(b"\0")
                    ok = self.users.get(user.decode()) == pw.decode()
                writer.write(T.frame(T.perf(T.SASL_OUTCOME, [T.UByte(0 if ok else 1)]), sasl=True))
                if not ok:
                    await writer.drain()
                    return
                hdr = await reader.readexactly(8)
            if hdr != T.AMQP_HEADER:
                writer.write(T.AMQP_HEADER)
                return
            writer.write(T.AMQP_HEADER)
            while True:
                (code, fields), payload = await _frame10(reader, self.performatives, with_code=True)
                if code is None:
                    continue
                if code == T.OPEN:
                    writer.write(T.frame(T.perf(T.OPEN, ["opcare-amqp-sim", None, T.UInt(65536), T.UShort(0), T.UInt(60000), None, None,
                                                         None, None, {T.Symbol("product"): "Opcare AMQP simulator"}])))
                elif code == T.BEGIN:
                    writer.write(T.frame(T.perf(T.BEGIN, [T.UShort(0), T.UInt(0), T.UInt(2147483647), T.UInt(2147483647), T.UInt(1023)])))
                elif code == T.ATTACH:
                    f = fields + [None] * 10
                    name, handle, role, source = f[0], f[1], f[2], f[5]
                    addr = source.value[0] if isinstance(source, T.Described) and source.value else None
                    qn = (addr or "").removeprefix("/queues/")
                    if not role or qn not in self.queues:
                        writer.write(T.frame(T.perf(T.ATTACH, [name, T.UInt(handle), False, T.UByte(2), T.UByte(0), None, None])))
                        cond = "amqp:not-allowed" if not role else "amqp:not-found"
                        text = "only receiving links" if not role else f"no queue '{qn}'"
                        writer.write(T.frame(T.perf(T.DETACH, [T.UInt(handle), True, T.Described(T.ULong(T.ERROR), [T.Symbol(cond), text])])))
                    else:
                        filt = source.value[7] if len(source.value) > 7 else None
                        link = {"queue": self.queues[qn], "credit": 0, "handle": handle, "filter": filt, "delivery_count": 0, "unsettled": {}}
                        links[handle] = link
                        writer.write(T.frame(T.perf(T.ATTACH, [name, T.UInt(handle), False, T.UByte(2), T.UByte(0), source, f[6], None, None,
                                                               T.UInt(0)])))

                        def consumer(msg: Msg, link=link) -> bool:
                            if writer.is_closing() or link["credit"] <= 0:
                                return False
                            link["credit"] -= 1
                            link["delivery_count"] += 1
                            did = out_id[0]
                            out_id[0] += 1
                            link["unsettled"][did] = msg
                            body = _message10(msg)
                            maxp = 1000                                  # several frames per message: tests the reassembly
                            for k in range(0, max(1, len(body)), maxp):
                                part, more = body[k:k + maxp], k + maxp < len(body)
                                head = [T.UInt(link["handle"]), T.UInt(did), struct.pack(">I", did), T.UInt(0), False, more] if k == 0 \
                                    else [T.UInt(link["handle"]), None, None, None, None, more]
                                writer.write(T.frame(T.perf(T.TRANSFER, head), payload=part))
                            return True
                        link["consumer"] = consumer
                        self.queues[qn].consumers.append(consumer)
                elif code == T.FLOW:
                    f = fields + [None] * 8
                    link = links.get(f[4])
                    if link is not None:
                        link["credit"] = (f[5] or 0) + (f[6] or 0) - link["delivery_count"]
                        self._pump(link["queue"])
                elif code == T.DISPOSITION:
                    f = fields + [None] * 5
                    first, last = f[1], f[2] if f[2] is not None else f[1]
                    for link in links.values():
                        for did in range(first, last + 1):
                            if link["unsettled"].pop(did, None) is not None:
                                self.dispositions += 1
                elif code == T.DETACH:
                    link = links.pop(fields[0], None)
                    if link:
                        link["queue"].consumers.remove(link["consumer"])
                    writer.write(T.frame(T.perf(T.DETACH, [T.UInt(fields[0]), True])))
                elif code == T.END:
                    writer.write(T.frame(T.perf(T.END, [])))
                elif code == T.CLOSE:
                    writer.write(T.frame(T.perf(T.CLOSE, [])))
                    await writer.drain()
                    return
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            pass
        finally:
            for link in links.values():
                q = link["queue"]
                if link["consumer"] in q.consumers:
                    q.consumers.remove(link["consumer"])
                for msg in reversed(list(link["unsettled"].values())):
                    msg.redelivered = True
                    q.messages.appendleft(msg)
            self.connections.discard(writer)
            writer.close()


async def _frame10(reader, log: list, with_code: bool = False):
    size, doff, _t, _ch = struct.unpack(">IBBH", await reader.readexactly(8))
    rest = await reader.readexactly(size - 8)
    body = rest[doff * 4 - 8:]
    if not body:
        return ((None, None), b"") if with_code else (None, b"")
    v, i = T.decode(body)
    log.append(v.descriptor)
    if with_code:
        return (v.descriptor, v.value or []), body[i:]
    return v.value or [], body[i:]


def _headers_match(binding: dict, headers: dict) -> bool:
    mode = binding.get("x-match", "all")
    pairs = [(k, v) for k, v in binding.items() if not k.startswith("x-")]
    hits = [headers.get(k) == v for k, v in pairs]
    return all(hits) if mode == "all" else any(hits)


def _props(p: dict) -> bytes:
    flags, out = 0, b""
    for k, name in enumerate(A.PROPS):
        if name not in p:
            continue
        flags |= 1 << (15 - k)
        v = p[name]
        if name == "headers":
            out += A.table(v)
        elif name in ("delivery_mode", "priority"):
            out += bytes([v])
        elif name == "timestamp":
            out += struct.pack(">Q", v)
        else:
            out += A.shortstr(v)
    return struct.pack(">H", flags) + out


def _message10(msg: Msg) -> bytes:
    p = msg.properties
    props = [p.get("message_id"), None, None, p.get("subject") or msg.routing_key, None, None,
             T.Symbol(p["content_type"]) if p.get("content_type") else None, None, None,
             T.Timestamp(p["creation_time"]) if p.get("creation_time") else None]
    out = T.encode(T.Described(T.ULong(0x70), [msg.redelivered]))
    if p.get("annotations"):
        out += T.encode(T.Described(T.ULong(0x72), {T.Symbol(k): v for k, v in p["annotations"].items()}))
    out += T.encode(T.Described(T.ULong(0x73), props))
    if p.get("headers"):
        out += T.encode(T.Described(T.ULong(0x74), dict(p["headers"])))
    if p.get("amqp_value") is not None:
        out += T.encode(T.Described(T.ULong(0x77), p["amqp_value"]))
    else:
        out += T.encode(T.Described(T.ULong(0x75), msg.body))
    return out


async def _main() -> None:
    import json
    import random
    b = AmqpBroker(users={"daq": "daq-secret"})
    await b.start(int(os.environ.get("AMQP_PORT", 5672)), int(os.environ.get("AMQP10_PORT", 5673)))
    b.declare_exchange("telemetry", "topic")
    b.declare_queue("meters")
    print(f"AMQP 0-9-1 on {b.port}, AMQP 1.0 on {b.port10}; user daq / daq-secret", flush=True)
    while True:
        b.publish("telemetry", "site1.pump1.temp", json.dumps({"value": round(20 + random.random() * 5, 2), "ts": time.time()}))
        b.enqueue("meters", json.dumps({"kwh": round(1000 + time.time() % 1000, 1)}))
        await asyncio.sleep(1)


if __name__ == "__main__":
    asyncio.run(_main())
