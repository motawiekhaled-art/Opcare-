"""WebSocket API connector (spec OSS-DAQ-CON-001 section 15.44): live JSON feeds pushed over WebSocket — cloud and
vendor platforms, IoT hubs, energy-market and weather streams, building and fleet systems, SCADA web gateways — built
on opcare_connector_sdk (WebSocket: opcare_connector_sdk.websocket, JSON pointers: opcare_connector_sdk.records).

The connector opens one ws:// or wss:// connection (Basic, bearer or API-key authentication; TLS with a private CA or
a client certificate), sends the configured subscribe messages once — they are fixed text from the configuration,
with ${token}, ${api_key} or ${password} filled in from the secrets — and then only receives. Each point takes one
value from the messages it matches (`match`: pointers that must equal given values, e.g. /type = "telemetry"), with a
JSON pointer (RFC 6901, plus [key=value] filters for arrays), and optionally its time from a second pointer.

Read-only (spec 12 rule 9): besides the handshake, the subscribe messages after each connection and the WebSocket
control frames (ping, pong, close), nothing is ever sent; the connector never answers a received message.
"""
from __future__ import annotations

import asyncio
import base64
import json
import random
import ssl
import time
import urllib.parse
from datetime import timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso
from opcare_connector_sdk import websocket as W
from opcare_connector_sdk.records import RecordError, coerce, leaves, parse_time, pointer_get

DEVICE = "server"
DISCRIMINATORS = ("type", "event", "channel", "topic", "kind", "msgType", "messageType", "op", "stream", "e")


def matches(doc, conds: list | None) -> bool:
    for c in conds or []:
        try:
            v = pointer_get(doc, c["pointer"])
        except KeyError:
            return False
        if "equals" in c and str(v) != str(c["equals"]):
            return False
    return True


def kind_of(doc) -> tuple[str, str] | None:
    if isinstance(doc, dict):
        for k in DISCRIMINATORS:
            if isinstance(doc.get(k), (str, int)) and not isinstance(doc.get(k), bool):
                return f"/{k}", str(doc[k])
    return None


class WebSocketConnector(Connector):
    type = "websocket"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.task: asyncio.Task | None = None
        self.ws: W.WebSocket | None = None
        self.state: str | None = None
        self.last: dict[str, tuple] = {}                     # tag -> (value, quality, flags, ts)
        self.last_msg: float | None = None
        self.samples: dict[tuple, dict] = {}                 # (pointer, value) of the discriminator -> last message of that kind
        self.stats = {"connects": 0, "messages": 0, "not_json": 0, "values": 0, "subscribe_sent": 0, "bytes": 0}
        self.guard = ReadOnlyGuard("websocket", ALLOW["websocket"])      # replaced in start() by one that reports blocks

    def devices(self, config: dict) -> list[str]:
        return [DEVICE]

    def device_of(self, address: dict) -> str:
        return DEVICE

    async def validate(self, config: dict) -> list[str]:
        errs = []
        c = config["connection"]
        for i, m in enumerate(c.get("subscribe") or []):
            for ph in ("${token}", "${api_key}", "${password}"):
                if ph in m and not c.get({"${token}": "token_ref", "${api_key}": "api_key_ref", "${password}": "password_ref"}[ph]):
                    errs.append(f"subscribe/{i}: uses {ph} but no secret is configured for it")
        for p in config["points"]:
            a, t = p["address"], p["tag_id"]
            for ptr in [a["pointer"], *([a["time_pointer"]] if a.get("time_pointer") else []), *(x["pointer"] for x in a.get("match") or [])]:
                if ptr and not ptr.startswith("/"):
                    errs.append(f"{t}: '{ptr}' is not a JSON pointer (it starts with /)")
        return errs

    def _tz(self):
        try:
            return ZoneInfo(self.config["connection"].get("time_zone", "UTC"))
        except (ZoneInfoNotFoundError, ValueError):
            return timezone.utc

    # ---------------------------------------------------------------- lifecycle
    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        self.guard = ReadOnlyGuard("websocket", ALLOW["websocket"], on_block=lambda r: sink.event(
            "guard.blocked", "critical", f"Blocked WebSocket {r}", attrs={"request": r}))
        self.task = asyncio.create_task(self._run())

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        if config["connection"] != self.config.get("connection"):
            return False
        self.config, self.table = config, table
        return True

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None
        if self.ws:
            await self.ws.close(1000, "stopping")

    def _set_state(self, state: str, exc=None) -> None:
        if state != self.state:
            self.state = state
            self.sink.device_state(DEVICE, state, exc)
        elif state == "connected":
            self.sink.device_ok(DEVICE)

    def _headers(self, c: dict) -> tuple[str, dict]:
        url, h = c["url"], dict(c.get("headers") or {})
        a = c.get("auth", "none")
        if a == "basic":
            h["Authorization"] = "Basic " + base64.b64encode(f"{c['username']}:{self.secret(c['password_ref'])}".encode()).decode()
        elif a == "bearer":
            h["Authorization"] = f"Bearer {self.secret(c['token_ref']).strip()}"
        elif a == "api_key":
            if c.get("api_key_in", "header") == "header":
                h[c["api_key_name"]] = self.secret(c["api_key_ref"]).strip()
            else:
                u = urllib.parse.urlsplit(url)
                q = urllib.parse.parse_qsl(u.query) + [(c["api_key_name"], self.secret(c["api_key_ref"]).strip())]
                url = urllib.parse.urlunsplit(u._replace(query=urllib.parse.urlencode(q)))
        return url, h

    def _ssl(self, c: dict) -> ssl.SSLContext | None:
        if not c["url"].startswith("wss://"):
            return None
        t = c.get("tls") or {}
        ctx = ssl.create_default_context()
        if t.get("ca_cert_ref"):
            ctx.load_verify_locations(cadata=self.secret(t["ca_cert_ref"]))
        if t.get("insecure_skip_verify"):
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        if t.get("client_cert_ref"):
            ctx.load_cert_chain(str(self.secret_path(t["client_cert_ref"])), str(self.secret_path(t["client_key_ref"])) if t.get("client_key_ref") else None)
        return ctx

    def _subscribe_messages(self, c: dict) -> list[str]:
        out = []
        for m in c.get("subscribe") or []:
            for ph, ref in (("${token}", "token_ref"), ("${api_key}", "api_key_ref"), ("${password}", "password_ref")):
                if ph in m:
                    m = m.replace(ph, self.secret(c[ref]).strip())
            out.append(m)
        return out

    async def _open(self, c: dict) -> W.WebSocket:
        url, h = self._headers(c)
        self.guard.check("CONNECT")
        ws = await W.connect(url, headers=h, subprotocol=c.get("subprotocol", ""), ssl_context=self._ssl(c),
                             timeout=c.get("connect_timeout_ms", 10000) / 1000)
        for m in self._subscribe_messages(c):
            self.guard.check("SUBSCRIBE")
            await ws.send(m)
            self.stats["subscribe_sent"] += 1
        return ws

    async def _run(self) -> None:
        c = self.config["connection"]
        delay = 1.0
        while True:
            try:
                self.ws = await self._open(c)
                self.stats["connects"] += 1
                self._set_state("connected")
                delay = 1.0
                await self._receive(self.ws, c)
            except ConnectorError as exc:
                self._set_state("unreachable", exc)
            finally:
                if self.ws:
                    await self.ws.close(1000)
                    self.ws = None
            await asyncio.sleep(delay * random.uniform(0.8, 1.2))
            delay = min(delay * 2, 60.0)

    async def _receive(self, ws: W.WebSocket, c: dict) -> None:
        silence = c.get("silence_s", 60)
        ping = c.get("ping_s", 30)
        last_ping = time.monotonic()
        while True:
            try:
                msg = await asyncio.wait_for(ws.recv(), min(ping, silence) if ping else silence)
            except asyncio.TimeoutError:
                quiet = time.monotonic() - (self.last_msg or last_ping)
                if quiet >= silence:
                    raise ConnectorError("TIMEOUT", f"no message for {silence} s") from None
                if ping and time.monotonic() - last_ping >= ping:
                    self.guard.check("PING")
                    await ws.ping(b"opcare")
                    last_ping = time.monotonic()
                continue
            self.handle(msg)

    def handle(self, msg) -> None:
        self.last_msg = time.monotonic()
        self.stats["messages"] += 1
        self.stats["bytes"] += len(msg)
        if self.state == "connected":
            self.sink.device_ok(DEVICE)
        try:
            doc = json.loads(msg)
        except (TypeError, ValueError):
            self.stats["not_json"] += 1
            return
        docs = doc if isinstance(doc, list) and self.config["connection"].get("split_arrays", True) else [doc]
        for d in docs:
            k = kind_of(d)
            self.samples[k or ("", "")] = d
            if len(self.samples) > 200:
                self.samples.pop(next(iter(self.samples)))
            for p in self.table.points.values() if self.table else []:
                if not p.enabled or not matches(d, p.address.get("match")):
                    continue
                try:
                    raw = pointer_get(d, p.address["pointer"])
                except KeyError:
                    continue                                          # this message does not carry the point
                ts = None
                if p.address.get("time_pointer"):
                    try:
                        ts = parse_time(pointer_get(d, p.address["time_pointer"]), tz=self._tz())
                    except (KeyError, RecordError):
                        ts = None
                if raw is None:
                    res = (None, Q.BAD, ["NULL"], ts)
                else:
                    try:
                        res = (coerce(raw, p.data_type), Q.GOOD, [], ts)
                    except TypeError:
                        res = (None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"], ts)
                self.last[p.tag_id] = res
                self.stats["values"] += 1
                self.sink.value(p.tag_id, res[0], res[1], ts=res[3], flags=res[2])

    # ---------------------------------------------------------------- admin
    async def _listen(self, config: dict, seconds: float) -> tuple[dict, int, list]:
        """A separate short connection (subscribe messages included) that only collects messages."""
        c = config["connection"]
        t0 = time.monotonic()
        ws = await self._open(c)
        got, n, raw = {}, 0, []
        try:
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                try:
                    msg = await asyncio.wait_for(ws.recv(), max(0.05, end - time.monotonic()))
                except asyncio.TimeoutError:
                    break
                n += 1
                try:
                    doc = json.loads(msg)
                except (TypeError, ValueError):
                    raw.append(str(msg)[:200])
                    continue
                for d in (doc if isinstance(doc, list) else [doc]):
                    got[kind_of(d) or ("", "")] = d
        finally:
            await ws.close(1000)
        return got, n, raw

    async def test_connection(self, config: dict) -> dict:
        t0 = time.monotonic()
        c = config["connection"]
        try:
            if self.ws is not None and config["connection"] == self.config.get("connection"):
                kinds, n = dict(self.samples), self.stats["messages"]
                info = {"url": urllib.parse.urlsplit(c["url"])._replace(query="").geturl(), "messages": n, "subprotocol": self.ws.subprotocol or None}
            else:
                kinds, n, raw = await self._listen(config, c.get("test_listen_s", 10))
                info = {"url": urllib.parse.urlsplit(c["url"])._replace(query="").geturl(), "messages": n, **({"not_json": len(raw)} if raw else {})}
            info["kinds"] = ", ".join(f"{p[1:]}={v}" if p else "other" for p, v in list(kinds)[:12])
            info["subscribe_messages"] = len(c.get("subscribe") or [])
            found = sum(1 for p in config["points"] if any(matches(d, p["address"].get("match")) and _has(d, p["address"]["pointer"]) for d in kinds.values()))
            info["points_found"] = f"{found} of {len(config['points'])}"
            if n == 0:
                return {"devices": [{"id": DEVICE, "ok": False, "latency_ms": round((time.monotonic() - t0) * 1000, 1),
                                     "error": {"code": "TIMEOUT", "message": f"connected, but no message in {c.get('test_listen_s', 10)} s (check the subscribe messages)"}}]}
            return {"devices": [{"id": DEVICE, "ok": True, "latency_ms": round((time.monotonic() - t0) * 1000, 1), "info": info}]}
        except ConnectorError as exc:
            return {"devices": [{"id": DEVICE, "ok": False, "latency_ms": round((time.monotonic() - t0) * 1000, 1), "error": exc.as_dict()}]}

    async def browse(self, args: dict) -> dict:
        cfg = args.get("config") or self.config
        if self.ws is not None and cfg["connection"] == self.config.get("connection") and self.samples and not args.get("listen_s"):
            kinds = dict(self.samples)
        else:
            kinds, _, _ = await self._listen(cfg, min(args.get("listen_s", 5), 60))
        path = args.get("path") or ""
        if not path:
            return {"items": [{"path": f"kind:{p}={v}" if p else "kind:", "name": f"Messages with {p[1:]} = {v}" if p else "Other messages",
                               "kind": "folder", "has_children": True, "info": {"keys": len(leaves(d, max_items=500))}} for (p, v), d in kinds.items()]}
        spec = path[5:]
        key = tuple(spec.split("=", 1)) if spec else ("", "")
        d = kinds.get(key)
        if d is None:
            raise ConnectorError("ADDR_INVALID", f"no message of kind '{spec}' in the last few seconds")
        match = [{"pointer": key[0], "equals": key[1]}] if key[0] else []
        items = []
        for ptr, v in leaves(d, max_items=args.get("max_items", 500)):
            if key[0] and ptr == key[0]:
                continue
            dt = "bool" if isinstance(v, bool) else "float" if isinstance(v, (int, float)) else "string"
            items.append({"path": f"{path}{ptr}", "name": ptr, "kind": "variable", "has_children": False, "data_type": dt,
                          "address": {"pointer": ptr, **({"match": match} if match else {})}, "info": {"sample": v if not isinstance(v, str) else v[:120]}})
        return {"items": items}

    async def read_now(self, args: dict) -> dict:
        out = []
        for t in args.get("tag_ids") or []:
            v = self.last.get(t)
            out.append({"t": t, "ts": now_iso(), **({"v": v[0], "q": v[1], **({"f": v[2]} if v[2] else {})} if v else {"v": None, "q": Q.UNCERTAIN, "f": ["NOT_RECEIVED"]})})
        for a in args.get("addresses") or []:
            addr = a["address"]
            doc = next((d for d in self.samples.values() if matches(d, addr.get("match")) and _has(d, addr["pointer"])), None)
            if doc is None:
                out.append({"address": addr, "v": None, "q": Q.UNCERTAIN, "f": ["NOT_RECEIVED"], "ts": now_iso()})
                continue
            try:
                out.append({"address": addr, "v": coerce(pointer_get(doc, addr["pointer"]), a.get("data_type", "float")), "q": Q.GOOD, "ts": now_iso()})
            except TypeError:
                out.append({"address": addr, "v": None, "q": Q.BAD_CONFIG_ERROR, "f": ["TYPE_MISMATCH"], "ts": now_iso()})
        return {"values": out}

    async def diagnostics(self) -> dict:
        return {**self.stats, "connected": self.ws is not None, "kinds": len(self.samples)}


def _has(doc, ptr: str) -> bool:
    try:
        pointer_get(doc, ptr)
        return True
    except KeyError:
        return False
