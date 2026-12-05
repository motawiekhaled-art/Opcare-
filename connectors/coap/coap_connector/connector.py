"""CoAP connector (spec OSS-DAQ-CON-001 section 15.25), built on opcare_connector_sdk and Opcare's own CoAP (coap.py)
and DTLS 1.2 PSK (dtls.py) code: no third-party CoAP or DTLS library.

Reads resources of CoAP devices and gateways (sensors, smart meters, Thread / 6LoWPAN border routers, industrial IoT
gateways) by GET, or keeps them up to date with Observe (RFC 7641). Payloads: plain text, JSON and CBOR (with a JSON
pointer), SenML JSON / CBOR (a record name), octets. Large resources come block-wise (RFC 7959). Browse reads
/.well-known/core (RFC 6690).

Read-only (spec 12 and 15.25): GET (with or without Observe) is the only method sent; the guard refuses anything else.
"""
from __future__ import annotations

import asyncio
import json
import random
import time
from dataclasses import dataclass, field

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso
from opcare_connector_sdk import coap as C
from opcare_connector_sdk.dtls import DtlsClient, DtlsError

ACCEPT = {"text": C.CF_TEXT, "json": C.CF_JSON, "cbor": C.CF_CBOR, "senml+json": C.CF_SENML_JSON, "senml+cbor": C.CF_SENML_CBOR, "octets": C.CF_OCTETS}


def psk_bytes(text: str) -> bytes:
    t = text.strip()
    try:
        return bytes.fromhex(t)
    except ValueError:
        return t.encode()


def to_type(v, data_type: str):
    if data_type == "string":
        return v if isinstance(v, str) else str(v)
    if data_type == "bool":
        if isinstance(v, bool):
            return v
        if isinstance(v, (int, float)) and v in (0, 1):
            return bool(v)
        if isinstance(v, str) and v.lower() in ("true", "false", "on", "off", "1", "0"):
            return v.lower() in ("true", "on", "1")
        raise TypeError
    if isinstance(v, (dict, list)) or v is None:
        raise TypeError
    if isinstance(v, str):
        v = C.number_or_text(v)
        if isinstance(v, str):
            raise TypeError
    if data_type in ("int", "enum"):
        if isinstance(v, float) and not v.is_integer():
            raise TypeError
        return int(v)
    return float(v)


class Link:
    """One device: a UDP socket or a DTLS association, and a CoAP endpoint on it."""

    def __init__(self, conf: dict, secret, timeout_s: float):
        self.conf, self.secret, self.timeout_s = conf, secret, timeout_s
        self.transport = None
        self.dtls: DtlsClient | None = None
        self.ep: C.Endpoint | None = None
        self.peer = (conf["host"], conf.get("port", 5684 if conf.get("security") == "psk" else 5683))
        self.last_ms: float | None = None

    @property
    def is_open(self) -> bool:
        return self.ep is not None

    async def open(self) -> None:
        loop = asyncio.get_running_loop()
        if self.conf.get("security") == "psk":
            self.dtls = DtlsClient(self.peer[0], self.peer[1], self.conf.get("psk_identity", "").encode(), psk_bytes(self.secret(self.conf["psk_key_ref"])),
                                   timeout_s=min(self.timeout_s * 3, 30))
            self.ep = C.Endpoint(lambda peer, b: self.dtls.send(b))
            self.dtls.on_data = lambda b: self.ep.feed(self.peer, b) if self.ep else None
            self.dtls.on_closed = lambda why: None
            try:
                await self.dtls.connect()
            except DtlsError as exc:
                self.ep = self.dtls = None
                raise ConnectorError("AUTH_FAILED" if "pre-shared key" in str(exc) or "psk" in str(exc).lower() else "CONN_TIMEOUT", str(exc)) from None
        else:
            link = self

            class P(asyncio.DatagramProtocol):
                def datagram_received(self, data, addr):
                    if link.ep:
                        link.ep.feed(link.peer, data)
            try:
                self.transport, _ = await loop.create_datagram_endpoint(P, remote_addr=self.peer)
            except OSError as exc:
                raise ConnectorError("CONN_REFUSED", f"{self.peer[0]}:{self.peer[1]}: {exc}") from None
            self.ep = C.Endpoint(lambda peer, b: self.transport.sendto(b))

    async def close(self) -> None:
        if self.ep:
            self.ep.close()
        if self.dtls:
            self.dtls.close()
        if self.transport:
            self.transport.close()
        self.ep = self.dtls = self.transport = None

    async def get(self, path: str, accept: int | None, observe=None) -> C.Message:
        if not self.is_open:
            await self.open()
        t0 = time.monotonic()
        try:
            if observe:
                r = await self.ep.request(self.peer, C.GET, path, options=[(C.O_OBSERVE, b"")] + ([(C.O_ACCEPT, C.uint_bytes(accept))] if accept is not None else []),
                                          timeout_s=self.timeout_s, observe=observe)
            else:
                r = await self.ep.get(self.peer, path, accept=accept, timeout_s=self.timeout_s)
        except C.CoapError as exc:
            await self.close()
            raise ConnectorError("CONN_TIMEOUT", f"{self.peer[0]}:{self.peer[1]}: {exc}") from None
        self.last_ms = round((time.monotonic() - t0) * 1000, 1)
        return r


@dataclass
class Observation:
    path: str
    accept: int | None
    token: bytes = b""
    last: float = 0.0
    max_age: float = 60.0
    points: list = field(default_factory=list)


class CoapConnector(Connector):
    type = "coap"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.links: dict[str, Link] = {}
        self.states: dict[str, str] = {}
        self.tasks: list[asyncio.Task] = []
        self.wake = asyncio.Event()
        self.stats = {"gets": 0, "notifications": 0, "observations": 0, "decode_errors": 0}
        self.guard = ReadOnlyGuard("coap", ALLOW["coap"], on_block=self._blocked)

    def _blocked(self, request: str) -> None:
        if self.sink:
            self.sink.event("guard.blocked", "critical", f"Blocked CoAP {request}", attrs={"request": request})

    def device_of(self, address: dict) -> str:
        return address["device"]

    def devices(self, config: dict) -> list[str]:
        return [d["id"] for d in config["connection"]["devices"]]

    def _accept(self, a: dict) -> int | None:
        v = a.get("accept")
        return ACCEPT.get(v, v) if isinstance(v, str) else v

    async def validate(self, config: dict) -> list[str]:
        errs, ids = [], set()
        for k, d in enumerate(config["connection"]["devices"]):
            if d["id"] in ids:
                errs.append(f"connection/devices: device id '{d['id']}' is used twice")
            ids.add(d["id"])
            if d.get("security") == "psk" and not (d.get("psk_identity") and d.get("psk_key_ref")):
                errs.append(f"connection/devices/{k}: DTLS with PSK needs psk_identity and psk_key_ref")
        for p in config["points"]:
            a = p["address"]
            if a["device"] not in ids:
                errs.append(f"{p['tag_id']}: unknown device '{a['device']}'")
            if not str(a.get("path", "")).startswith("/"):
                errs.append(f"{p['tag_id']}: path must start with '/' (e.g. /sensors/temp)")
        return errs

    def secret_for(self, ref: str) -> str:
        return self.secret(ref)

    def _timeout(self, config: dict) -> float:
        return (config.get("acquisition") or {}).get("request_timeout_ms", 10000) / 1000

    # ---------------------------------------------------------------- reading
    def _value(self, r: C.Message, a: dict, data_type: str) -> tuple:
        if r.code != C.CONTENT:
            flag = {C.NOT_FOUND: "NOT_FOUND", C.UNAUTHORIZED: "ACCESS_DENIED", C.FORBIDDEN: "ACCESS_DENIED", C.METHOD_NOT_ALLOWED: "NOT_SUPPORTED",
                    C.code(4, 6): "NOT_ACCEPTABLE"}.get(r.code, "REFUSED")
            return None, Q.BAD_CONFIG_ERROR, [flag]
        try:
            v = C.payload_value(r.payload, r.content_format, a.get("pointer"))
        except (C.CoapError, KeyError, IndexError, ValueError, TypeError):
            self.stats["decode_errors"] += 1
            return None, Q.BAD_CONFIG_ERROR, ["DECODE_ERROR"]
        try:
            return to_type(v, data_type), Q.GOOD, []
        except (TypeError, ValueError):
            return None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"]

    async def read_points(self, link: Link, points: list) -> list[tuple]:
        """Points (address, data_type) of one device -> (value, quality, flags); one GET per distinct path and format."""
        self.guard.check("GET")
        cache: dict = {}
        out = []
        for a, dt in points:
            key = (a["path"], self._accept(a))
            if key not in cache:
                cache[key] = await link.get(a["path"], self._accept(a))
                self.stats["gets"] += 1
            out.append(self._value(cache[key], a, dt))
        return out

    def _set_state(self, dev: str, state: str, exc: ConnectorError | None = None) -> None:
        if self.states.get(dev) != state:
            self.states[dev] = state
            self.sink.device_state(dev, state, exc)

    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        for d in config["connection"]["devices"]:
            self.links[d["id"]] = Link(d, self.secret_for, self._timeout(config))
            self.tasks.append(asyncio.create_task(self._run(d["id"])))

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        if config.get("connection") != self.config.get("connection") or (config.get("acquisition") or {}) != (self.config.get("acquisition") or {}):
            return False
        self.config, self.table = config, table
        for link in self.links.values():
            await link.close()                                    # observations are made again for the new points
        self.wake.set()
        return True

    async def stop(self) -> None:
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        for link in self.links.values():
            await link.close()

    async def _run(self, dev_id: str) -> None:
        link, delay = self.links[dev_id], 1.0
        default = (self.config.get("acquisition") or {}).get("default_scan_ms", 10000)
        due: dict[int, float] = {}
        observations: dict[tuple, Observation] = {}
        while True:
            pts = [p for p in self.table.points.values() if p.address["device"] == dev_id]
            polled = [p for p in pts if not p.address.get("observe")]
            observed = [p for p in pts if p.address.get("observe")]
            try:
                if not link.is_open:
                    observations.clear()
                    await link.open()
                now = time.monotonic()
                for p in observed:                                 # register (again) observations that are new or silent
                    key = (p.address["path"], self._accept(p.address))
                    ob = observations.get(key)
                    if ob is None or now - ob.last > ob.max_age + 30:
                        ob = observations[key] = Observation(key[0], key[1], points=[q for q in observed if (q.address["path"], self._accept(q.address)) == key])
                        await self._observe(link, ob)
                groups: dict[int, list] = {}
                for p in polled:
                    groups.setdefault(p.scan_ms or default, []).append(p)
                todo = [p for ms, ps in groups.items() if now >= due.get(ms, 0) for p in ps]
                if todo:
                    ts = now_iso()
                    for p, (v, q, f) in zip(todo, await self.read_points(link, [(p.address, p.data_type) for p in todo])):
                        self.sink.value(p.tag_id, v, q, ts=ts, flags=f)
                    for ms in groups:
                        if now >= due.get(ms, 0):
                            due[ms] = now + ms / 1000
                elif not pts:
                    self.guard.check("GET")
                    await link.get("/.well-known/core", C.CF_LINK)     # nothing configured: check the device answers
                self._set_state(dev_id, "connected")
                delay = 1.0
                nxt = min([due.get(ms, now) for ms in groups] + [now + 10], default=now + 10)
                self.wake.clear()
                try:
                    await asyncio.wait_for(self.wake.wait(), max(0.05, nxt - time.monotonic()))
                    due.clear()
                except asyncio.TimeoutError:
                    pass
                continue
            except ConnectorError as exc:
                self._set_state(dev_id, "unreachable", exc)
                await link.close()
                for p in pts:
                    self.sink.value(p.tag_id, None, Q.BAD_COMM_FAILURE)
            await asyncio.sleep(delay * random.uniform(0.8, 1.2))
            delay = min(delay * 2, 60.0)

    async def _observe(self, link: Link, ob: Observation) -> None:
        self.guard.check("OBSERVE")

        def notify(m: C.Message) -> None:
            ob.last = time.monotonic()
            ob.max_age = float(m.uint(C.O_MAX_AGE) or 60)
            self.stats["notifications"] += 1
            ts = now_iso()
            for p in ob.points:
                v, q, f = self._value(m, p.address, p.data_type)
                self.sink.value(p.tag_id, v, q, ts=ts, flags=f)
        r = await link.get(ob.path, ob.accept, observe=notify)
        ob.last = time.monotonic()
        ob.max_age = float(r.uint(C.O_MAX_AGE) or 60)
        self.stats["observations"] += 1
        ts = now_iso()
        if r.opt(C.O_OBSERVE) is None and r.code == C.CONTENT:
            ob.max_age = 0                                        # the device does not support Observe: read it again next round
        for p in ob.points:
            v, q, f = self._value(r, p.address, p.data_type)
            self.sink.value(p.tag_id, v, q, ts=ts, flags=f)

    # ---------------------------------------------------------------- admin
    async def _with_link(self, d: dict, config: dict, fn):
        link = self.links.get(d["id"])
        if link and link.conf == d and link.is_open:
            return await fn(link)
        link = Link(d, self.secret_for, self._timeout(config))
        try:
            await link.open()
            return await fn(link)
        finally:
            await link.close()

    async def test_connection(self, config: dict) -> dict:
        out = []
        for d in config["connection"]["devices"]:
            t0 = time.monotonic()
            entry = {"id": d["id"]}

            async def fn(link: Link):
                self.guard.check("GET")
                r = await link.get("/.well-known/core", C.CF_LINK)
                links = C.parse_links(r.payload.decode("utf-8", "replace")) if r.code == C.CONTENT else []
                return {"security": f"DTLS 1.2 PSK ({link.dtls.suite_name}), identity {d.get('psk_identity')}" if link.dtls else "none (UDP)",
                        "resources": len(links), "discovery": "/.well-known/core " + C.code_text(r.code),
                        "observable": sum(1 for x in links if "obs" in x)}
            try:
                entry.update(ok=True, info=await self._with_link(d, config, fn))
            except ConnectorError as exc:
                entry.update(ok=False, error=exc.as_dict())
            entry["latency_ms"] = round((time.monotonic() - t0) * 1000, 1)
            out.append(entry)
        return {"devices": out}

    async def browse(self, args: dict) -> dict:
        """'' -> devices; 'dev' -> the resources of /.well-known/core with a sample of each (up to 40)."""
        cfg = args.get("config") or self.config
        if not cfg:
            raise ConnectorError("CFG_INVALID", "no configuration to browse")
        devices = {d["id"]: d for d in cfg["connection"]["devices"]}
        path = str(args.get("path") or "")
        if not path:
            return {"items": [{"path": d["id"], "name": d.get("name") or d["id"], "kind": "folder", "has_children": True,
                               "info": {"host": d["host"], "security": d.get("security", "none")}} for d in devices.values()]}
        d = devices.get(path)
        if d is None:
            raise ConnectorError("ADDR_INVALID", f"unknown device '{path}'")

        async def fn(link: Link):
            self.guard.check("GET")
            r = await link.get("/.well-known/core", C.CF_LINK)
            if r.code != C.CONTENT:
                return {"items": [], "note": f"/.well-known/core: {C.code_text(r.code)}; add resource paths by hand"}
            items = []
            for k, res in enumerate(C.parse_links(r.payload.decode("utf-8", "replace"))):
                href = res["href"]
                if href.startswith("/.well-known") or not href.startswith("/"):
                    continue
                ct = res.get("ct")
                fmt = int(str(ct).split()[0]) if ct not in (None, True) and str(ct).split()[0].isdigit() else None
                item = {"path": f"{path}{href}", "name": href, "kind": "variable", "has_children": False,
                        "address": {"device": path, "path": href, **({"observe": True} if "obs" in res else {})},
                        "info": {k2: v for k2, v in res.items() if k2 in ("rt", "if", "title", "sz") and v is not True}}
                if fmt is not None:
                    item["info"]["format"] = C.FORMATS.get(fmt, str(fmt))
                if k < 40:
                    try:
                        g = await link.get(href, None)
                        if g.code == C.CONTENT:
                            v = C.payload_value(g.payload, g.content_format)
                            item["info"]["sample"] = (json.dumps(v, default=str) if isinstance(v, (dict, list)) else str(v))[:80]
                            if g.content_format in (C.CF_SENML_JSON, C.CF_SENML_CBOR):
                                item["info"]["format"] = C.FORMATS[g.content_format]
                            item["data_type"] = "bool" if isinstance(v, bool) else "float" if isinstance(v, (int, float)) else "string"
                        else:
                            item["info"]["sample"] = C.code_text(g.code)
                    except (C.CoapError, ValueError, KeyError, ConnectorError):
                        pass
                items.append(item)
            return {"items": items}
        return await self._with_link(d, cfg, fn)

    async def read_now(self, args: dict) -> dict:
        wanted = []
        for t in args.get("tag_ids") or []:
            p = self.table.points.get(t) if self.table else None
            if p is None:
                raise ConnectorError("POINT_NOT_FOUND", f"no point {t}")
            wanted.append((t, p.address, p.data_type))
        for a in args.get("addresses") or []:
            wanted.append((None, a["address"], a.get("data_type", "float")))
        out = []
        for t, a, dt in wanted:
            link = self.links.get(a.get("device"))
            if link is None:
                v, q, f = None, Q.BAD_CONFIG_ERROR, ["NO_DEVICE"]
            else:
                try:
                    (v, q, f), = await self.read_points(link, [(a, dt)])
                except ConnectorError:
                    v, q, f = None, Q.BAD_COMM_FAILURE, []
            out.append({"v": v, "q": q, "ts": now_iso(), **({"f": f} if f else {}), **({"t": t} if t else {"address": a})})
        return {"values": out}

    async def diagnostics(self) -> dict:
        return {**self.stats, "devices": {k: {"state": self.states.get(k), "last_ms": link.last_ms, **(link.ep.stats if link.ep else {})}
                                          for k, link in self.links.items()}}
