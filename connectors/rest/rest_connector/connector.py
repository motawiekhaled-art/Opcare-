"""REST / HTTP API connector (spec OSS-DAQ-CON-001 section 15.12): reads values from JSON (or CSV) web APIs —
cloud and vendor platforms, weather and energy-market feeds, inverter and meter portals, building and fleet
systems, laboratory and maintenance systems — with GET requests only.

Each configured request is fetched on its own scan; each point picks one value from the answer with a JSON
pointer (RFC 6901, plus [key=value] filters for arrays, so a point keeps working when the order changes), and
optionally its time stamp with a second pointer. CSV answers become a list of rows: "/[tag=FIC101]/value".
"""
from __future__ import annotations

from types import SimpleNamespace

import asyncio
import random
import time
import urllib.parse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from datetime import timezone

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso
from opcare_connector_sdk.records import RecordError, coerce, leaves, parse_time, pointer_get

from .client import RestClient, parse_body, secret_path_of

DEVICE = "api"
AUTH_NEEDS = {"basic": ("username", "password_ref"), "bearer": ("token_ref",), "api_key": ("api_key_name", "api_key_ref"),
              "oauth2": ("token_url", "client_id", "client_secret_ref")}


def zone(name: str | None):
    if name in (None, "", "UTC", "Etc/UTC"):
        return timezone.utc
    return ZoneInfo(name)


def guess_type(v) -> str:
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, int):
        return "int"
    if isinstance(v, float):
        return "float"
    if isinstance(v, str):
        try:
            float(v.replace(",", "."))
            return "float"
        except ValueError:
            return "string"
    return "string"


class RestConnector(Connector):
    type = "rest"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.client: RestClient | None = None
        self.task: asyncio.Task | None = None
        self.state = "connecting"
        self.requests: dict[str, dict] = {}
        self.failed: dict[str, str] = {}
        self.stats = {"requests": 0, "bytes": 0, "values": 0, "http_errors": 0, "last_ms": None, "last_status": {}}
        self._wake = asyncio.Event()

    # ---------------------------------------------------------------- configuration
    def device_of(self, address: dict) -> str:
        return DEVICE

    def devices(self, config: dict) -> list[str]:
        return [DEVICE]

    async def validate(self, config: dict) -> list[str]:
        errs = []
        conn, acq = config["connection"], config.get("acquisition") or {}
        try:
            zone(conn.get("time_zone"))
        except (ZoneInfoNotFoundError, ValueError):
            errs.append(f"connection/time_zone: '{conn.get('time_zone')}' is not an IANA time zone")
        auth = conn.get("auth", "none")
        for f in AUTH_NEEDS.get(auth, ()):
            if not conn.get(f):
                errs.append(f"connection/{f}: needed for {auth} authentication")
        if urllib.parse.urlsplit(conn["base_url"]).query:
            errs.append("connection/base_url: put query parameters in each request's query, not in the base URL")
        reqs = {r["id"]: r for r in acq.get("requests", [])}
        if not reqs:
            errs.append("acquisition/requests: at least one request is needed")
        if len(reqs) != len(acq.get("requests", [])):
            errs.append("acquisition/requests: a request id is used twice")
        for p in config["points"]:
            a = p["address"]
            r = reqs.get(a["request"])
            if r is None:
                errs.append(f"{p['tag_id']}: unknown request '{a['request']}'")
            elif r.get("format") == "csv" and a["pointer"].count("/") < 2:
                errs.append(f"{p['tag_id']}: a CSV answer is a list of rows: use /<row or [column=value]>/<column>")
        return errs

    def _acq(self, config: dict | None = None) -> dict:
        return (config or self.config).get("acquisition") or {}

    def _blocked(self, request: str) -> None:
        if self.sink:
            self.sink.event("guard.blocked", "critical", f"Blocked HTTP {request}", attrs={"request": request})

    def _make_client(self, config: dict) -> RestClient:
        return RestClient(config["connection"], self.secret, self._secret_path,
                          ReadOnlyGuard("rest", ALLOW["rest"], on_block=self._blocked))

    def _secret_path(self, ref: str):
        import os
        import pathlib
        return secret_path_of(self.secrets_dir or pathlib.Path(os.environ.get("OPCARE_SECRETS_DIR", "/run/secrets")), ref)

    def _tz(self, config: dict | None = None):
        return zone((config or self.config)["connection"].get("time_zone"))

    # ---------------------------------------------------------------- lifecycle
    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        self.requests = {r["id"]: r for r in self._acq()["requests"]}
        self.task = asyncio.create_task(self._run())

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        if config.get("connection") != self.config.get("connection") or self._acq(config) != self._acq():
            return False
        self.config, self.table = config, table
        self._wake.set()
        return True

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None
        self.client = None

    def _set_state(self, state: str, exc: ConnectorError | None = None) -> None:
        if state != self.state:
            self.state = state
            self.sink.device_state(DEVICE, state, exc)

    async def _run(self) -> None:
        delay = 2.0
        while True:
            try:
                self.client = await asyncio.to_thread(self._make_client, self.config)
                await self._schedule()
                delay = 2.0
            except ConnectorError as exc:
                self._set_state("unreachable", exc)
                if exc.code == "AUTH_FAILED":
                    delay = max(delay, 30.0)                     # the runtime marks the points bad (24)
            await asyncio.sleep(delay * random.uniform(0.8, 1.2))
            delay = min(delay * 2, 120.0)

    async def _schedule(self) -> None:
        default = self._acq().get("default_scan_ms", 10000)
        due = {rid: 0.0 for rid in self.requests}
        while True:
            now = time.monotonic()
            for rid in [r for r, t in due.items() if t <= now]:
                await self._run_request(self.requests[rid])
                due[rid] = time.monotonic() + self.requests[rid].get("scan_ms", default) / 1000
            self.sink.device_ok(DEVICE)
            wait = max(0.05, min(due.values()) - time.monotonic())
            try:
                await asyncio.wait_for(self._wake.wait(), wait)
                self._wake.clear()
                due = {rid: 0.0 for rid in self.requests}
            except asyncio.TimeoutError:
                pass

    # ---------------------------------------------------------------- requests
    def _points_of(self, rid: str) -> list:
        return [p for p in self.table.points.values() if p.address["request"] == rid]

    async def _fetch(self, client: RestClient, r: dict):
        """-> (document, None) or (None, (quality, flag, why)) for an HTTP error answer. Network and
        authentication failures raise ConnectorError."""
        rep = await asyncio.to_thread(client.get, r.get("path", ""), r.get("query"))
        self.stats["requests"] += 1
        self.stats["bytes"] += len(rep.body)
        self.stats["last_ms"] = rep.ms
        self.stats["last_status"][r["id"]] = rep.status
        if not 200 <= rep.status < 300:
            self.stats["http_errors"] += 1
            code = Q.BAD_DEVICE_FAILURE if rep.status >= 500 or rep.status == 429 else Q.BAD_CONFIG_ERROR
            return None, (code, f"HTTP_{rep.status}", f"HTTP {rep.status} for {r.get('path') or '/'}")
        try:
            return await asyncio.to_thread(parse_body, rep, r.get("format", "json")), None
        except ConnectorError as exc:
            return None, (Q.BAD_DEVICE_FAILURE, "PARSE_ERROR", exc.message)

    async def _run_request(self, r: dict) -> None:
        points = self._points_of(r["id"])
        if not points:
            return
        doc, err = await self._fetch(self.client, r)
        self._set_state("connected")
        if err:
            code, flag, why = err
            if self.failed.get(r["id"]) != why:
                self.failed[r["id"]] = why
                self.sink.event("config.rejected" if code == Q.BAD_CONFIG_ERROR else "device.error", "medium",
                                f"Request {r['id']} failed: {why}", device=DEVICE, attrs={"request": r["id"]})
            for p in points:
                self.sink.value(p.tag_id, None, code, flags=[flag])
            return
        self.failed.pop(r["id"], None)
        for p in points:
            v, code, flags, ts = self._value_of(doc, p, r.get("decimal", "."))
            self.stats["values"] += 1
            self.sink.value(p.tag_id, v, code, ts=ts, flags=flags)

    def _value_of(self, doc, p, decimal: str = ".") -> tuple:
        try:
            raw = pointer_get(doc, p.address["pointer"])
        except KeyError:
            return None, Q.BAD_CONFIG_ERROR, ["NOT_FOUND"], None
        ts = None
        if p.address.get("time_pointer"):
            try:
                ts = parse_time(pointer_get(doc, p.address["time_pointer"]), tz=self._tz())
            except (KeyError, RecordError):
                ts = None
        if raw is None:
            return None, Q.BAD, ["NULL"], ts
        try:
            return coerce(raw, p.data_type, decimal), Q.GOOD, [], ts
        except TypeError:
            return None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"], ts

    # ---------------------------------------------------------------- admin operations
    async def _with_client(self, config: dict, fn):
        if self.client is not None and config.get("connection") == self.config.get("connection"):
            return await fn(self.client)
        return await fn(await asyncio.to_thread(self._make_client, config))

    async def test_connection(self, config: dict) -> dict:
        t0 = time.monotonic()
        entry: dict = {"id": DEVICE}

        async def fn(client):
            checked, server = [], None
            reqs = self._acq(config).get("requests") or [{"id": "base", "path": ""}]
            for r in reqs:
                rep = await asyncio.to_thread(client.get, r.get("path", ""), r.get("query"))
                server = server or rep.headers.get("server")
                size = f"{len(rep.body) / 1024:.1f} kB" if len(rep.body) >= 1024 else f"{len(rep.body)} B"
                line = f"{r['id']}: HTTP {rep.status}, {size}, {rep.ms:.0f} ms"
                if 200 <= rep.status < 300:
                    try:
                        await asyncio.to_thread(parse_body, rep, r.get("format", "json"))
                    except ConnectorError as exc:
                        line += f" (error: {exc.message[:100]})"
                else:
                    line += " (error)"
                checked.append(line)
            info = {"base_url": config["connection"]["base_url"], "auth": config["connection"].get("auth", "none"),
                    "requests": checked}
            if server:
                info["server"] = server[:120]
            return info
        try:
            entry.update(ok=True, info=await self._with_client(config, fn))
            bad = [x for x in entry["info"]["requests"] if "error" in x]
            if bad:
                entry.update(ok=False, error={"code": "CFG_INVALID", "message": "; ".join(bad)[:500]})
        except ConnectorError as exc:
            entry.update(ok=False, error=exc.as_dict())
        entry["latency_ms"] = round((time.monotonic() - t0) * 1000, 1)
        return {"devices": [entry]}

    async def browse(self, args: dict) -> dict:
        """path '' -> the configured requests; a request id -> every value in its answer, with its pointer.
        address '/some/path?x=1' -> fetches that path once and lists its values with a suggested request."""
        cfg = args.get("config") or self.config
        if not cfg:
            raise ConnectorError("CFG_INVALID", "no configuration to browse")
        max_items = min(int(args.get("max_items", 2000)), 5000)
        path = str(args.get("path") or "")
        address = str(args.get("address") or "").strip()
        reqs = {r["id"]: r for r in self._acq(cfg).get("requests", [])}
        if not path and not address:
            return {"items": [{"path": rid, "name": rid, "kind": "folder", "has_children": True,
                               "info": {"path": r.get("path") or "/", "format": r.get("format", "json")}}
                              for rid, r in reqs.items()][:max_items]}
        suggested = None
        if address:
            u = urllib.parse.urlsplit(address if address.startswith("/") else "/" + address)
            fmt = "csv" if u.path.lower().endswith(".csv") else "json"
            rid = "".join(ch if ch.isalnum() else "-" for ch in u.path.lower().strip("/").split("/")[-1])[:50].strip("-") or "request"
            r = {"id": rid, "path": u.path, "format": fmt, **({"query": dict(urllib.parse.parse_qsl(u.query))} if u.query else {})}
            suggested = r
        else:
            r = reqs.get(path)
            if r is None:
                raise ConnectorError("ADDR_INVALID", f"no request '{path}'")

        async def fn(client):
            doc, err = await self._fetch(client, r)
            if err:
                raise ConnectorError("ADDR_INVALID", err[2])
            items = []
            for ptr, v in leaves(doc, max_items=max_items):
                items.append({"path": f"{r['id']}{ptr}", "name": ptr.lstrip("/") or "/", "kind": "variable",
                              "has_children": False, "address": {"request": r["id"], "pointer": ptr},
                              "data_type": guess_type(v), "info": {"sample": "" if v is None else str(v)[:60]},
                              **({"request": suggested} if suggested else {})})
            return {"items": items}
        return await self._with_client(cfg, fn)

    async def read_now(self, args: dict) -> dict:
        wanted = []
        for t in args.get("tag_ids") or []:
            p = self.table.points.get(t) if self.table else None
            if p is None:
                raise ConnectorError("POINT_NOT_FOUND", f"no point {t}")
            wanted.append((t, p))
        for a in args.get("addresses") or []:                    # the GUI's "Read" button, before saving
            wanted.append((None, SimpleNamespace(address=a["address"], data_type=a.get("data_type", "float"))))
        if len(wanted) > 100:
            raise ConnectorError("CFG_INVALID", "read_now takes at most 100 points")
        if self.client is None:
            raise ConnectorError("CONN_CLOSED", "the API client is not running")
        out, cache = [], {}
        for tag, p in wanted:
            rid = p.address.get("request")
            if rid not in self.requests:
                out.append({**({"t": tag} if tag else {"address": p.address}), "v": None, "q": Q.BAD_CONFIG_ERROR, "ts": now_iso()})
                continue
            if rid not in cache:
                try:
                    cache[rid] = await self._fetch(self.client, self.requests[rid])
                except ConnectorError as exc:
                    cache[rid] = (None, (Q.BAD_COMM_FAILURE, exc.code, exc.message))
            doc, err = cache[rid]
            if err:
                out.append({**({"t": tag} if tag else {"address": p.address}), "v": None, "q": err[0], "ts": now_iso()})
                continue
            v, code, _, ts = self._value_of(doc, p, self.requests[rid].get("decimal", "."))
            out.append({**({"t": tag} if tag else {"address": p.address}), "v": v, "q": code, "ts": ts or now_iso()})
        return {"values": out}

    async def diagnostics(self) -> dict:
        return {**self.stats, "state": self.state, "base_url": self.config.get("connection", {}).get("base_url"),
                "failing_requests": dict(self.failed)}
