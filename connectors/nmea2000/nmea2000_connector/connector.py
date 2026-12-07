"""NMEA 2000 connector (spec OSS-DAQ-CON-001 section 15.38), built on opcare_connector_sdk and Opcare's own NMEA 2000
code (pgns.py, link.py, opcare_connector_sdk/canbus.py).

Reads a vessel's (or an offshore platform's, a port crane's, a buoy's) NMEA 2000 network through a gateway: a
Yacht Devices YDWG / YDEN (RAW over TCP or UDP), an Actisense NGT-1 / NGX (serial or TCP), a CAN-to-Ethernet
gateway, an SLCAN adapter or a SocketCAN interface of the edge node. Engines, tanks, batteries, navigation (position,
heading, speed, depth), wind and environment; points name a PGN, a field and, for PGNs with several devices of one
kind, the instance (engine 0 / 1, tank 0 / 1, battery 0 ...). The newest value of each point is published every scan
with its reception time. Devices on the network are listed with their address claims and product information.

Read-only (spec 12 and 15.38): the network is only listened to. On request in browse, the connector sends an ISO
request for address claims and product information (PGN 59904) after claiming an address of its own; an Actisense
gateway is put into "receive all" mode. Nothing else is ever sent.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import random
import time

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, iso

from . import pgns as P
from .link import Message, open_link

BUS = "network"


def to_type(v, data_type: str):
    if v is None:
        raise TypeError
    if data_type == "string":
        return str(v)
    if data_type == "bool":
        if isinstance(v, (int, float)) and v in (0, 1):
            return bool(v)
        raise TypeError
    if isinstance(v, str):
        raise TypeError
    if data_type in ("int", "enum"):
        if isinstance(v, float) and not v.is_integer():
            raise TypeError
        return int(v)
    return float(v)


def iso_of(ts: float) -> str:
    return iso(dt.datetime.fromtimestamp(ts, dt.timezone.utc))


class Network:
    """What has been heard: newest decoded message per (PGN, source, instance), devices by source address."""

    def __init__(self):
        self.msgs: dict[tuple[int, int, object], tuple[dict, float]] = {}
        self.raw: dict[tuple[int, int], tuple[bytes, float]] = {}
        self.counts: dict[tuple[int, int], int] = {}
        self.claims: dict[int, dict] = {}
        self.products: dict[int, dict] = {}

    def add(self, m: Message) -> dict | None:
        self.counts[(m.pgn, m.source)] = self.counts.get((m.pgn, m.source), 0) + 1
        self.raw[(m.pgn, m.source)] = (m.data, m.ts)
        d = P.decode(m.pgn, m.data)
        if d is None:
            return None
        if m.pgn == P.ADDRESS_CLAIM:
            self.claims[m.source] = d
        elif m.pgn == P.PRODUCT_INFO:
            self.products[m.source] = d
        inst_field = P.PGNS[m.pgn].instance
        self.msgs[(m.pgn, m.source, d.get(inst_field) if inst_field else None)] = (d, m.ts)
        return d

    def find(self, a: dict) -> tuple[dict, float] | None:
        """The newest message matching a point address (pgn, source?, instance?, match?)."""
        best = None
        for (pgn, src, inst), (d, ts) in self.msgs.items():
            if pgn != a["pgn"] or ("source" in a and src != a["source"]) or ("instance" in a and inst != a["instance"]):
                continue
            if any(d.get(k) != v for k, v in (a.get("match") or {}).items()):
                continue
            if best is None or ts > best[1]:
                best = (d, ts)
        return best


class Nmea2000Connector(Connector):
    type = "nmea2000"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.tasks: list[asyncio.Task] = []
        self.link = None
        self.net = Network()
        self.published: dict[str, float] = {}
        self.state = None
        self.last_rx = 0.0
        self.stats = {"messages": 0, "decoded": 0, "reconnects": 0, "requests": 0}

    def devices(self, config: dict) -> list[str]:
        return [BUS]

    def device_of(self, address: dict) -> str:
        return BUS

    async def validate(self, config: dict) -> list[str]:
        errs = []
        c = config["connection"]
        if c.get("adapter", "ydraw") == "socketcan" and not c.get("interface"):
            errs.append("SocketCAN needs the interface name (e.g. can0)")
        for p in config["points"]:
            a, t = p["address"], p["tag_id"]
            pg = P.PGNS.get(a["pgn"])
            if pg is None:
                if "start_bit" not in a:
                    errs.append(f"{t}: PGN {a['pgn']} has no built-in fields; give start_bit, length, factor and offset")
                continue
            keys = {f.key for f in P.fields_of(a["pgn"])}
            if "start_bit" not in a and a.get("field") not in keys:
                errs.append(f"{t}: PGN {a['pgn']} ({pg.name}) has no field '{a.get('field')}'; fields: {', '.join(sorted(keys))}")
            if "instance" in a and pg.instance is None:
                errs.append(f"{t}: PGN {a['pgn']} has no instance field")
            for k in (a.get("match") or {}):
                if k not in keys:
                    errs.append(f"{t}: match on unknown field '{k}'")
            f = next((x for x in pg.fields if x.key == a.get("field")), None)
            if f and p["data_type"] not in ("string",) and (f.conv in ("text", "date", "time") or (f.conv == "lookup" and f.lookup)):
                if p["data_type"] != "enum":
                    errs.append(f"{t}: '{f.key}' is text; use data_type string")
        return errs

    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        self.tasks = [asyncio.create_task(self._run()), asyncio.create_task(self._publish_loop()), asyncio.create_task(self._watchdog())]

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        if config["connection"] != self.config.get("connection"):
            return False
        self.config, self.table = config, table
        self.published.clear()
        return True

    async def stop(self) -> None:
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.tasks = []

    def _guard(self) -> ReadOnlyGuard:
        return ReadOnlyGuard("nmea2000", ALLOW["nmea2000"], on_block=self._blocked)

    def _blocked(self, request: str) -> None:
        if self.sink:
            self.sink.event("guard.blocked", "critical", f"Blocked NMEA 2000 {request}", attrs={"request": request})

    def _state(self, state: str, exc=None) -> None:
        if self.state != state:
            self.state = state
            self.sink.device_state(BUS, state, exc)

    async def _run(self) -> None:
        delay = 1.0
        while True:
            link = None
            try:
                link = self.link = await open_link(self.config["connection"], self._guard(), listen_only=True)
                self.sink.event("nmea2000.listening", "info", f"Listening to the NMEA 2000 network through {link.adapter} {link.key}")
                delay = 1.0
                while True:
                    m = await link.recv()
                    self.stats["messages"] += 1
                    if self.net.add(m) is not None:
                        self.stats["decoded"] += 1
                    self.last_rx = time.monotonic()
                    if self.state != "connected":
                        self._state("connected")
                    self.sink.device_ok(BUS)
            except ConnectorError as exc:
                self.stats["reconnects"] += 1
                self._state("unreachable", exc)
            finally:
                if link:
                    await link.close()
                self.link = None
            await asyncio.sleep(delay * random.uniform(0.8, 1.2))
            delay = min(delay * 2, 30.0)

    async def _watchdog(self) -> None:
        while True:
            await asyncio.sleep(1)
            limit = self.config["connection"].get("silence_s", 10)
            if self.link and self.state == "connected" and time.monotonic() - self.last_rx > limit:
                self._state("unreachable", ConnectorError("TIMEOUT", f"no NMEA 2000 message for {limit} s"))

    def value_of(self, a: dict, net: Network | None = None) -> tuple:
        net = net or self.net
        if "start_bit" in a:
            got = max(((d, ts) for (pgn, src), (d, ts) in net.raw.items() if pgn == a["pgn"] and a.get("source", src) == src), key=lambda x: x[1], default=None)
            if got is None:
                return None, None, [], None
            data, ts = got
            if (a["start_bit"] + a["length"] + 7) // 8 > len(data):
                return None, Q.BAD_CONFIG_ERROR, ["SHORT_MESSAGE"], ts
            raw = (int.from_bytes(data, "little") >> a["start_bit"]) & ((1 << a["length"]) - 1)
            if a.get("signed") and raw >= 1 << (a["length"] - 1):
                raw -= 1 << a["length"]
            return raw * a.get("factor", 1) + a.get("offset", 0), Q.GOOD, [], ts
        got = net.find(a)
        if got is None:
            return None, None, [], None
        d, ts = got
        v = d.get(a["field"])
        if v is None:
            return None, Q.BAD_CONFIG_ERROR, ["NOT_AVAILABLE"], ts
        return v, Q.GOOD, [], ts

    def _publish(self, p, v, q, flags, ts: float) -> None:
        try:
            v = to_type(v, p.data_type) if v is not None else None
        except (TypeError, ValueError):
            v, q, flags = None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"]
        self.sink.value(p.tag_id, v, q, ts=iso_of(ts), flags=flags)

    async def _publish_loop(self) -> None:
        while True:
            scan = self.config["acquisition"].get("default_scan_ms", 1000) / 1000
            stale = self.config["connection"].get("stale_s", 10)
            now = time.time()
            for p in list(self.table.points.values()) if self.table and self.state == "connected" else []:
                if not p.enabled:
                    continue
                v, q, flags, ts = self.value_of(p.address)
                if ts is None:
                    continue
                if ts <= self.published.get(p.tag_id, 0):
                    if now - ts > stale and self.published.get(p.tag_id + ":stale") != ts and q == Q.GOOD:
                        self.published[p.tag_id + ":stale"] = ts
                        self._publish(p, v, Q.UNCERTAIN_LAST_USABLE, ["STALE"], now)
                    continue
                self.published[p.tag_id] = ts
                self._publish(p, v, q, flags, ts)
            await asyncio.sleep(scan)

    # ---------------------------------------------------------------- admin
    async def _listen(self, config: dict, seconds: float, request: bool = False) -> tuple[Network, dict]:
        net = Network()
        link = await open_link(config["connection"], self._guard(), listen_only=not request)
        t0 = time.monotonic()

        async def rx():
            while True:
                net.add(await link.recv())
        task = asyncio.create_task(rx())
        try:
            if request:
                await asyncio.sleep(0.3)
                await self._request_info(link, config)
            await asyncio.sleep(max(0, seconds - (time.monotonic() - t0)))
            if task.done() and task.exception():
                raise task.exception()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await link.close()
        return net, dict(link.stats)

    async def _request_info(self, link, config: dict) -> None:
        """Claim our address once, then ask every device for its address claim and product information."""
        g = self._guard()
        own = config["connection"].get("own_address", 252)
        g.check("ADDRESS_CLAIM")
        ident = int.from_bytes(hashlib.sha256(str(config.get("source_id", "")).encode()).digest()[:3], "big") & 0x1FFFFF
        name = ident | (2046 << 21) | (130 << 40) | (25 << 49) | (4 << 60)
        await link.send(Message(P.ADDRESS_CLAIM, own, 255, 6, name.to_bytes(8, "little"), time.time()))
        await asyncio.sleep(0.25)
        for pgn in (P.ADDRESS_CLAIM, P.PRODUCT_INFO):
            g.check("ISO_REQUEST")
            await link.send(Message(P.ISO_REQUEST, own, 255, 6, pgn.to_bytes(3, "little"), time.time()))
            self.stats["requests"] += 1
            await asyncio.sleep(0.3)

    def _can_request(self, config: dict) -> bool:
        return config["connection"].get("allow_requests", False)

    async def test_connection(self, config: dict) -> dict:
        t0 = time.monotonic()
        secs = config["connection"].get("test_listen_s", 4)
        try:
            net, stats = await self._listen(config, secs)
        except ConnectorError as exc:
            return {"devices": [{"id": BUS, "ok": False, "error": exc.as_dict(), "latency_ms": round((time.monotonic() - t0) * 1000, 1)}]}
        n = sum(net.counts.values())
        e = {"id": BUS, "latency_ms": round((time.monotonic() - t0) * 1000, 1)}
        if not n:
            e.update(ok=False, error={"code": "TIMEOUT", "message": f"no NMEA 2000 message in {secs} s (is the gateway on the network and powered?)"})
        else:
            known = sorted({pgn for pgn, _ in net.counts if pgn in P.PGNS})
            missing = sorted({q["address"]["pgn"] for q in config["points"]} - {pgn for pgn, _ in net.counts})
            e.update(ok=True, info={"messages": n, "devices": len({s for _, s in net.counts}), "pgns": len({pgn for pgn, _ in net.counts}),
                                    "known": [P.PGNS[x].name for x in known][:14], "not_heard": missing[:10], "bad": stats.get("bad", 0)})
        return {"devices": [e]}

    async def browse(self, args: dict) -> dict:
        """"" -> "devices" and "pgns"; "devices" -> devices heard (address claim, product information; an ISO
        request first when allow_requests is set); "pgns" -> PGNs heard (by instance); "pgn:<n>[:<instance>]" -> fields."""
        cfg = args.get("config") or self.config
        path = args.get("path") or ""
        if not path:
            return {"items": [{"path": "pgns", "name": "Data on the network (PGNs and their fields)", "kind": "folder", "has_children": True},
                              {"path": "devices", "name": "Devices on the network", "kind": "folder", "has_children": True}]}
        live = self.tasks and cfg is self.config
        net = self.net if live and path != "devices" else (await self._listen(cfg, args.get("listen_s", 5), path == "devices" and self._can_request(cfg)))[0]
        if path == "devices":
            items = []
            for src in sorted({s for _, s in net.counts}):
                c, pr = net.claims.get(src, {}), net.products.get(src, {})
                name = pr.get("model_id") or (f"{c.get('manufacturer')} {c.get('device_class', '')}".strip() if c else f"device at address {src}")
                items.append({"path": f"devices/{src}", "name": f"{name} (address {src})", "kind": "object", "has_children": False,
                              "info": {k: v for k, v in {"manufacturer": c.get("manufacturer"), "class": c.get("device_class"), "function": c.get("function"),
                                                         "unique_number": c.get("unique_number"), "software": pr.get("software_version"), "serial": pr.get("serial_code"),
                                                         "pgns": ", ".join(str(p) for p, s in sorted(net.counts) if s == src)[:200]}.items() if v not in (None, "")}})
            return {"items": items}
        if path == "pgns":
            items = []
            for (pgn, src, inst), (d, ts) in sorted(net.msgs.items(), key=lambda x: (x[0][0], str(x[0][2]), x[0][1])):
                if pgn in (P.ADDRESS_CLAIM, P.PRODUCT_INFO):
                    continue
                pg = P.PGNS[pgn]
                label = f"{pgn} · {pg.name}" + (f" · {pg.instance} {inst}" if pg.instance else "") + (f" ({d.get('fluid_type')})" if "fluid_type" in d else "")
                if any(i["name"] == label for i in items):
                    continue
                items.append({"path": f"pgn:{pgn}" + (f":{inst}" if pg.instance else ""), "name": label, "kind": "folder", "has_children": True,
                              "info": {"source": src}})
            unknown = sorted({pgn for pgn, _ in net.counts if pgn not in P.PGNS})
            if unknown:
                items.append({"path": "pgns/other", "name": f"{len(unknown)} other PGN(s): {', '.join(map(str, unknown[:12]))}", "kind": "object",
                              "has_children": False, "info": {"note": "add their fields by start bit and length"}})
            return {"items": items}
        if path.startswith("pgn:"):
            parts = path.split(":")
            pgn = int(parts[1])
            pg = P.PGNS.get(pgn)
            if pg is None:
                raise ConnectorError("ADDR_INVALID", f"PGN {pgn} has no built-in fields")
            a = {"pgn": pgn}
            if pg.instance and len(parts) > 2:
                a["instance"] = int(parts[2])
            got = net.find(a)
            d = got[0] if got else {}
            items = []
            for f in P.fields_of(pgn):
                if f.key in ("instance", "sid"):
                    continue
                v = d.get(f.key)
                text = f.conv in ("text", "date", "time") or (f.conv == "lookup" and f.lookup)
                items.append({"path": f"{path}/{f.key}", "name": f.name, "kind": "variable", "has_children": False,
                              "data_type": "string" if text else "int" if f.res == 1 and not f.conv else "float",
                              "address": {**a, "field": f.key}, "info": {**({"unit": f.unit} if f.unit else {}), "sample": v if v is not None else "not available"}})
            return {"items": items}
        raise ConnectorError("ADDR_INVALID", f"unknown path '{path}'")

    async def read_now(self, args: dict) -> dict:
        wanted = [(t, self.table.points[t].address, self.table.points[t].data_type) for t in args.get("tag_ids") or [] if self.table and t in self.table.points]
        wanted += [(None, a["address"], a.get("data_type", "float")) for a in args.get("addresses") or []]
        out = []
        for t, a, dtp in wanted:
            v, q, f, ts = self.value_of(a)
            if ts is None:
                v, q, f, ts = None, Q.BAD_COMM_FAILURE, ["NOT_HEARD"], time.time()
            try:
                v = to_type(v, dtp) if v is not None else None
            except (TypeError, ValueError):
                v, q, f = None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"]
            out.append({"v": v, "q": q, "ts": iso_of(ts), **({"f": f} if f else {}), **({"t": t} if t else {"address": a})})
        return {"values": out}

    async def diagnostics(self) -> dict:
        return {**self.stats, "devices": len({s for _, s in self.net.counts}), "pgns": len({p for p, _ in self.net.counts}),
                **({f"link_{k}": v for k, v in self.link.stats.items()} if self.link else {})}
