"""Prometheus / OpenMetrics connector (spec OSS-DAQ-CON-001 section 15.53): scrapes exporters — node, SNMP, Redfish,
IPMI, UPS, cooling and application exporters, or a Prometheus server's own /federate endpoint — in the Prometheus
text format 0.0.4 or OpenMetrics 1.0, and turns chosen series into tags.

A tag is one series (metric name plus a label subset), an aggregate of several (sum / mean / min / max / count), the
per-second rate of a counter, or a quantile (from a histogram's buckets or a summary). Read-only (spec 12 rule 13):
HTTP GET of the metrics path only.
"""
from __future__ import annotations

import asyncio
import base64
import math
import random
import ssl
import statistics
import time
from datetime import datetime, timezone

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso
from opcare_connector_sdk import http
from opcare_connector_sdk.records import coerce

from . import exposition as X

ACCEPT = "application/openmetrics-text;version=1.0.0,text/plain;version=0.0.4;q=0.5,*/*;q=0.1"
AGG = {"sum": sum, "mean": statistics.fmean, "min": min, "max": max, "count": len}


def _iso(ts: float | None) -> str | None:
    if ts is None or not math.isfinite(ts):
        return None
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class Target:
    def __init__(self, tid: str, url: str):
        self.id, self.url = tid, url
        self.expo: X.Exposition | None = None
        self.scraped: float | None = None           # epoch seconds of the last good scrape
        self.duration = None
        self.up = 0
        self.prev: dict[str, tuple[float, float]] = {}   # tag -> (counter value, time) for rates


class PrometheusConnector(Connector):
    type = "prometheus"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.tasks: list[asyncio.Task] = []
        self.targets: dict[str, Target] = {}
        self.state: dict[str, str] = {}
        self.sent: dict[str, tuple] = {}
        self.stats = {"scrapes": 0, "failed": 0, "samples": 0, "values": 0}
        self.guard = ReadOnlyGuard("prometheus", ALLOW["prometheus"])

    # ---------------------------------------------------------------- configuration
    def devices(self, config: dict) -> list[str]:
        return [t["id"] for t in config["connection"]["targets"]]

    def device_of(self, address: dict) -> str:
        return address.get("target") or (self.config["connection"]["targets"][0]["id"] if self.config else "")

    async def validate(self, config: dict) -> list[str]:
        c, errs = config["connection"], []
        ids = [t["id"] for t in c["targets"]]
        if len(set(ids)) != len(ids):
            errs.append("connection/targets: two targets with the same id")
        for p in config["points"]:
            t = p["address"].get("target")
            if t and t not in ids:
                errs.append(f"{p['tag_id']}: unknown target '{t}'")
        return errs

    def _ssl(self, c: dict) -> ssl.SSLContext:
        ctx = ssl.create_default_context()
        t = c.get("tls") or {}
        if t.get("ca_cert_ref"):
            ctx.load_verify_locations(cadata=self.secret(t["ca_cert_ref"]))
        if t.get("client_cert_ref") and t.get("client_key_ref"):
            ctx.load_cert_chain(self.secret_path(t["client_cert_ref"]), self.secret_path(t["client_key_ref"]))
        if t.get("insecure_skip_verify"):
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        return ctx

    def _headers(self, c: dict) -> dict:
        h = {"Accept": ACCEPT, "Accept-Encoding": "gzip", "User-Agent": "opcare-daq-prometheus/1.0"}
        a = c.get("auth", "none")
        if a == "basic":
            h["Authorization"] = "Basic " + base64.b64encode(f"{c['username']}:{self.secret(c['password_ref'])}".encode()).decode()
        elif a == "bearer":
            h["Authorization"] = "Bearer " + self.secret(c["token_ref"])
        elif a == "header":
            h[c["header_name"]] = self.secret(c["header_value_ref"])
        h["X-Prometheus-Scrape-Timeout-Seconds"] = str(c.get("timeout_ms", 10000) / 1000)
        return h

    async def _scrape(self, c: dict, t: Target) -> None:
        self.guard.check("GET")
        t0 = time.monotonic()
        try:
            r = await http.request("GET", t.url, self._headers(c), None, self._ssl(c) if t.url.startswith("https:") else None,
                                   c.get("timeout_ms", 10000) / 1000, limit=c.get("max_bytes", 16 * 2 ** 20))
        except ConnectorError:
            t.up = 0
            raise
        self.stats["scrapes"] += 1
        if r.status in (401, 403):
            t.up = 0
            raise ConnectorError("AUTH_FAILED", f"{t.id}: HTTP {r.status} {r.reason}")
        if r.status != 200:
            t.up = 0
            raise ConnectorError("PROTOCOL_ERROR" if r.status != 404 else "ADDR_INVALID", f"{t.id}: HTTP {r.status} {r.reason} from {t.url}")
        try:
            body = X.unpack(r.body, r.headers.get("content-encoding", ""))
            t.expo = X.parse(body, r.headers.get("content-type", ""))
        except (X.ParseError, UnicodeDecodeError, zlib_error()) as e:
            t.up = 0
            raise ConnectorError("PROTOCOL_ERROR", f"{t.id}: not a Prometheus / OpenMetrics exposition: {e}"[:300]) from None
        t.scraped, t.duration, t.up = time.time(), time.monotonic() - t0, 1
        self.stats["samples"] += len(t.expo.samples())

    # ---------------------------------------------------------------- lifecycle
    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        self.guard = ReadOnlyGuard("prometheus", ALLOW["prometheus"], on_block=lambda r: sink.event(
            "guard.blocked", "critical", f"Blocked Prometheus {r}", attrs={"request": r}))
        self.targets = {t["id"]: Target(t["id"], t["url"]) for t in config["connection"]["targets"]}
        self.tasks = [asyncio.create_task(self._run(t)) for t in self.targets.values()]

    async def stop(self) -> None:
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.tasks = []

    def _points(self, tid: str) -> list:
        return [p for p in self.table.points.values() if self.device_of(p.address) == tid]

    def _period(self, tid: str) -> float:
        ms = min([p.scan_ms for p in self._points(tid)] or [self.config["acquisition"].get("default_scan_ms", 15000)])
        return max(ms, 1000) / 1000

    def _set_state(self, tid: str, state: str, exc=None) -> None:
        if self.state.get(tid) != state:
            self.state[tid] = state
            self.sink.device_state(tid, state, exc)
        elif state == "connected":
            self.sink.device_ok(tid)

    async def _run(self, t: Target) -> None:
        delay = 2.0
        while True:
            start = time.monotonic()
            try:
                await self._scrape(self.config["connection"], t)
                self._set_state(t.id, "connected")
                for p in self._points(t.id):
                    v, q, f, ts = self.value_of(t, p.address, p.data_type, p.tag_id)
                    self._emit(p, v, q, f, ts)
                delay = 2.0
                await asyncio.sleep(max(0.0, self._period(t.id) - (time.monotonic() - start)) * random.uniform(0.99, 1.01))
            except asyncio.CancelledError:
                raise
            except Exception as exc:                                    # noqa: BLE001
                if not isinstance(exc, ConnectorError):
                    exc = ConnectorError("INTERNAL", f"{type(exc).__name__}: {exc}")
                self.stats["failed"] += 1
                self._set_state(t.id, "unreachable", exc)
                for p in self._points(t.id):
                    if "summary" in p.address and p.address["summary"] == "up":
                        self._emit(p, coerce(0, p.data_type), Q.GOOD, [], now_iso())
                    else:
                        self._emit(p, None, Q.BAD_COMM_FAILURE, [exc.code], None)
                await asyncio.sleep(min(delay, self._period(t.id)) * random.uniform(0.8, 1.2))
                delay = min(delay * 2, 300.0)

    def _emit(self, p, v, q, flags, ts) -> None:
        key = (v, q, tuple(flags), ts)
        if self.sent.get(p.tag_id) == key:
            return
        self.sent[p.tag_id] = key
        self.stats["values"] += 1
        self.sink.value(p.tag_id, v, q, ts=ts, flags=flags)

    # ---------------------------------------------------------------- values
    @staticmethod
    def series(expo: X.Exposition, metric: str, labels: dict | None) -> list[X.Sample]:
        """Samples of one metric (a sample name, or an OpenMetrics family name: counter -> _total, info -> _info)."""
        found = [s for s in expo.samples() if s.name == metric and X.matches(s, labels)]
        if not found and metric in expo.families:
            f = expo.families[metric]
            alt = {"counter": metric + "_total", "info": metric + "_info"}.get(f.type)
            if alt:
                found = [s for s in f.samples if s.name == alt and X.matches(s, labels)]
        return found

    def value_of(self, t: Target, a: dict, data_type: str, tag: str | None = None) -> tuple:
        """(value, quality, flags, ts) of one address against the target's last scrape."""
        now = _iso(t.scraped) if t.scraped else None
        if "summary" in a:
            k = a["summary"]
            if k == "up":
                return coerce(t.up, data_type), Q.GOOD, [], now or now_iso()
            if t.expo is None:
                return None, Q.BAD_COMM_FAILURE, ["NO_SCRAPE"], None
            raw = {"series": len(t.expo.samples()), "families": len(t.expo.families), "bytes": t.expo.size,
                   "scrape_duration_s": round(t.duration or 0, 4), "age_s": round(time.time() - t.scraped, 1)}[k]
            return coerce(raw, data_type), Q.GOOD, [], now
        if t.expo is None:
            return None, Q.BAD_COMM_FAILURE, ["NO_SCRAPE"], None
        metric, labels = a["metric"], a.get("labels")
        if "quantile" in a:
            return self._quantile(t, metric, labels, a, data_type, now)
        found = self.series(t.expo, metric, labels)
        if not found:
            return None, Q.BAD_CONFIG_ERROR, ["SERIES_NOT_FOUND"], now
        agg = a.get("aggregate")
        if len(found) > 1 and not agg:
            return None, Q.BAD_CONFIG_ERROR, [f"AMBIGUOUS_{len(found)}_SERIES"], now
        vals = [s.value for s in found]
        ts = _iso(found[0].ts) if len(found) == 1 and found[0].ts is not None else now
        if agg == "count":
            raw = float(len(found))
        else:
            finite = [v for v in vals if math.isfinite(v)]
            if not finite:
                return None, Q.BAD, ["NAN" if any(math.isnan(v) for v in vals) else "INFINITE"], ts
            raw = finite[0] if not agg or agg == "first" else AGG[agg](finite)
            if len(finite) < len(vals):
                return self._rated(t, a, raw, data_type, tag, Q.UNCERTAIN, ["PARTIAL"], ts)
        return self._rated(t, a, raw, data_type, tag, Q.GOOD, [], ts)

    def _rated(self, t: Target, a: dict, raw: float, data_type: str, tag: str | None, q: int, flags: list, ts) -> tuple:
        if a.get("rate"):
            if tag is None:
                return None, Q.UNCERTAIN, ["RATE_NEEDS_TWO_SCRAPES"], ts
            when = t.scraped or time.time()
            prev = t.prev.get(tag)
            t.prev[tag] = (raw, when)
            if prev is None or when <= prev[1]:
                return None, Q.UNCERTAIN, ["RATE_NEEDS_TWO_SCRAPES"], ts
            inc = raw - prev[0] if raw >= prev[0] else raw                  # a counter reset starts again from zero
            raw = inc / (when - prev[1])
        try:
            v = coerce(round(raw, 9) if isinstance(raw, float) else raw, data_type)
        except (TypeError, ValueError, OverflowError):
            return None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"], ts
        return v, q, flags, ts

    def _quantile(self, t: Target, metric: str, labels: dict | None, a: dict, data_type: str, now) -> tuple:
        qv = float(a["quantile"])
        fam = t.expo.family_of(metric) or t.expo.families.get(metric)
        base = fam.name if fam else metric
        if fam and fam.type == "summary":
            found = [s for s in fam.samples if s.name == base and X.matches(s, labels)
                     and s.labels.get("quantile") is not None and math.isclose(float(s.labels["quantile"]), qv)]
            if len(found) != 1:
                return None, Q.BAD_CONFIG_ERROR, ["QUANTILE_NOT_FOUND" if not found else f"AMBIGUOUS_{len(found)}_SERIES"], now
            v = found[0].value
            if not math.isfinite(v):
                return None, Q.BAD, ["NAN"], now
            return coerce(v, data_type), Q.GOOD, [], now
        buckets = [s for s in t.expo.samples() if s.name == base + "_bucket" and X.matches(s, labels)]
        if not buckets:
            return None, Q.BAD_CONFIG_ERROR, ["SERIES_NOT_FOUND"], now
        groups: dict[tuple, list] = {}
        for s in buckets:
            key = tuple(sorted((k, v) for k, v in s.labels.items() if k != "le"))
            groups.setdefault(key, []).append(s)
        if len(groups) > 1 and a.get("aggregate") != "sum":
            return None, Q.BAD_CONFIG_ERROR, [f"AMBIGUOUS_{len(groups)}_HISTOGRAMS"], now
        merged: dict[float, float] = {}
        for g in groups.values():                                    # sum by (le), as PromQL does before histogram_quantile
            for s in g:
                le = X._value(s.labels["le"])
                merged[le] = merged.get(le, 0.0) + s.value
        v = X.histogram_quantile(qv, list(merged.items()))
        if v is None:
            return None, Q.BAD, ["NO_OBSERVATIONS"], now
        return coerce(round(v, 9), data_type), Q.GOOD, [], now

    # ---------------------------------------------------------------- admin
    async def _tmp(self, config: dict, tid: str) -> Target:
        own = config.get("connection") == self.config.get("connection")
        t = self.targets.get(tid) if own else None
        if t is None or t.expo is None:
            spec = next((x for x in config["connection"]["targets"] if x["id"] == tid), None)
            if spec is None:
                raise ConnectorError("ADDR_INVALID", f"unknown target '{tid}'")
            t = Target(spec["id"], spec["url"])
            await self._scrape(config["connection"], t)
        return t

    async def test_connection(self, config: dict) -> dict:
        out = []
        for spec in config["connection"]["targets"]:
            t0 = time.monotonic()
            t = Target(spec["id"], spec["url"])
            try:
                await self._scrape(config["connection"], t)
            except ConnectorError as exc:
                out.append({"id": t.id, "ok": False, "latency_ms": round((time.monotonic() - t0) * 1000, 1), "error": exc.as_dict()})
                continue
            types: dict[str, int] = {}
            for f in t.expo.families.values():
                types[f.type] = types.get(f.type, 0) + 1
            info = {"format": "OpenMetrics 1.0" if t.expo.format == "openmetrics" else "Prometheus text 0.0.4",
                    "families": len(t.expo.families), "series": len(t.expo.samples()), "size_kb": round(t.expo.size / 1024, 1),
                    "types": ", ".join(f"{n} {k}" for k, n in sorted(types.items(), key=lambda x: -x[1]))}
            pts = [x for x in config["points"] if (x["address"].get("target") or config["connection"]["targets"][0]["id"]) == t.id]
            if pts:
                ok = sum(1 for x in pts if self.value_of(t, x["address"], x["data_type"])[1] != Q.BAD_CONFIG_ERROR)
                info["points_found"] = f"{ok} of {len(pts)}"
            out.append({"id": t.id, "ok": True, "latency_ms": round((time.monotonic() - t0) * 1000, 1), "info": info})
        return {"devices": out}

    async def read_now(self, args: dict) -> dict:
        out = []
        for tag in args.get("tag_ids", []):
            p = self.table.points.get(tag) if self.table else None
            if p is None:
                raise ConnectorError("POINT_NOT_FOUND", f"unknown tag {tag}")
            t = self.targets.get(self.device_of(p.address))
            v, q, _, ts = self.value_of(t, p.address, p.data_type) if t else (None, Q.BAD_COMM_FAILURE, [], None)
            out.append({"t": tag, "v": v, "q": q, "ts": ts or now_iso()})
        for item in args.get("addresses", []):
            a = item["address"]
            t = self.targets.get(self.device_of(a))
            if t is None or t.expo is None:
                t = await self._tmp(self.config, self.device_of(a))
            v, q, _, ts = self.value_of(t, a, item["data_type"])
            out.append({"address": a, "v": v, "q": q, "ts": ts or now_iso()})
        return {"values": out}

    async def browse(self, args: dict) -> dict:
        cfg = args.get("config") or self.config
        path = args.get("path") or ""
        targets = cfg["connection"]["targets"]
        limit = args.get("max_items", 2000)
        if not path:
            return {"items": [{"path": x["id"], "name": x.get("name") or x["id"], "kind": "folder", "has_children": True,
                               "info": {"url": x["url"]}} for x in targets]}
        tid, _, fam_name = path.partition("/")
        t = await self._tmp(cfg, tid)
        ta = {} if tid == targets[0]["id"] else {"target": tid}
        if not fam_name:
            items = [{"path": f"{tid}/{f.name}", "name": f"{f.name} · {f.type}" + (f" · {len(f.samples)} series" if len(f.samples) != 1 else ""),
                      "kind": "folder", "has_children": True, "info": {"help": f.help[:300], "type": f.type, **({"unit": f.unit} if f.unit else {})}}
                     for f in sorted(t.expo.families.values(), key=lambda f: f.name) if f.samples]
            items += [{"path": f"{tid}#summary-{k}", "name": f"Scrape: {k.replace('_', ' ')}", "kind": "variable", "has_children": False,
                       "data_type": "float" if k.endswith("_s") else "int", "address": {**ta, "summary": k},
                       "info": {"sample": str(self.value_of(t, {"summary": k}, "float")[0])}} for k in ("up", "series", "scrape_duration_s")]
            res = {"items": items[:limit]}
            if len(items) > limit:
                res["note"] = f"{len(items)} metric families; the first {limit} are listed"
            return res
        f = t.expo.families.get(fam_name)
        if f is None:
            raise ConnectorError("ADDR_INVALID", f"no metric family '{fam_name}' at {tid}")
        items = []
        if f.type in ("histogram", "gaugehistogram"):
            groups: dict[tuple, dict] = {}
            for s in f.samples:
                if s.name.endswith("_bucket"):
                    groups.setdefault(tuple(sorted((k, v) for k, v in s.labels.items() if k != "le")), {})
            for key in groups:
                lab = dict(key)
                for qv in (0.5, 0.9, 0.99):
                    addr = {**ta, "metric": f.name, **({"labels": lab} if lab else {}), "quantile": qv}
                    v = self.value_of(t, addr, "float")[0]
                    items.append({"path": f"{tid}/{f.name}#q{qv}{key}", "name": f"p{int(qv * 100)} {_lab(lab)}".strip(), "kind": "variable",
                                  "has_children": False, "data_type": "float", "address": addr, "info": {"sample": str(v), "computed": "histogram_quantile"}})
        for i, s in enumerate(f.samples[:limit]):
            if s.name.endswith("_bucket"):
                continue
            addr = {**ta, "metric": s.name, **({"labels": s.labels} if s.labels else {})}
            if f.type == "counter" and not s.name.endswith("_created"):
                items.append({"path": f"{tid}/{f.name}#rate{i}", "name": f"rate({s.name}) {_lab(s.labels)}".strip() + " /s", "kind": "variable",
                              "has_children": False, "data_type": "float", "address": {**addr, "rate": True}, "info": {"counter": True}})
            items.append({"path": f"{tid}/{f.name}#{i}", "name": f"{s.name} {_lab(s.labels)}".strip(), "kind": "variable", "has_children": False,
                          "data_type": "float", "address": addr, "info": {"sample": _num(s.value), "type": f.type, **({"unit": f.unit} if f.unit else {})}})
        return {"items": items[:limit]}

    async def diagnostics(self) -> dict:
        return {**self.stats, "targets": {t.id: {"up": t.up, "format": t.expo.format if t.expo else None,
                                                 "series": len(t.expo.samples()) if t.expo else 0,
                                                 "last_scrape": _iso(t.scraped), "duration_s": round(t.duration or 0, 4)} for t in self.targets.values()}}


def _lab(labels: dict) -> str:
    return "{" + ", ".join(f'{k}="{v}"' for k, v in labels.items()) + "}" if labels else ""


def _num(v: float) -> str:
    return "NaN" if math.isnan(v) else ("+Inf" if v == math.inf else "-Inf" if v == -math.inf else f"{v:g}")


def zlib_error():
    import zlib
    return zlib.error
