"""Public transport connector (spec OSS-DAQ-CON-001 section 15.49): real-time data of bus, tram, metro and rail
operators — GTFS Realtime feeds (vehicle positions, trip updates, service alerts; protocol buffers) and SIRI
(Vehicle Monitoring, Estimated Timetable, Stop Monitoring, Situation Exchange; XML).

Points follow a vehicle, a trip (or one of its stops), a route (vehicles in service, mean and maximum delay,
alerts, cancelled trips), a stop (seconds to the next arrival) or the feed itself; service alerts become events
when they start, change or end. Read-only (spec 12 rule 11): HTTP GET, and for SIRI request/response servers a
ServiceRequest — never a SubscriptionRequest, a CheckStatus answer or any other message.
"""
from __future__ import annotations

import asyncio
import base64
import random
import ssl
import time
import urllib.parse

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso
from opcare_connector_sdk import http
from opcare_connector_sdk.records import coerce, parse_time

from . import model as M
from . import siri as S


class Feed:
    def __init__(self, f: dict):
        self.cfg = f
        self.id, self.url = f["id"], f["url"]
        self.snap: dict | None = None
        self.etag = self.modified = None
        self.fetched = None
        self.bytes = 0
        self.known: dict[str, tuple] = {}


class TransitConnector(Connector):
    type = "transit"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.tasks: list[asyncio.Task] = []
        self.feeds: dict[str, Feed] = {}
        self.state: dict[str, str] = {}
        self.sent: dict[str, tuple] = {}
        self.stats = {"requests": 0, "not_modified": 0, "snapshots": 0, "values": 0, "events": 0, "errors": 0}
        self.guard = ReadOnlyGuard("transit", ALLOW["transit"])

    def devices(self, config: dict) -> list[str]:
        return [f["id"] for f in config["connection"]["feeds"]]

    def device_of(self, address: dict) -> str:
        return address.get("feed") or self._default_feed

    @property
    def _default_feed(self) -> str:
        return self.config["connection"]["feeds"][0]["id"] if self.config else ""

    async def validate(self, config: dict) -> list[str]:
        c, errs = config["connection"], []
        ids = [f["id"] for f in c["feeds"]]
        if len(set(ids)) != len(ids):
            errs.append("connection/feeds: two feeds with the same id")
        for f in c["feeds"]:
            if f.get("siri_request") and f.get("format", "auto") == "gtfs-rt":
                errs.append(f"connection/feeds/{f['id']}: a SIRI request on a GTFS Realtime feed")
        for p in config["points"]:
            if p["address"].get("feed") and p["address"]["feed"] not in ids:
                errs.append(f"{p['tag_id']}: unknown feed '{p['address']['feed']}'")
        return errs

    # ---------------------------------------------------------------- fetching
    def _ssl(self, c: dict) -> ssl.SSLContext:
        ctx = ssl.create_default_context()
        t = c.get("tls") or {}
        if t.get("ca_cert_ref"):
            ctx.load_verify_locations(cadata=self.secret(t["ca_cert_ref"]))
        if t.get("insecure_skip_verify"):
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        return ctx

    def _request(self, c: dict, feed: Feed) -> tuple[str, str, dict, bytes | None]:
        url = feed.url
        h = {"Accept": "application/x-protobuf, application/xml, text/xml, */*", "Accept-Encoding": "gzip, deflate"}
        a = c.get("auth", "none")
        if a == "basic":
            h["Authorization"] = "Basic " + base64.b64encode(f"{c['username']}:{self.secret(c['password_ref']).strip()}".encode()).decode()
        elif a == "bearer":
            h["Authorization"] = "Bearer " + self.secret(c["token_ref"]).strip()
        elif a == "header":
            h[c["header_name"]] = self.secret(c["header_value_ref"]).strip()
        elif a == "query":
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode({c["query_name"]: self.secret(c["query_value_ref"]).strip()})
        sr = feed.cfg.get("siri_request")
        if sr:
            self.guard.check("SIRI_REQUEST")
            h["Content-Type"] = "application/xml"
            return "POST", url, h, S.service_request(sr["type"], sr.get("requestor", "opcare"), sr.get("stop"), sr.get("line"))
        self.guard.check("GET")
        return "GET", url, h, None

    async def _fetch(self, c: dict, feed: Feed, conditional: bool = True) -> bool:
        method, url, h, body = self._request(c, feed)
        if conditional and method == "GET" and feed.etag:
            h["If-None-Match"] = feed.etag
        if conditional and method == "GET" and feed.modified:
            h["If-Modified-Since"] = feed.modified
        r = await http.request(method, url, h, body, self._ssl(c) if url.startswith("https:") else None, c.get("timeout_ms", 20000) / 1000,
                               limit=c.get("max_bytes", 64 * 2 ** 20))
        self.stats["requests"] += 1
        feed.fetched = now_iso()
        if r.status == 304:
            self.stats["not_modified"] += 1
            return False
        if r.status in (401, 403):
            raise ConnectorError("AUTH_FAILED", f"{feed.id}: HTTP {r.status} {r.reason}")
        if r.status == 404:
            raise ConnectorError("ADDR_INVALID", f"{feed.id}: HTTP 404 — no feed at {feed.url.split('?')[0]}")
        if r.status == 429:
            raise ConnectorError("DEVICE_BUSY", f"{feed.id}: HTTP 429 — the operator limits the request rate; poll less often")
        if r.status != 200:
            raise ConnectorError("PROTOCOL_ERROR", f"{feed.id}: HTTP {r.status} {r.reason}")
        data = r.body
        if data[:2] == b"\x1f\x8b" or "gzip" in r.headers.get("content-encoding", ""):
            import gzip
            try:
                data = gzip.decompress(data)
            except OSError as exc:
                raise ConnectorError("PROTOCOL_ERROR", f"{feed.id}: bad gzip: {exc}") from None
        feed.bytes = len(data)
        fmt = feed.cfg.get("format", "auto")
        if fmt == "auto":
            head = data.lstrip()[:1]
            fmt = "siri" if head == b"<" else "gtfs-rt"
        lang = c.get("lang")
        snap = M.from_siri(data, lang) if fmt == "siri" else M.from_gtfsrt(data, lang)
        feed.snap = M.merge(feed.snap, snap)
        feed.etag, feed.modified = r.headers.get("etag"), r.headers.get("last-modified")
        self.stats["snapshots"] += 1
        return True

    # ---------------------------------------------------------------- lifecycle
    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        self.guard = ReadOnlyGuard("transit", ALLOW["transit"], on_block=lambda r: sink.event(
            "guard.blocked", "critical", f"Blocked transit request {r}", attrs={"request": r}))
        self.feeds = {f["id"]: Feed(f) for f in config["connection"]["feeds"]}
        self.tasks = [asyncio.create_task(self._run(f)) for f in self.feeds.values()]

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        return False

    async def stop(self) -> None:
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.tasks = []

    def _set_state(self, fid: str, state: str, exc=None) -> None:
        if self.state.get(fid) != state:
            self.state[fid] = state
            self.sink.device_state(fid, state, exc)
        elif state == "connected":
            self.sink.device_ok(fid)

    def _points(self, fid: str) -> list:
        return [p for p in self.table.points.values() if (p.address.get("feed") or self._default_feed) == fid]

    def _period(self, fid: str) -> float:
        ms = min([p.scan_ms for p in self._points(fid)] or [self.config["acquisition"].get("default_scan_ms", 30000)])
        return max(ms, 1000) / 1000

    async def _run(self, feed: Feed) -> None:
        delay, first = 2.0, True
        while True:
            try:
                changed = await self._fetch(self.config["connection"], feed)
                self._set_state(feed.id, "connected")
                self._publish(feed, changed or first, first)
                first = False
                delay = 2.0
                await asyncio.sleep(self._period(feed.id) * random.uniform(0.98, 1.02))
            except asyncio.CancelledError:
                raise
            except Exception as exc:                                    # noqa: BLE001 — never let the loop die
                if not isinstance(exc, ConnectorError):
                    exc = ConnectorError("INTERNAL", f"{type(exc).__name__}: {exc}")
                self.stats["errors"] += 1
                self._set_state(feed.id, "unreachable", exc)
                for p in self._points(feed.id):
                    self._emit(p, None, Q.BAD_COMM_FAILURE, [exc.code], None)
                await asyncio.sleep(min(delay, self._period(feed.id)) * random.uniform(0.8, 1.2))
                delay = min(delay * 2, 300.0)

    # ---------------------------------------------------------------- values and events
    def _emit(self, p, v, q, flags, ts) -> None:
        key = (v, q, tuple(flags), ts)
        if self.sent.get(p.tag_id) == key:
            return
        self.sent[p.tag_id] = key
        self.stats["values"] += 1
        self.sink.value(p.tag_id, v, q, ts=ts, flags=flags)

    def value_of(self, snap: dict | None, a: dict, data_type: str) -> tuple:
        v, err = M.value(snap, a)
        ts = None
        if snap:
            if "vehicle" in a and a["vehicle"] in snap["vehicles"]:
                ts = snap["vehicles"][a["vehicle"]].get("ts")
            ts = parse_time(ts or snap.get("time"))
        if err:
            q = Q.BAD_COMM_FAILURE if err == "NO_FEED" else Q.BAD_CONFIG_ERROR if err == "ADDR_INVALID" else Q.BAD
            return None, q, [err], ts
        if a.get("field") in ("arrival", "departure") and isinstance(v, (int, float)) and data_type == "string":
            v = parse_time(v)
        try:
            return coerce(v, data_type), Q.GOOD, [], ts
        except (TypeError, ValueError):
            return None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"], ts

    def _publish(self, feed: Feed, changed: bool, first: bool) -> None:
        for p in self._points(feed.id):                 # stop countdowns and ages move even when the feed did not change
            v, q, f, ts = self.value_of(feed.snap, p.address, p.data_type)
            self._emit(p, v, q, f, ts)
        if changed and feed.snap and self.config["connection"].get("alert_events", True):
            self._alert_events(feed, first)

    def _alert_events(self, feed: Feed, first: bool) -> None:
        now, seen, sent = time.time(), {}, 0
        limit = self.config["connection"].get("max_events_per_poll", 100)
        for aid, a in feed.snap["alerts"].items():
            active = M.alert_active(a, now)
            sig = (a.get("version"), a.get("header"), a.get("effect"), tuple(a["periods"]), active)
            seen[aid] = sig
            old = feed.known.get(aid)
            if old == sig or sent >= limit or (first and not active):
                continue
            change = "new" if old is None else "ended" if not active else "updated"
            what = a.get("header") or (a.get("effect") or "service alert").replace("_", " ").lower()
            routes = ", ".join(a["routes"][:8])
            self.sink.event("transit.alert", "info" if change == "ended" else a.get("severity") or "low",
                            (f"{what}" + (f" (routes {routes})" if routes else ""))[:1000], device=feed.id,
                            attrs={k: v for k, v in {"change": change, "alert_id": aid, "cause": a.get("cause"), "effect": a.get("effect"),
                                                     "routes": ",".join(a["routes"]) or None, "stops": ",".join(a["stops"][:50]) or None,
                                                     "description": (a.get("description") or "")[:500] or None}.items() if v is not None})
            self.stats["events"] += 1
            sent += 1
        for aid in set(feed.known) - set(seen):
            if sent < limit:
                self.sink.event("transit.alert", "info", f"Service alert {aid} withdrawn", device=feed.id, attrs={"change": "ended", "alert_id": aid})
                self.stats["events"] += 1
                sent += 1
        feed.known = seen

    # ---------------------------------------------------------------- admin
    async def _snap(self, config: dict, fid: str) -> Feed:
        own = config is self.config or config.get("connection") == self.config.get("connection")
        if own and fid in self.feeds and self.feeds[fid].snap is not None:
            return self.feeds[fid]
        f = Feed(next(x for x in config["connection"]["feeds"] if x["id"] == fid))
        await self._fetch(config["connection"], f, conditional=False)
        return f

    async def test_connection(self, config: dict) -> dict:
        out = []
        for fc in config["connection"]["feeds"]:
            t0 = time.monotonic()
            try:
                f = Feed(fc)
                await self._fetch(config["connection"], f, conditional=False)
            except ConnectorError as exc:
                out.append({"id": fc["id"], "ok": False, "latency_ms": round((time.monotonic() - t0) * 1000, 1), "error": exc.as_dict()})
                continue
            s = f.snap
            info = {"format": "GTFS Realtime" if s["format"] == "gtfs-rt" else "SIRI " + "/".join(sorted(k.upper() for k in s.get("kinds", []))),
                    "entities": s["entities"], "vehicles": len(s["vehicles"]), "trips": len(s["trips"]),
                    "alerts": sum(1 for a in s["alerts"].values() if M.alert_active(a, time.time())), "size_kb": round(f.bytes / 1024),
                    "age_s": round(time.time() - s["time"]) if s.get("time") else None}
            if s.get("producer"):
                info["producer"] = s["producer"]
            pts = [x for x in config["points"] if (x["address"].get("feed") or config["connection"]["feeds"][0]["id"]) == fc["id"]]
            if pts:
                info["points_found"] = f"{sum(1 for x in pts if M.value(s, x['address'])[1] is None)} of {len(pts)}"
            out.append({"id": fc["id"], "ok": True, "latency_ms": round((time.monotonic() - t0) * 1000, 1), "info": info})
        return {"devices": out}

    async def read_now(self, args: dict) -> dict:
        out = []
        for tag in args.get("tag_ids", []):
            p = self.table.points.get(tag) if self.table else None
            if p is None:
                raise ConnectorError("POINT_NOT_FOUND", f"unknown tag {tag}")
            f = self.feeds.get(p.address.get("feed") or self._default_feed)
            v, q, _, ts = self.value_of(f.snap if f else None, p.address, p.data_type)
            out.append({"t": tag, "v": v, "q": q, "ts": ts or now_iso()})
        for item in args.get("addresses", []):
            a = item["address"]
            f = self.feeds.get(a.get("feed") or self._default_feed)
            v, q, _, ts = self.value_of(f.snap if f else None, a, item["data_type"])
            out.append({"address": a, "v": v, "q": q, "ts": ts or now_iso()})
        return {"values": out}

    async def browse(self, args: dict) -> dict:
        cfg = args.get("config") or self.config
        feeds = cfg["connection"]["feeds"]
        path = args.get("path") or ""
        if not path:
            return {"items": [{"path": f["id"], "name": f.get("name") or f["id"], "kind": "folder", "has_children": True} for f in feeds]}
        fid, _, sub = path.partition("/")
        if fid not in {f["id"] for f in feeds}:
            raise ConnectorError("ADDR_INVALID", f"unknown feed '{fid}'")
        s = (await self._snap(cfg, fid)).snap
        fa = {} if fid == feeds[0]["id"] else {"feed": fid}
        limit = args.get("max_items", 500)

        def var(p, name, addr, dt, sample, unit=None):
            return {"path": p, "name": name, "kind": "variable", "has_children": False, "data_type": dt, "address": {**fa, **addr},
                    "info": {"sample": "—" if sample is None else str(sample)[:120], **({"unit": unit} if unit else {})}}
        if not sub:
            routes = sorted({x.get("route") for x in list(s["vehicles"].values()) + list(s["trips"].values()) if x.get("route")})
            stops = sorted({sid for t in s["trips"].values() for sid in t["stops"]})
            items = [{"path": f"{fid}/routes", "name": f"Routes ({len(routes)})", "kind": "folder", "has_children": bool(routes)},
                     {"path": f"{fid}/vehicles", "name": f"Vehicles ({len(s['vehicles'])})", "kind": "folder", "has_children": bool(s["vehicles"])},
                     {"path": f"{fid}/stops", "name": f"Stops with predictions ({len(stops)})", "kind": "folder", "has_children": bool(stops)},
                     {"path": f"{fid}/trips", "name": f"Trips ({len(s['trips'])})", "kind": "folder", "has_children": bool(s["trips"])}]
            items += [var(f"{fid}#{k}", f"Feed: {k}" + (" (s since the feed was made)" if k == "age" else ""), {"summary": k}, "int",
                          M.value(s, {"summary": k})[0], "s" if k == "age" else None) for k in M.SUMMARY_FIELDS]
            items.append(var(f"{fid}#alerts", "Active service alerts", {"alerts": "active"}, "int", M.value(s, {"alerts": "active"})[0]))
            return {"items": items}
        kind, _, key = sub.partition("/")
        unit = {"delay": "s", "mean_delay": "s", "max_delay": "s", "speed": "m/s", "bearing": "°", "next_arrival": "s", "age": "s"}
        num = {"lat", "lon", "bearing", "speed", "delay", "mean_delay", "max_delay", "vehicles", "alerts", "canceled_trips", "next_arrival",
               "arrivals_next_hour", "age", "arrival", "departure"}
        if kind in ("routes", "vehicles", "stops", "trips") and not key:
            if kind == "routes":
                keys = sorted({x.get("route") for x in list(s["vehicles"].values()) + list(s["trips"].values()) if x.get("route")})
            elif kind == "stops":
                keys = sorted({sid for t in s["trips"].values() for sid in t["stops"]})
            else:
                keys = sorted(s[kind])
            items = [{"path": f"{fid}/{kind}/{k}", "name": k + (f" · route {s['vehicles'][k].get('route')}" if kind == "vehicles" and s["vehicles"][k].get("route") else ""),
                      "kind": "folder", "has_children": True} for k in keys[:limit]]
            return {"items": items, **({"note": f"{len(keys)} {kind}; the first {limit} are listed"} if len(keys) > limit else {})}
        if kind in ("routes", "vehicles", "stops", "trips") and key:
            fld = {"routes": M.ROUTE_FIELDS, "vehicles": M.VEHICLE_FIELDS, "stops": M.STOP_FIELDS, "trips": M.TRIP_FIELDS}[kind]
            ak = {"routes": "route", "vehicles": "vehicle", "stops": "stop", "trips": "trip"}[kind]
            items = []
            for f in fld:
                addr = {ak: key, "field": f}
                items.append(var(f"{fid}/{kind}/{key}#{f}", f.replace("_", " "), addr, "float" if f in num else "string", M.value(s, addr)[0], unit.get(f)))
            if kind == "trips":
                for sid in list(s["trips"][key]["stops"])[:50] if key in s["trips"] else []:
                    addr = {"trip": key, "stop": sid, "field": "delay"}
                    items.append(var(f"{fid}/trips/{key}/{sid}", f"delay at stop {sid}", addr, "float", M.value(s, addr)[0], "s"))
            if kind == "routes":
                items.append(var(f"{fid}/routes/{key}#alerts-active", "active alerts", {"alerts": "active", "route": key}, "int",
                                 M.value(s, {"alerts": "active", "route": key})[0]))
            return {"items": items}
        raise ConnectorError("ADDR_INVALID", f"no '{sub}' in feed {fid}")

    async def diagnostics(self) -> dict:
        return {**self.stats, "feeds": {f.id: {"format": f.snap["format"] if f.snap else None, "fetched": f.fetched, "bytes": f.bytes,
                                               "vehicles": len(f.snap["vehicles"]) if f.snap else 0, "trips": len(f.snap["trips"]) if f.snap else 0,
                                               "alerts": len(f.snap["alerts"]) if f.snap else 0} for f in self.feeds.values()}}
