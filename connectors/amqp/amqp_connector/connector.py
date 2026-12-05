"""AMQP consumer connector (spec OSS-DAQ-CON-001 section 15.27), built on opcare_connector_sdk.

Two protocols under one type, chosen by connection.version:
  0-9-1  RabbitMQ, LavinMQ, Amazon MQ for RabbitMQ: a temporary queue (exclusive, auto-delete, server-named) bound
         to an exchange gives the connector its own copy of the stream; or an existing queue, consumed.
  1.0    Azure Event Hubs / Service Bus, RabbitMQ 4, ActiveMQ Artemis, Qpid: receiving links on addresses, with an
         optional selector filter and non-destructive browsing where the broker offers it.

Messages become tag values the same way as MQTT (JSON pointers or plain values, spec 8a). Read-only: it never
publishes, declares exchanges or durable queues, purges or deletes; the guard allows CONNECT, CONSUME and ACKNOWLEDGE.
"""
from __future__ import annotations

import asyncio
import json
import random
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard
from opcare_connector_sdk.tcp import client_tls

from . import values as V
from .amqp091 import Amqp091Client, Delivery
from .amqp10 import Amqp10Client, Message

DEVICE = "broker"


def key_matches(pattern: str, key: str) -> bool:
    """AMQP topic matching: words split by '.', '*' one word, '#' zero or more words."""
    p, k = pattern.split("."), key.split(".")

    def m(i: int, j: int) -> bool:
        if i == len(p):
            return j == len(k)
        if p[i] == "#":
            return any(m(i + 1, x) for x in range(j, len(k) + 1))
        return j < len(k) and p[i] in ("*", k[j]) and m(i + 1, j + 1)
    return m(0, 0)


@dataclass
class Incoming:
    """One message, the same shape whichever protocol brought it."""
    source: str                      # exchange, queue or 1.0 address it came through
    routing_key: str
    headers: dict
    body: bytes
    timestamp: str | None = None
    content_type: str | None = None


@dataclass
class _Seen:
    count: int = 0
    sample: bytes = b""
    headers: dict = field(default_factory=dict)
    sources: set = field(default_factory=set)


def _iso(ms: float) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def from_091(d: Delivery, source: str) -> Incoming:
    p = d.properties
    ts = _iso(p["timestamp"] * 1000) if isinstance(p.get("timestamp"), int) and p["timestamp"] > 0 else None
    return Incoming(source, d.routing_key, p.get("headers") or {}, d.body, ts, p.get("content_type"))


def from_10(m: Message) -> Incoming:
    ann, props = m.annotations, m.properties
    body = m.body
    if not isinstance(body, (bytes, bytearray)):
        from .amqp10 import plain
        v = plain(body)
        body = (json.dumps(v) if isinstance(v, (dict, list)) else str(v)).encode()
    key = ann.get("x-routing-key") or props.get("subject") or ""
    ts = ann.get("x-opt-enqueued-time") or props.get("creation_time")
    return Incoming(m.address, str(key), m.application_properties, bytes(body), ts if isinstance(ts, str) else None,
                    props.get("content_type"))


class AmqpConnector(Connector):
    type = "amqp"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": False}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.client = None
        self.task: asyncio.Task | None = None
        self.by_key: dict[str, list] = {}
        self.wild: list = []
        self.ctags: dict[str, str] = {}
        self.state = "connecting"
        self.broker: dict = {}
        self.seen: dict[str, _Seen] = {}
        self.recent: deque = deque(maxlen=50)
        self.stats = {"messages": 0, "matched": 0, "unmatched": 0, "parse_errors": 0, "reconnects": 0}

    # ---------------------------------------------------------------- configuration
    def device_of(self, address: dict) -> str:
        return DEVICE

    def devices(self, config: dict) -> list[str]:
        return [DEVICE]

    async def validate(self, config: dict) -> list[str]:
        conn, errs = config["connection"], []
        v = conn.get("version", "0-9-1")
        auth = conn.get("auth", "plain")
        if auth == "plain" and not (conn.get("username") and conn.get("password_ref")):
            errs.append("auth 'plain' needs username and password_ref")
        if auth == "external" and not (conn.get("tls") or {}).get("client_cert_ref"):
            errs.append("auth 'external' needs TLS with a client certificate (tls.client_cert_ref)")
        names = set()
        for i, s in enumerate(conn["sources"]):
            if v == "0-9-1":
                if bool(s.get("exchange") is not None) == bool(s.get("queue")):
                    errs.append(f"sources[{i}]: AMQP 0-9-1 needs either exchange (own temporary queue) or queue (existing queue)")
                if s.get("address") or s.get("selector") or s.get("browse"):
                    errs.append(f"sources[{i}]: address, selector and browse are AMQP 1.0 settings")
                for k in s.get("binding_keys", []):
                    if any(("#" in w or "*" in w) and len(w) > 1 for w in k.split(".")):
                        errs.append(f"sources[{i}]: binding key '{k}': * and # must be whole words")
                names.add(s.get("queue") or s.get("exchange"))
            else:
                if not s.get("address"):
                    errs.append(f"sources[{i}]: AMQP 1.0 needs an address (queue, topic or Event Hubs partition path)")
                if s.get("exchange") is not None or s.get("queue") or s.get("binding_keys") or s.get("headers_match"):
                    errs.append(f"sources[{i}]: exchange, queue, binding_keys and headers_match are AMQP 0-9-1 settings")
                names.add(s.get("address"))
        for p in config["points"]:
            a = p["address"]
            if a.get("source") and a["source"] not in names:
                errs.append(f"{p['tag_id']}: source '{a['source']}' is not one of the connection's sources")
            if a["format"] == "raw" and (a.get("value_pointer") or a.get("timestamp_pointer")):
                errs.append(f"{p['tag_id']}: value_pointer and timestamp_pointer need format 'json'")
        return errs

    def _blocked(self, request: str) -> None:
        if self.sink:
            self.sink.event("guard.blocked", "critical", f"Blocked AMQP {request}", attrs={"request": request})

    def _client(self, config: dict, suffix: str = ""):
        conn = config["connection"]
        tls = client_tls(conn.get("tls"), self.secret, self.secret_path)
        auth = conn.get("auth", "plain")
        user = conn.get("username") if auth == "plain" else None
        pw = self.secret(conn["password_ref"]) if auth == "plain" else None
        port = conn.get("port") or (5671 if tls else 5672)
        guard = ReadOnlyGuard("amqp", ALLOW["amqp"], on_block=self._blocked)
        name = (conn.get("client_name") or f"opcare-{config['source_id']}") + suffix
        timeout = (config.get("acquisition") or {}).get("request_timeout_ms", 10000) / 1000
        if conn.get("version", "0-9-1") == "0-9-1":
            return Amqp091Client(guard, conn["host"], port, tls=tls, auth=auth, username=user, password=pw,
                                 vhost=conn.get("vhost", "/"), heartbeat_s=conn.get("heartbeat_s", 30),
                                 prefetch=conn.get("prefetch", 200), name=name, timeout_s=max(timeout, 3))
        return Amqp10Client(guard, conn["host"], port, tls=tls, auth=auth, username=user, password=pw,
                            vhost=conn.get("vhost"), idle_timeout_s=conn.get("heartbeat_s", 30), credit=conn.get("prefetch", 200),
                            name=name, timeout_s=max(timeout, 3))

    async def _subscribe(self, client, sources: list[dict], browse_only: bool = False) -> dict[str, str]:
        """Open every source; -> {consumer tag or address: source name}."""
        tags = {}
        for s in sources:
            if isinstance(client, Amqp091Client):
                if s.get("queue"):
                    tags[await client.consume_existing(s["queue"])] = s["queue"]
                else:
                    tags[await client.consume_temporary(s["exchange"], s.get("binding_keys") or ["#"], s.get("headers_match"))] = s["exchange"]
            else:
                await client.attach(s["address"], s.get("selector"), copy=bool(s.get("browse")))
                tags[s["address"]] = s["address"]
        return tags

    def _index(self) -> None:
        self.by_key, self.wild = {}, []
        for p in self.table.points.values():
            k = p.address.get("routing_key")
            if k and "*" not in k and "#" not in k:
                self.by_key.setdefault(k, []).append(p)
            else:
                self.wild.append(p)

    # ---------------------------------------------------------------- lifecycle
    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        self._index()
        self.task = asyncio.create_task(self._run())

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        if config["connection"] != self.config.get("connection"):
            return False
        self.config, self.table = config, table
        self._index()
        return True

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None
        if self.client:
            await self.client.close()

    async def _run(self) -> None:
        delay = 1.0
        while True:
            connected_at = None
            try:
                self.client = self._client(self.config)
                self.client.on_message = self._on_091 if isinstance(self.client, Amqp091Client) else self._on_10
                info = await self.client.connect()
                self.broker = info if isinstance(info, dict) else {k: v for k, v in self.client.server.items() if k in ("product", "version", "cluster_name")}
                self.ctags = await self._subscribe(self.client, self.config["connection"]["sources"])
                connected_at = time.monotonic()
                self._set_state("connected")
                await self.client.closed.wait()
                raise self.client.close_reason or ConnectorError("CONN_CLOSED", "connection to the broker closed")
            except ConnectorError as exc:
                self._set_state("unreachable", exc)
            finally:
                if self.client:
                    await self.client.close()
            self.stats["reconnects"] += 1
            if connected_at is not None and time.monotonic() - connected_at > 60:
                delay = 1.0
            await asyncio.sleep(delay * random.uniform(0.8, 1.2))
            delay = min(delay * 2, 60.0)

    def _set_state(self, state: str, exc: ConnectorError | None = None) -> None:
        if state != self.state:
            self.state = state
            self.sink.device_state(DEVICE, state, exc)

    # ---------------------------------------------------------------- messages
    def _on_091(self, d: Delivery) -> None:
        self._handle(from_091(d, self.ctags.get(d.consumer_tag, d.exchange)))

    def _on_10(self, m: Message) -> None:
        self._handle(from_10(m))

    def _remember(self, msg: Incoming) -> None:
        name = msg.routing_key or msg.source
        s = self.seen.get(name)
        if s is None:
            if len(self.seen) >= 2000:
                return
            s = self.seen[name] = _Seen()
        s.count += 1
        s.sample, s.headers = msg.body[:4096], msg.headers
        s.sources.add(msg.source)

    def _handle(self, msg: Incoming) -> None:
        self.stats["messages"] += 1
        self.sink.device_ok(DEVICE)
        self._remember(msg)
        pts = [p for p in self.by_key.get(msg.routing_key, []) + self.wild if self._matches(p.address, msg)]
        if not pts:
            self.stats["unmatched"] += 1
            return
        self.stats["matched"] += 1
        doc, doc_error = None, False
        if any(p.address["format"] == "json" for p in pts):
            try:
                doc = json.loads(msg.body)
            except (ValueError, UnicodeDecodeError):
                doc_error = True
        for p in pts:
            a = p.address
            try:
                if a["format"] == "json":
                    if doc_error:
                        raise V.ParseError("not JSON")
                    raw = V.json_pointer(doc, a.get("value_pointer", ""))
                    ts = V.timestamp(V.json_pointer(doc, a["timestamp_pointer"]), a.get("timestamp_format")) \
                        if a.get("timestamp_pointer") else msg.timestamp
                else:
                    raw, ts = V.raw_value(msg.body.decode("utf-8", errors="replace")), msg.timestamp
                self.sink.value(p.tag_id, V.coerce(raw, p.data_type), Q.GOOD, ts=ts)
            except V.ParseError:
                self.stats["parse_errors"] += 1
                self.sink.value(p.tag_id, None, Q.BAD, flags=["PARSE_ERROR"])

    @staticmethod
    def _matches(a: dict, msg: Incoming) -> bool:
        if a.get("source") and a["source"] != msg.source:
            return False
        k = a.get("routing_key")
        if k and not (k == msg.routing_key or key_matches(k, msg.routing_key)):
            return False
        for hk, hv in (a.get("headers") or {}).items():
            if str(msg.headers.get(hk)) != str(hv):
                return False
        return True

    # ---------------------------------------------------------------- admin operations
    async def test_connection(self, config: dict) -> dict:
        t0 = time.monotonic()
        entry: dict = {"id": DEVICE}
        client = None
        try:
            client = self._client(config, suffix="-test")
            info = await client.connect()
            if not isinstance(info, dict):
                info = {"product": client.server.get("product"), "version": client.server.get("version")}
            opened, failed = [], {}
            for s in config["connection"]["sources"]:
                name = s.get("address") or s.get("queue") or s.get("exchange")
                if s.get("queue") or (s.get("address") and not s.get("browse")):
                    # consuming would take messages away from the queue: check it exists without consuming
                    try:
                        await self._probe(client, s)
                        opened.append(name)
                    except ConnectorError as exc:
                        failed[name] = exc.message
                        if isinstance(client, Amqp091Client):
                            await client.close()
                            client = self._client(config, suffix="-test")
                            await client.connect()
                    continue
                try:
                    await self._subscribe(client, [s])
                    opened.append(name)
                except ConnectorError as exc:
                    failed[name] = exc.message
            entry.update(ok=not failed, info={**{k: v for k, v in info.items() if v is not None},
                                              "protocol": f"AMQP {config['connection'].get('version', '0-9-1')}",
                                              "tls": client.tls is not None,
                                              "sources_ok": opened, "sources_failed": failed})
            if failed:
                entry["error"] = {"code": "ADDR_INVALID", "message": "; ".join(f"{k}: {v}" for k, v in failed.items())}
        except ConnectorError as exc:
            entry.update(ok=False, error=exc.as_dict())
        finally:
            if client:
                await client.close()
        entry["latency_ms"] = round((time.monotonic() - t0) * 1000, 1)
        return {"devices": [entry]}

    async def _probe(self, client, s: dict) -> None:
        """Does the queue / address exist? 0-9-1: a passive declare; 1.0: a link attached with no credit, then closed."""
        import struct
        from . import amqp091 as A
        if isinstance(client, Amqp091Client):
            client._send(A.method(1, 50, 10, struct.pack(">H", 0) + A.shortstr(s["queue"]) + bytes([0b00001]) + A.table({})))
            await client._expect(1, 50, 11)
        else:
            credit, client.credit = client.credit, 0
            try:
                await client.attach(s["address"], s.get("selector"))
            finally:
                client.credit = credit

    async def browse(self, args: dict) -> dict:
        """Topics seen: from the running connector, or by listening for a while on the non-destructive sources
        (0-9-1 exchanges through a temporary queue, 1.0 sources marked browse). Consuming an existing queue to look
        at it would take its messages from their real consumers, so those are only shown from the running connector."""
        cfg = args.get("config") or self.config
        if not cfg:
            raise ConnectorError("CFG_INVALID", "no configuration to browse")
        seen = dict(self.seen) if self.task else {}
        skipped = []
        if not seen:
            safe = [s for s in cfg["connection"]["sources"] if s.get("exchange") is not None or s.get("browse")]
            skipped = [s.get("queue") or s.get("address") for s in cfg["connection"]["sources"] if s not in safe]
            if args.get("path") and cfg["connection"].get("version", "0-9-1") == "0-9-1":
                safe = [{**s, "binding_keys": [args["path"]]} for s in safe]
            if safe:
                listen = min(60, max(1, args.get("listen_s", 10)))
                client = self._client(cfg, suffix="-browse")
                got: dict[str, _Seen] = {}

                def keep(msg: Incoming) -> None:
                    s = got.setdefault(msg.routing_key or msg.source, _Seen())
                    s.count += 1
                    s.sample, s.headers = msg.body[:4096], msg.headers
                    s.sources.add(msg.source)
                tags: dict = {}
                client.on_message = (lambda d: keep(from_091(d, tags.get(d.consumer_tag, d.exchange)))) \
                    if isinstance(client, Amqp091Client) else (lambda m: keep(from_10(m)))
                try:
                    await client.connect()
                    tags.update(await self._subscribe(client, safe))
                    end = time.monotonic() + listen
                    while time.monotonic() < end and len(got) < args.get("max_items", 500):
                        await asyncio.sleep(0.2)
                finally:
                    await client.close()
                seen = got
        items = []
        for key, s in sorted(seen.items()):
            text = s.sample.decode("utf-8", errors="replace")
            fmt = "json" if _is_json(s.sample) else "raw"
            src = sorted(s.sources)[0] if s.sources else None
            base = {"routing_key": key} if key != src else {}
            if src:
                base["source"] = src
            entry = {"path": key, "name": key, "kind": "object", "has_children": fmt == "json",
                     "info": {"messages": s.count, "format": fmt, "sample": text[:256], "headers": s.headers, "sources": sorted(s.sources)}}
            items.append(entry)
            if fmt == "json":
                for ptr, v in V.leaves(json.loads(s.sample)):
                    items.append({"path": f"{key}|{ptr}", "name": ptr, "kind": "variable", "has_children": False,
                                  "data_type": _kind(v), "address": {**base, "format": "json", "value_pointer": ptr},
                                  "info": {"sample": str(v)[:80]}})
            else:
                entry["address"] = {**base, "format": "raw"}
                entry["data_type"] = _kind(V.raw_value(text))
        out = {"items": items[:args.get("max_items", 500)]}
        if skipped:
            out["note"] = (f"Not browsed, so as not to take messages from their consumers: {', '.join(map(str, skipped))}. "
                           "Their topics appear here once the source is running.")
        return out

    async def diagnostics(self) -> dict:
        c = self.client
        return {"connected": self.state == "connected", "protocol": self.config.get("connection", {}).get("version", "0-9-1"),
                "broker": self.broker, "sources": sorted(set(self.ctags.values())),
                "temporary_queue": getattr(c, "queue_name", None) or None, "client": dict(c.stats) if c else {},
                "routing_keys_seen": len(self.seen), **self.stats}


def _is_json(data: bytes) -> bool:
    try:
        return isinstance(json.loads(data), (dict, list))
    except (ValueError, UnicodeDecodeError):
        return False


def _kind(v) -> str:
    return "bool" if isinstance(v, bool) else "int" if isinstance(v, int) else "float" if isinstance(v, float) else "string"
