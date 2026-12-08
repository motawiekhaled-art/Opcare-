"""DATEX II connector (spec OSS-DAQ-CON-001 section 15.48): road traffic and travel information from traffic
centres and national access points — measured data (flow, speed, occupancy per site and lane), elaborated data
(travel times, traffic status), measurement site tables, situations (accidents, roadworks, congestion) and VMS
(message signs), in DATEX II v2 (CEN/TS 16157) and v3 (EN 16157).

Each source reads one or more feeds by HTTP GET (gzip and deflate, conditional requests with ETag and
If-Modified-Since). Values keep the publisher's measurement times; situations become events when they start, change
or end. Read-only (spec 12 rule 11): GET only — no SOAP push endpoint, subscription or feedback is ever sent.
"""
from __future__ import annotations

import asyncio
import base64
import random
import ssl
import statistics
import time

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso
from opcare_connector_sdk import http
from opcare_connector_sdk.records import coerce, parse_time

from . import model as M

AGG_DEFAULT = {"flow": "sum", "speed": "mean", "occupancy": "mean", "concentration": "mean"}


class Feed:
    def __init__(self, fid: str, url: str):
        self.id, self.url = fid, url
        self.pub: M.Publication | None = None
        self.etag = self.modified = None
        self.fetched = self.changed = None
        self.bytes = 0
        self.known: dict[str, tuple[str, str]] = {}      # situation record id -> (version, situation id)


class Datex2Connector(Connector):
    type = "datex2"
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
        self.stats = {"requests": 0, "not_modified": 0, "publications": 0, "values": 0, "events": 0, "errors": 0}
        self.guard = ReadOnlyGuard("datex2", ALLOW["datex2"])

    # ---------------------------------------------------------------- configuration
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
        a = c.get("auth", "none")
        if a == "basic" and not (c.get("username") and c.get("password_ref")):
            errs.append("connection: auth 'basic' needs username and password_ref")
        if a == "bearer" and not c.get("token_ref"):
            errs.append("connection: auth 'bearer' needs token_ref")
        if a == "header" and not (c.get("header_name") and c.get("header_value_ref")):
            errs.append("connection: auth 'header' needs header_name and header_value_ref")
        for p in config["points"]:
            f = p["address"].get("feed")
            if f and f not in ids:
                errs.append(f"{p['tag_id']}: unknown feed '{f}'")
        return errs

    def _ssl(self, c: dict) -> ssl.SSLContext:
        ctx = ssl.create_default_context()
        t = c.get("tls") or {}
        if t.get("ca_cert_ref"):
            ctx.load_verify_locations(cadata=self.secret(t["ca_cert_ref"]))
        if t.get("client_cert_ref") and t.get("client_key_ref"):        # national access points that require a client certificate
            import os
            import tempfile
            with tempfile.TemporaryDirectory() as d:
                cp, kp = os.path.join(d, "c.pem"), os.path.join(d, "k.pem")
                with open(cp, "w") as fh:
                    fh.write(self.secret(t["client_cert_ref"]))
                with open(kp, "w") as fh:
                    fh.write(self.secret(t["client_key_ref"]))
                os.chmod(kp, 0o600)
                ctx.load_cert_chain(cp, kp)
        if t.get("insecure_skip_verify"):
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        return ctx

    def _headers(self, c: dict) -> dict:
        h = {"Accept": "application/xml, text/xml, */*", "Accept-Encoding": "gzip, deflate"}
        a = c.get("auth", "none")
        if a == "basic":
            h["Authorization"] = "Basic " + base64.b64encode(f"{c['username']}:{self.secret(c['password_ref']).strip()}".encode()).decode()
        elif a == "bearer":
            h["Authorization"] = "Bearer " + self.secret(c["token_ref"]).strip()
        elif a == "header":
            h[c["header_name"]] = self.secret(c["header_value_ref"]).strip()
        return h

    # ---------------------------------------------------------------- fetching
    async def _fetch(self, c: dict, feed: Feed, conditional: bool = True) -> bool:
        """GET the feed -> True when a new publication was parsed, False when unchanged (304)."""
        self.guard.check("GET")
        h = self._headers(c)
        if conditional and feed.etag:
            h["If-None-Match"] = feed.etag
        if conditional and feed.modified:
            h["If-Modified-Since"] = feed.modified
        timeout = c.get("timeout_ms", 30000) / 1000
        r = await http.request("GET", feed.url, h, None, self._ssl(c) if feed.url.startswith("https:") else None, timeout,
                               limit=c.get("max_bytes", 64 * 2 ** 20))
        self.stats["requests"] += 1
        feed.fetched = now_iso()
        if r.status == 304:
            self.stats["not_modified"] += 1
            return False
        if r.status in (401, 403):
            raise ConnectorError("AUTH_FAILED", f"{feed.id}: HTTP {r.status} {r.reason}")
        if r.status == 404:
            raise ConnectorError("ADDR_INVALID", f"{feed.id}: HTTP 404 — no publication at {feed.url}")
        if r.status != 200:
            raise ConnectorError("PROTOCOL_ERROR", f"{feed.id}: HTTP {r.status} {r.reason}")
        body = M.unpack(r.body, r.headers.get("content-encoding", ""))
        feed.bytes = len(body)
        feed.pub = M.parse(body, c.get("lang"))
        feed.etag, feed.modified = r.headers.get("etag"), r.headers.get("last-modified")
        feed.changed = now_iso()
        self.stats["publications"] += 1
        return True

    # ---------------------------------------------------------------- lifecycle
    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        self.guard = ReadOnlyGuard("datex2", ALLOW["datex2"], on_block=lambda r: sink.event(
            "guard.blocked", "critical", f"Blocked DATEX II {r}", attrs={"request": r}))
        self.feeds = {f["id"]: Feed(f["id"], f["url"]) for f in config["connection"]["feeds"]}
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
        pts = self._points(fid)
        ms = min([p.scan_ms for p in pts] or [self.config["acquisition"].get("default_scan_ms", 60000)])
        return max(ms, 1000) / 1000

    async def _run(self, feed: Feed) -> None:
        delay = 2.0
        first = True
        while True:
            try:
                changed = await self._fetch(self.config["connection"], feed)
                self._set_state(feed.id, "connected")
                if changed or first:
                    self._publish(feed, initial=first)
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

    def value_of(self, pub: M.Publication | None, a: dict, data_type: str) -> tuple:
        """(value, quality, flags, ts) of one address in one publication."""
        if pub is None:
            return None, Q.BAD_COMM_FAILURE, ["NO_PUBLICATION"], None
        if "site" in a:
            site = pub.sites.get(a["site"])
            if site is None:
                return None, Q.BAD_CONFIG_ERROR, ["SITE_NOT_FOUND"], None
            vals = [v for v in site.values if (a.get("index") is None or v.index == str(a["index"]))
                    and (a.get("quantity") is None or v.quantity == a["quantity"])]
            if not vals:
                return None, Q.BAD_CONFIG_ERROR, ["VALUE_NOT_FOUND"], None
            ts = parse_time(vals[0].time or site.time)
            good = [v for v in vals if not v.error and v.value is not None]
            if not good:
                return None, Q.BAD, ["DATA_ERROR"], ts
            agg = a.get("aggregate") or (AGG_DEFAULT.get(vals[0].quantity, "first") if a.get("index") is None else "first")
            nums = [v.value for v in good if isinstance(v.value, (int, float))]
            if agg == "first" or not nums:
                raw = good[0].value
            else:
                raw = {"sum": sum, "mean": statistics.fmean, "min": min, "max": max}[agg](nums)
                raw = round(raw, 3) if isinstance(raw, float) else raw
            q, flags = (Q.GOOD, []) if len(good) == len(vals) else (Q.UNCERTAIN, ["PARTIAL"])
            try:
                return coerce(raw, data_type), q, flags, ts
            except (TypeError, ValueError):
                return None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"], ts
        if "situation" in a:
            if pub.kind != "situation":
                return None, Q.BAD_CONFIG_ERROR, ["NOT_A_SITUATION_FEED"], None
            now = now_iso()
            recs = [r for s in pub.situations for r in s.records if not a.get("record_type") or r.type == a["record_type"]]
            active = [r for r in recs if M.record_active(r, now)]
            f = a["situation"]
            raw = len(active) if f == "active" else len(recs) if f == "count" else \
                max((["info", "low", "medium", "high", "critical"].index(M.severity(r.severity)) for r in active), default=0)
            return coerce(raw, data_type), Q.GOOD, [], parse_time(pub.time)
        if "vms_unit" in a:
            sign = pub.signs.get((a["vms_unit"], str(a.get("vms", 1))))
            if sign is None:
                return None, Q.BAD_CONFIG_ERROR, ["VMS_NOT_FOUND"], None
            raw = sign.text if a.get("field", "text") == "text" else sign.working
            if raw is None:
                return None, Q.BAD, ["NOT_REPORTED"], parse_time(sign.time or pub.time)
            return coerce(raw, data_type), Q.GOOD, [], parse_time(sign.time or pub.time)
        return None, Q.BAD_CONFIG_ERROR, ["ADDR_INVALID"], None

    def _publish(self, feed: Feed, initial: bool) -> None:
        for p in self._points(feed.id):
            v, q, f, ts = self.value_of(feed.pub, p.address, p.data_type)
            self._emit(p, v, q, f, ts)
        if feed.pub and feed.pub.kind == "situation" and self.config["connection"].get("situation_events", True):
            self._situation_events(feed, initial)

    def _situation_events(self, feed: Feed, initial: bool) -> None:
        now, seen, sent = now_iso(), {}, 0
        limit = self.config["connection"].get("max_events_per_poll", 200)
        for s in feed.pub.situations:
            for r in s.records:
                seen[r.id] = (r.version, s.id)
                old = feed.known.get(r.id)
                if old and old[0] == r.version:
                    continue
                if initial and not M.record_active(r, now):
                    continue
                if sent >= limit:
                    continue
                change = "new" if old is None else "updated"
                self._event(feed, s, r, change)
                sent += 1
        for rid, (ver, sid) in list(feed.known.items()):
            if rid not in seen and sent < limit:
                self.sink.event("datex2.situation", "info", f"Situation record {rid} ended (no longer published)", device=feed.id,
                                attrs={"change": "ended", "record_id": rid, "situation_id": sid, "version": ver})
                self.stats["events"] += 1
                sent += 1
        feed.known = seen

    def _event(self, feed: Feed, s: M.Situation, r: M.Record, change: str) -> None:
        what = M.decode_name(r.type)
        where = r.detail.get("roadNumber") or r.detail.get("roadName")
        msg = f"{what.capitalize()}{f' on {where}' if where else ''}" + (f": {r.comment}" if r.comment else "")
        attrs = {"change": change, "situation_id": s.id, "record_id": r.id, "version": r.version, "record_type": r.type,
                 "validity": r.status, "start": r.start, "end": r.end, "severity": r.severity or s.severity, **r.detail}
        self.sink.event("datex2.situation", M.severity(r.severity or s.severity), msg[:1000], device=feed.id,
                        attrs={k: v for k, v in attrs.items() if v is not None})
        self.stats["events"] += 1

    # ---------------------------------------------------------------- admin
    async def _tmp(self, config: dict, fid: str | None = None) -> list[Feed]:
        own = config is self.config or config.get("connection") == self.config.get("connection")
        out = []
        for f in config["connection"]["feeds"]:
            if fid and f["id"] != fid:
                continue
            feed = self.feeds.get(f["id"]) if own and f["id"] in self.feeds and self.feeds[f["id"]].pub else None
            if feed is None:
                feed = Feed(f["id"], f["url"])
                await self._fetch(config["connection"], feed, conditional=False)
            out.append(feed)
        return out

    async def test_connection(self, config: dict) -> dict:
        out = []
        for f in config["connection"]["feeds"]:
            t0 = time.monotonic()
            feed = Feed(f["id"], f["url"])
            try:
                await self._fetch(config["connection"], feed, conditional=False)
            except ConnectorError as exc:
                out.append({"id": f["id"], "ok": False, "latency_ms": round((time.monotonic() - t0) * 1000, 1), "error": exc.as_dict()})
                continue
            p = feed.pub
            info = {"publication": p.raw_type or p.kind, "datex": f"v{p.version}", "published": p.time, "creator": p.creator,
                    "size_kb": round(feed.bytes / 1024)}
            if p.kind in ("measured", "elaborated"):
                info["sites"] = len(p.sites)
                info["values"] = sum(len(s.values) for s in p.sites.values())
                info["errors"] = sum(1 for s in p.sites.values() for v in s.values if v.error)
            elif p.kind == "situation":
                now = now_iso()
                info["situations"] = len(p.situations)
                info["active_records"] = sum(1 for s in p.situations for r in s.records if M.record_active(r, now))
            elif p.kind == "vms":
                info["signs"] = len(p.signs)
            elif p.kind == "sitetable":
                info["measurement_sites"] = len(p.table)
            pts = [x for x in config["points"] if (x["address"].get("feed") or config["connection"]["feeds"][0]["id"]) == f["id"]]
            if pts:
                info["points_found"] = f"{sum(1 for x in pts if self.value_of(p, x['address'], x['data_type'])[1] != Q.BAD_CONFIG_ERROR)} of {len(pts)}"
            out.append({"id": f["id"], "ok": True, "latency_ms": round((time.monotonic() - t0) * 1000, 1), "info": info})
        return {"devices": out}

    async def read_now(self, args: dict) -> dict:
        out = []
        for tag in args.get("tag_ids", []):
            p = self.table.points.get(tag) if self.table else None
            if p is None:
                raise ConnectorError("POINT_NOT_FOUND", f"unknown tag {tag}")
            feed = self.feeds.get(p.address.get("feed") or self._default_feed)
            v, q, _, ts = self.value_of(feed.pub if feed else None, p.address, p.data_type)
            v, fq, _ = p.convert(v) if v is not None else (None, None, None)
            out.append({"t": tag, "v": v, "q": Q.combine(q, fq) if fq is not None else q, "ts": ts or now_iso()})
        for item in args.get("addresses", []):
            a = item["address"]
            feed = self.feeds.get(a.get("feed") or self._default_feed)
            v, q, _, ts = self.value_of(feed.pub if feed else None, a, item["data_type"])
            out.append({"address": a, "v": v, "q": q, "ts": ts or now_iso()})
        return {"values": out}

    async def browse(self, args: dict) -> dict:
        cfg = args.get("config") or self.config
        path = args.get("path") or ""
        feeds = cfg["connection"]["feeds"]
        if not path:
            return {"items": [{"path": f["id"], "name": f["id"], "kind": "folder", "has_children": True, "info": {"url": f["url"]}} for f in feeds]}
        fid, _, sub = path.partition("/")
        if fid not in {f["id"] for f in feeds}:
            raise ConnectorError("ADDR_INVALID", f"unknown feed '{fid}'")
        feed = (await self._tmp(cfg, fid))[0]
        p = feed.pub
        names: dict = {}
        for other in feeds:                                             # a site table among the feeds names the sites
            if other["id"] != fid:
                try:
                    o = (await self._tmp(cfg, other["id"]))[0]
                    if o.pub and o.pub.kind == "sitetable":
                        names.update(o.pub.table)
                except ConnectorError:
                    pass
        first = feeds[0]["id"]
        fa = {} if fid == first else {"feed": fid}
        limit = args.get("max_items", 1000)
        if p.kind in ("measured", "elaborated"):
            if not sub:
                items = []
                for sid, site in list(p.sites.items())[:limit]:
                    info = names.get(sid)
                    qs = sorted({v.quantity for v in site.values})
                    items.append({"path": f"{fid}/{sid}", "name": f"{sid}{f' · {info.name}' if info and info.name else ''}", "kind": "folder",
                                  "has_children": True, "info": {"quantities": ", ".join(qs), "values": len(site.values), "time": site.time}})
                res = {"items": items}
                if len(p.sites) > limit:
                    res["note"] = f"{len(p.sites)} sites; the first {limit} are listed"
                return res
            site = p.sites.get(sub)
            if site is None:
                raise ConnectorError("ADDR_INVALID", f"no site '{sub}' in {fid}")
            info = names.get(sub)
            items = []
            for q in sorted({v.quantity for v in site.values}):
                vs = [v for v in site.values if v.quantity == q]
                addr = {**fa, "site": sub, "quantity": q}
                v, qual, _, _ = self.value_of(p, addr, "float" if isinstance(vs[0].value, (int, float)) else "string")
                agg = AGG_DEFAULT.get(q, "first")
                items.append({"path": f"{fid}/{sub}#{q}", "name": f"{q} · all {len(vs)} index(es) ({agg})" if len(vs) > 1 else q,
                              "kind": "variable", "has_children": False, "data_type": "float" if isinstance(vs[0].value, (int, float)) else "string",
                              "address": addr, "info": {"unit": vs[0].unit, "sample": "error" if qual == Q.BAD else str(v), "basic_data": vs[0].basic}})
                if len(vs) > 1:
                    for x in vs:
                        items.append({"path": f"{fid}/{sub}#{q}.{x.index}", "name": f"{q} · index {x.index}"
                                      + (f" · {info.indexes[x.index]}" if info and x.index in info.indexes else ""),
                                      "kind": "variable", "has_children": False, "data_type": "float" if isinstance(x.value, (int, float)) else "string",
                                      "address": {**fa, "site": sub, "index": int(x.index) if x.index.isdigit() else x.index, "quantity": q},
                                      "info": {"unit": x.unit, "sample": "error" if x.error else str(x.value)}})
            return {"items": items}
        if p.kind == "situation":
            now = now_iso()
            items = [{"path": f"{fid}#active", "name": "Active situation records (count)", "kind": "variable", "has_children": False, "data_type": "int",
                      "address": {**fa, "situation": "active"}, "info": {"sample": str(self.value_of(p, {"situation": "active"}, "int")[0])}},
                     {"path": f"{fid}#severity", "name": "Highest active severity (0 none … 4 highest)", "kind": "variable", "has_children": False,
                      "data_type": "int", "address": {**fa, "situation": "max_severity"}, "info": {"sample": str(self.value_of(p, {"situation": "max_severity"}, "int")[0])}}]
            for rt in sorted({r.type for s in p.situations for r in s.records}):
                n = sum(1 for s in p.situations for r in s.records if r.type == rt and M.record_active(r, now))
                items.append({"path": f"{fid}#active-{rt}", "name": f"Active {M.decode_name(rt)} records", "kind": "variable", "has_children": False,
                              "data_type": "int", "address": {**fa, "situation": "active", "record_type": rt}, "info": {"sample": str(n)}})
            return {"items": items, "note": "Every situation record also becomes a datex2.situation event when it starts, changes or ends."}
        if p.kind == "vms":
            items = []
            for (uid, idx), sign in list(p.signs.items())[:limit]:
                items.append({"path": f"{fid}/{uid}/{idx}", "name": f"VMS {uid} #{idx} · text", "kind": "variable", "has_children": False,
                              "data_type": "string", "address": {**fa, "vms_unit": uid, "vms": int(idx) if idx.isdigit() else idx, "field": "text"},
                              "info": {"sample": sign.text[:120] or "(blank)"}})
                if sign.working is not None:
                    items.append({"path": f"{fid}/{uid}/{idx}/working", "name": f"VMS {uid} #{idx} · working", "kind": "variable",
                                  "has_children": False, "data_type": "bool",
                                  "address": {**fa, "vms_unit": uid, "vms": int(idx) if idx.isdigit() else idx, "field": "working"},
                                  "info": {"sample": str(sign.working).lower()}})
            return {"items": items}
        if p.kind == "sitetable":
            return {"items": [{"path": f"{fid}/{i.id}", "name": f"{i.id} · {i.name or ''}", "kind": "object", "has_children": False,
                               "info": {"lanes": i.lanes, "indexes": len(i.indexes), "lat": i.lat, "lon": i.lon}} for i in list(p.table.values())[:limit]],
                    "note": "A measurement site table names the sites of a measured data feed; add it as a second feed."}
        return {"items": [], "note": f"publication type '{p.raw_type}' is not read by this connector"}

    async def diagnostics(self) -> dict:
        return {**self.stats, "feeds": {f.id: {"kind": f.pub.kind if f.pub else None, "version": f.pub.version if f.pub else None,
                                               "published": f.pub.time if f.pub else None, "fetched": f.fetched, "changed": f.changed,
                                               "bytes": f.bytes, "known_situation_records": len(f.known)} for f in self.feeds.values()}}
