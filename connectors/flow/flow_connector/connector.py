"""Flow collector connector (spec OSS-DAQ-CON-001 section 15.43): NetFlow v5 / v9, IPFIX and sFlow v5 from routers,
switches and firewalls, built on opcare_connector_sdk and Opcare's own decoders (flows.py).

The exporters send flow records (or sampled packets and interface counters) to a UDP port of the edge node. Each
configured exporter is a device; its flows are summed per second into conversations (source, destination, protocol,
port, interfaces) and every scan the connector publishes, per point, a rate over the last `window_s` seconds — all of
the exporter's traffic or only what a filter selects (a protocol, a network, a port, an interface) — the number of
conversations, or the top talkers as text. sFlow interface counters give per-interface bit and packet rates,
utilisation, errors, discards and status.

Receive only (spec 12): the collector never sends anything to an exporter.
"""
from __future__ import annotations

import asyncio
import ipaddress
import time
from collections import deque

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso

from . import flows as F

RATE_METRICS = {"bytes_per_s": "Bytes per second", "bits_per_s": "Bits per second", "packets_per_s": "Packets per second",
                "flows_per_s": "Flow records per second"}
TEXT_METRICS = {"top_sources": "Top sources", "top_destinations": "Top destinations", "top_conversations": "Top conversations",
                "top_ports": "Top services (protocol / port)"}
COUNT_METRICS = {"conversations": "Conversations in the window"}
COUNTERS = {"in_bps": ("In, bits per second", "bit/s"), "out_bps": ("Out, bits per second", "bit/s"), "in_pps": ("In, packets per second", "1/s"),
            "out_pps": ("Out, packets per second", "1/s"), "in_utilization": ("In utilisation", "%"), "out_utilization": ("Out utilisation", "%"),
            "in_errors": ("In errors (counter)", ""), "out_errors": ("Out errors (counter)", ""), "in_discards": ("In discards (counter)", ""),
            "out_discards": ("Out discards (counter)", ""), "status": ("Operational status", ""), "speed": ("Speed", "bit/s")}
MAX_KEYS = 20000


def _net(s: str):
    return ipaddress.ip_network(s, strict=False)


class Exporter:
    """One device's state: per-second buckets of conversations, and the last two interface counter samples."""

    def __init__(self, d: dict, window: int):
        self.d = d
        self.window = window
        self.buckets: deque = deque()                   # (second, {key: [bytes, packets, flows]})
        self.first: float | None = None
        self.last_seen: float | None = None
        self.kinds: dict[str, int] = {}
        self.counters: dict[int, list] = {}             # ifIndex -> [(t, Counters), (t, Counters)]
        self.sampling = 1
        self.datagrams = 0
        self.flows = 0

    def add(self, dg: F.Datagram, now: float) -> None:
        self.first = self.first or now
        self.last_seen = now
        self.kinds[dg.kind] = self.kinds.get(dg.kind, 0) + 1
        self.datagrams += 1
        self.sampling = dg.sampling or 1
        sec = int(now)
        if not self.buckets or self.buckets[-1][0] != sec:
            self.buckets.append((sec, {}))
        b = self.buckets[-1][1]
        for f in dg.flows:
            self.flows += 1
            key = (f.src, f.dst, f.protocol, f.src_port, f.dst_port, f.in_if, f.out_if)
            if key not in b and len(b) >= MAX_KEYS:
                key = ("other", "other", 0, 0, 0, 0, 0)
            v = b.setdefault(key, [0.0, 0.0, 0])
            v[0] += f.bytes
            v[1] += f.packets
            v[2] += 1
        for c in dg.counters:
            hist = self.counters.setdefault(c.if_index, [])
            hist.append((now, c))
            del hist[:-2]
        self.trim(now)

    def trim(self, now: float) -> None:
        while self.buckets and self.buckets[0][0] <= now - self.window:
            self.buckets.popleft()

    def span(self, now: float) -> float:
        return max(1.0, min(self.window, now - (self.first or now))) if self.first else float(self.window)

    def totals(self, now: float) -> dict:
        self.trim(now)
        out: dict = {}
        for _, b in self.buckets:
            for k, v in b.items():
                t = out.setdefault(k, [0.0, 0.0, 0])
                t[0] += v[0]
                t[1] += v[1]
                t[2] += v[2]
        return out


def match(key: tuple, flt: dict | None) -> bool:
    if not flt:
        return True
    src, dst, proto, sp, dp, inp, outp = key
    if src == "other":
        return False
    if "protocol" in flt:
        want = flt["protocol"]
        want = F.PROTOCOL_NUMBERS.get(want, want) if isinstance(want, str) and not want.isdigit() else int(want)
        if proto != want:
            return False
    try:
        if "src" in flt and ipaddress.ip_address(src) not in _net(flt["src"]):
            return False
        if "dst" in flt and ipaddress.ip_address(dst) not in _net(flt["dst"]):
            return False
        if "host" in flt and not (ipaddress.ip_address(src) in _net(flt["host"]) or ipaddress.ip_address(dst) in _net(flt["host"])):
            return False
    except ValueError:
        return False
    if "port" in flt and flt["port"] not in (sp, dp):
        return False
    if "src_port" in flt and flt["src_port"] != sp:
        return False
    if "dst_port" in flt and flt["dst_port"] != dp:
        return False
    if "in_interface" in flt and flt["in_interface"] != inp:
        return False
    if "out_interface" in flt and flt["out_interface"] != outp:
        return False
    if "interface" in flt and flt["interface"] not in (inp, outp):
        return False
    return True


def _rate(x: float) -> str:
    for unit, div in (("Gbit/s", 1e9), ("Mbit/s", 1e6), ("kbit/s", 1e3)):
        if x >= div:
            return f"{x / div:.1f} {unit}"
    return f"{x:.0f} bit/s"


def _service(key: tuple) -> str:
    _, _, proto, sp, dp, _, _ = key
    port = min(sp, dp) if proto in (6, 17, 132) and sp and dp else dp or sp
    return f"{F.proto_name(proto)}/{port}" if proto in (6, 17, 132) else F.proto_name(proto)


def top(totals: dict, what: str, span: float, n: int) -> list[tuple[str, float]]:
    agg: dict[str, float] = {}
    for k, v in totals.items():
        if k[0] == "other":
            continue
        name = k[0] if what == "top_sources" else k[1] if what == "top_destinations" else _service(k) if what == "top_ports" else \
            f"{k[0]} → {k[1]} {_service(k)}"
        agg[name] = agg.get(name, 0.0) + v[0]
    return [(k, v * 8 / span) for k, v in sorted(agg.items(), key=lambda kv: -kv[1])[:n]]


def counter_value(hist: list, name: str):
    if not hist:
        return None
    t1, c1 = hist[-1]
    if name == "status":
        return "up" if c1.status & 2 else "down"
    if name == "speed":
        return c1.speed
    if name in ("in_errors", "out_errors", "in_discards", "out_discards"):
        return getattr(c1, name)
    if len(hist) < 2:
        return None
    t0, c0 = hist[-2]
    dt = max(t1 - t0, 1e-3)
    if name in ("in_bps", "out_bps", "in_utilization", "out_utilization"):
        side = name.split("_")[0]
        d = (getattr(c1, f"{side}_octets") - getattr(c0, f"{side}_octets")) % (1 << 64)
        bps = d * 8 / dt
        return round(bps / c1.speed * 100, 3) if name.endswith("utilization") and c1.speed else None if name.endswith("utilization") else bps
    side = name.split("_")[0]
    return ((getattr(c1, f"{side}_packets") - getattr(c0, f"{side}_packets")) % (1 << 32)) / dt


class FlowConnector(Connector):
    type = "flow"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.transports: list = []
        self.tasks: list[asyncio.Task] = []
        self.cache = F.TemplateCache()
        self.exporters: dict[str, Exporter] = {}
        self.states: dict[str, str] = {}
        self.unknown: dict[str, dict] = {}
        self.stats = {"datagrams": 0, "dropped": 0, "bad": 0, "no_template": 0, "flows": 0, "counters": 0}
        self.guard: ReadOnlyGuard | None = None

    def devices(self, config: dict) -> list[str]:
        return [d["id"] for d in config["connection"]["devices"]]

    def device_of(self, address: dict) -> str:
        return address["device"]

    async def validate(self, config: dict) -> list[str]:
        errs = []
        c = config["connection"]
        ids = {d["id"] for d in c["devices"]}
        for d in c["devices"]:
            try:
                _net(d["host"])
            except ValueError:
                errs.append(f"{d['id']}: host '{d['host']}' is not an address or network")
        if c.get("sflow_port") and c.get("sflow_port") == c.get("bind_port", 2055):
            errs.append("sflow_port: the same port as bind_port; leave it out (one port takes every format)")
        for p in config["points"]:
            a, t = p["address"], p["tag_id"]
            if a["device"] not in ids:
                errs.append(f"{t}: unknown device '{a['device']}'")
            for k in ("src", "dst", "host"):
                if k in (a.get("filter") or {}):
                    try:
                        _net(a["filter"][k])
                    except ValueError:
                        errs.append(f"{t}: filter {k} '{a['filter'][k]}' is not an address or network")
            m = a.get("metric")
            if m in TEXT_METRICS and p["data_type"] != "string":
                errs.append(f"{t}: {m} is text: use data_type string")
            if a.get("counter") == "status" and p["data_type"] != "string":
                errs.append(f"{t}: status is text (up / down): use data_type string")
        return errs

    # ---------------------------------------------------------------- lifecycle
    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        self.guard = ReadOnlyGuard("flow", ALLOW["flow"], on_block=lambda r: sink.event("guard.blocked", "critical", f"Blocked {r}", attrs={"request": r}))
        w = config["connection"].get("window_s", 60)
        self.exporters = {d["id"]: Exporter(d, w) for d in config["connection"]["devices"]}
        self.tasks = [asyncio.create_task(self._listen()), asyncio.create_task(self._publish_loop()), asyncio.create_task(self._watchdog())]

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        if config["connection"] != self.config.get("connection"):
            return False
        self.config, self.table = config, table
        return True

    async def stop(self) -> None:
        for t in self.transports:
            t.close()
        self.transports = []
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.tasks = []

    def _ports(self, c: dict) -> list[int]:
        return [c.get("bind_port", 2055)] + ([c["sflow_port"]] if c.get("sflow_port") else [])

    async def _bind(self, c: dict, handler) -> list:
        loop = asyncio.get_running_loop()
        out = []

        class P(asyncio.DatagramProtocol):
            def datagram_received(self, data, addr):
                handler(data, addr[0])
        try:
            for port in self._ports(c):
                tr, _ = await loop.create_datagram_endpoint(P, local_addr=(c.get("bind_address", "0.0.0.0"), port))
                out.append(tr)
        except OSError:
            for tr in out:
                tr.close()
            raise
        return out

    async def _listen(self) -> None:
        c = self.config["connection"]
        delay = 1.0
        while True:
            try:
                self.guard.check("RECEIVE")
                self.transports = await self._bind(c, self.on_datagram)
                self.sink.event("flow.listening", "info", f"Collecting flows on UDP {', '.join(map(str, self._ports(c)))}")
                await asyncio.Event().wait()
            except OSError as exc:
                err = ConnectorError("CONN_REFUSED", f"cannot listen on UDP {self._ports(c)}: {exc.strerror or exc}")
                for d in c["devices"]:
                    self._state(d["id"], "unreachable", err)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 60)

    def _device_for(self, ip: str, dg: F.Datagram | None, devs: list) -> dict | None:
        a = ipaddress.ip_address(ip)
        for d in devs:
            if a not in _net(d["host"]):
                continue
            if "source_id" in d and dg is not None and str(dg.source_id) != str(d["source_id"]):
                continue
            return d
        return None

    def on_datagram(self, data: bytes, ip: str, exporters: dict | None = None, devs: list | None = None) -> None:
        exporters = self.exporters if exporters is None else exporters
        devs = self.config["connection"]["devices"] if devs is None else devs
        self.stats["datagrams"] += 1
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            return
        if not any(a in _net(d["host"]) for d in devs):            # spec 2 rule 4: dropped, counted, never published
            self.stats["dropped"] += 1
            self._unknown(ip, data)
            return
        try:
            dg = F.parse(data, ip, self.cache)
        except (F.FlowError, ValueError, IndexError) as exc:
            self.stats["bad"] += 1
            if self.sink and self.stats["bad"] in (1, 10, 100, 1000):
                self.sink.event("flow.bad_datagram", "low", f"{ip}: {exc}", attrs={"exporter": ip})
            return
        self.stats["no_template"] += dg.no_template
        d = self._device_for(ip, dg, devs)
        if d is None:
            self.stats["dropped"] += 1
            self._unknown(ip, data, dg)
            return
        ex = exporters[d["id"]]
        if d.get("sampling_rate") and dg.kind != "sflow5":
            rate = d["sampling_rate"] / max(dg.sampling, 1)
            for f in dg.flows:
                f.bytes *= rate
                f.packets *= rate
        ex.add(dg, time.time())
        self.stats["flows"] += len(dg.flows)
        self.stats["counters"] += len(dg.counters)
        if exporters is self.exporters and self.sink:
            self._state(d["id"], "connected")

    def _unknown(self, ip: str, data: bytes, dg: F.Datagram | None = None) -> None:
        key = f"{ip}|{dg.source_id}" if dg else ip
        u = self.unknown.setdefault(key, {"count": 0, "host": ip})
        u["count"] += 1
        u["last"] = now_iso()
        if dg:
            u.update(kind=dg.kind, source_id=dg.source_id)
        elif len(data) >= 4:
            v = int.from_bytes(data[:2], "big")
            u["kind"] = {5: "netflow5", 9: "netflow9", 10: "ipfix"}.get(v, "sflow5" if int.from_bytes(data[:4], "big") == 5 else "?")

    def _state(self, dev: str, state: str, exc=None) -> None:
        if self.states.get(dev) != state:
            self.states[dev] = state
            self.sink.device_state(dev, state, exc)
        elif state == "connected":
            self.sink.device_ok(dev)

    async def _publish_loop(self) -> None:
        period = (self.config.get("acquisition") or {}).get("default_scan_ms", 10000) / 1000
        while True:
            await asyncio.sleep(period)
            self.publish()

    def value(self, ex: Exporter, a: dict, now: float, totals: dict):
        if "counter" in a:
            return counter_value(ex.counters.get(a["interface"], []), a["counter"])
        m = a["metric"]
        span = ex.span(now)
        sel = {k: v for k, v in totals.items() if match(k, a.get("filter"))}
        if m in TEXT_METRICS:
            n = a.get("top_n", self.config["connection"].get("top_n", 5))
            return "; ".join(f"{k} {_rate(v)}" for k, v in top(sel, m, span, n)) or "no traffic"
        if m == "conversations":
            return len(sel)
        b = sum(v[0] for v in sel.values())
        if m == "bytes_per_s":
            return b / span
        if m == "bits_per_s":
            return b * 8 / span
        if m == "packets_per_s":
            return sum(v[1] for v in sel.values()) / span
        return sum(v[2] for v in sel.values()) / span

    def publish(self) -> None:
        if not self.table:
            return
        now = time.time()
        for dev, ex in self.exporters.items():
            if ex.last_seen is None or self.states.get(dev) != "connected":
                continue
            totals = ex.totals(now)
            for p in self.table.by_device(dev):
                if not p.enabled:
                    continue
                v = self.value(ex, p.address, now, totals)
                if v is None:
                    self.sink.value(p.tag_id, None, Q.UNCERTAIN, flags=["NO_COUNTERS" if "counter" in p.address else "NO_DATA"])
                    continue
                if p.data_type == "string":
                    self.sink.value(p.tag_id, str(v), Q.GOOD)
                elif isinstance(v, str):
                    self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, flags=["TYPE_MISMATCH"])
                else:
                    self.sink.value(p.tag_id, round(v) if p.data_type in ("int", "enum") else float(v), Q.GOOD)

    async def _watchdog(self) -> None:
        started = time.monotonic()
        while True:
            await asyncio.sleep(1)
            now = time.time()
            for d in self.config["connection"]["devices"]:
                ex = self.exporters[d["id"]]
                limit = d.get("silence_s", 120)
                silent = (now - ex.last_seen) if ex.last_seen else time.monotonic() - started
                if silent > limit and self.states.get(d["id"]) != "unreachable":
                    self._state(d["id"], "unreachable", ConnectorError("TIMEOUT", f"no flow export from {d['host']} for {limit} s"))

    # ---------------------------------------------------------------- admin
    def _summary(self, ex: Exporter) -> dict:
        now = time.time()
        totals = ex.totals(now)
        span = ex.span(now)
        return {"formats": ", ".join(f"{k} ({v})" for k, v in sorted(ex.kinds.items())), "datagrams": ex.datagrams,
                "conversations": len(totals), "bits_per_s": round(sum(v[0] for v in totals.values()) * 8 / span),
                "sampling": ex.sampling, "interfaces": sorted(ex.counters), "top_conversations": [f"{k} {_rate(v)}" for k, v in top(totals, "top_conversations", span, 3)]}

    async def test_connection(self, config: dict) -> dict:
        t0 = time.monotonic()
        c = config["connection"]
        if self.transports:
            exs = self.exporters
        else:
            exs = {d["id"]: Exporter(d, c.get("window_s", 60)) for d in c["devices"]}
            try:
                trs = await self._bind(c, lambda data, ip: self.on_datagram(data, ip, exs, c["devices"]))
            except OSError as exc:
                err = {"code": "CONN_REFUSED", "message": f"cannot listen on UDP {self._ports(c)}: {exc.strerror or exc}"}
                return {"devices": [{"id": d["id"], "ok": False, "error": err, "latency_ms": 0} for d in c["devices"]]}
            try:
                end = time.monotonic() + c.get("test_listen_s", 10)
                while time.monotonic() < end and not all(e.flows or e.counters for e in exs.values()):
                    await asyncio.sleep(0.2)
            finally:
                for tr in trs:
                    tr.close()
        out = []
        for d in c["devices"]:
            ex = exs.get(d["id"])
            e = {"id": d["id"], "latency_ms": round((time.monotonic() - t0) * 1000, 1)}
            if ex is None or ex.last_seen is None:
                seen = ", ".join(f"{u['host']} ({u.get('kind', '?')}, source {u.get('source_id', '?')})" for u in self.unknown.values())
                e.update(ok=False, error={"code": "TIMEOUT", "message": f"nothing from {d['host']} on UDP {', '.join(map(str, self._ports(c)))}"
                                                                        f"{' (others that sent: ' + seen + ')' if seen else ''}"})
            else:
                e.update(ok=True, info=self._summary(ex))
            out.append(e)
        return {"devices": out}

    async def browse(self, args: dict) -> dict:
        cfg = args.get("config") or self.config
        path = args.get("path") or ""
        devs = {d["id"]: d for d in cfg["connection"]["devices"]}
        if not path:
            items = [{"path": d["id"], "name": d.get("name") or d["id"], "kind": "folder", "has_children": True,
                      "info": {"host": d["host"], **(self._summary(self.exporters[d["id"]]) if d["id"] in self.exporters and self.exporters[d["id"]].last_seen else {"heard": False})}}
                     for d in devs.values()]
            for key, u in sorted(self.unknown.items()):
                items.append({"path": f"unknown:{key}", "name": f"Exporter {u['host']}{' · source ' + str(u['source_id']) if 'source_id' in u else ''} (not configured)",
                              "kind": "folder", "has_children": False, "info": {"found": True, **u},
                              "device_entry": {"id": "exporter-" + u["host"].replace(".", "-").replace(":", "-") + (f"-{u['source_id']}".replace(".", "-") if "source_id" in u else ""),
                                               "name": f"Exporter {u['host']}", "host": u["host"], **({"source_id": u["source_id"]} if "source_id" in u else {})}})
            return {"items": items}
        ex = self.exporters.get(path)
        if path not in devs:
            raise ConnectorError("ADDR_INVALID", f"unknown device '{path}'")
        now = time.time()
        totals = ex.totals(now) if ex else {}
        items = []
        for m, n in {**RATE_METRICS, **COUNT_METRICS, **TEXT_METRICS}.items():
            v = self.value(ex, {"metric": m}, now, totals) if ex and ex.last_seen else None
            items.append({"path": f"{path}/{m}", "name": n, "kind": "variable", "has_children": False, "data_type": "string" if m in TEXT_METRICS else "float",
                          "address": {"device": path, "metric": m}, "info": {**({"sample": round(v, 3) if isinstance(v, float) else v} if v is not None else {}),
                                                                            **({"unit": {"bytes_per_s": "B/s", "bits_per_s": "bit/s", "packets_per_s": "1/s", "flows_per_s": "1/s"}[m]} if m in RATE_METRICS else {})}})
        span = ex.span(now) if ex else 1
        for name, bps in (top(totals, "top_ports", span, 8) if totals else []):
            proto, _, port = name.partition("/")
            flt = {"protocol": proto, **({"port": int(port)} if port.isdigit() else {})}
            items.append({"path": f"{path}/service/{name}", "name": f"Traffic of {name}", "kind": "variable", "has_children": False, "data_type": "float",
                          "address": {"device": path, "metric": "bits_per_s", "filter": flt}, "info": {"unit": "bit/s", "sample": round(bps)}})
        for ifx in sorted(ex.counters if ex else []):
            for cn, (n, unit) in COUNTERS.items():
                v = counter_value(ex.counters[ifx], cn)
                items.append({"path": f"{path}/if{ifx}/{cn}", "name": f"Interface {ifx} · {n}", "kind": "variable", "has_children": False,
                              "data_type": "string" if cn == "status" else "float", "address": {"device": path, "interface": ifx, "counter": cn},
                              "info": {**({"unit": unit} if unit else {}), **({"sample": round(v, 3) if isinstance(v, float) else v} if v is not None else {})}})
        return {"items": items}

    async def read_now(self, args: dict) -> dict:
        wanted = [(t, self.table.points[t].address, self.table.points[t].data_type) for t in args.get("tag_ids") or [] if self.table and t in self.table.points]
        wanted += [(None, a["address"], a.get("data_type", "float")) for a in args.get("addresses") or []]
        now = time.time()
        out = []
        for t, a, dtp in wanted:
            ex = self.exporters.get(a.get("device"))
            v = self.value(ex, a, now, ex.totals(now)) if ex and ex.last_seen else None
            res = {"v": None, "q": Q.UNCERTAIN, "f": ["NO_DATA"]} if v is None else \
                {"v": str(v) if dtp == "string" else round(v) if dtp in ("int", "enum") else float(v), "q": Q.GOOD} if not (isinstance(v, str) and dtp != "string") else \
                {"v": None, "q": Q.BAD_CONFIG_ERROR, "f": ["TYPE_MISMATCH"]}
            out.append({**res, "ts": now_iso(), **({"t": t} if t else {"address": a})})
        return {"values": out}

    async def diagnostics(self) -> dict:
        return {**self.stats, "templates": len(self.cache), "unknown_exporters": len(self.unknown),
                "exporters": {k: {"datagrams": e.datagrams, "flows": e.flows, "formats": e.kinds} for k, e in self.exporters.items()}}
