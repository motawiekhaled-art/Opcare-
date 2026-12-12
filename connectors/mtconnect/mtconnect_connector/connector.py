"""MTConnect connector (spec OSS-DAQ-CON-001 section 15.46): CNC machine tools, robots, additive machines and other
equipment that speak MTConnect, read either

  agent    — from an MTConnect agent's REST interface (cppagent, MTConnect.NET, vendor agents built into Mazak,
             Okuma, DMG MORI, Haas, Hurco …): probe, current, then a long-poll sample stream (multipart, interval and
             heartbeat), or sample polling; every change is published with the agent's time stamp. A new agent
             instance (restart) re-reads probe and current; a buffer overrun (OUT_OF_RANGE, or a gap in the sequence)
             is reported and recovered from with current.
  adapter  — straight from an SHDR adapter (TCP 7878), with `* PING` heartbeats, when there is no agent.

Read-only (spec 12): HTTP GET of probe, current and sample only (an agent's PUT / POST interface is never used);
an adapter is only sent `* PING`.
"""
from __future__ import annotations

import asyncio
import json
import random
import re
import ssl
import time
import urllib.parse

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso
from opcare_connector_sdk import http
from opcare_connector_sdk.records import coerce, parse_time

from . import model as M

ADAPTER = "adapter"
LEVEL_NUM = {"NORMAL": 0, "WARNING": 1, "FAULT": 2}
NUMERIC_EVENTS = {"PART_COUNT", "LINE", "LINE_NUMBER", "BLOCK_COUNT", "PALLET_ID", "TOOL_NUMBER", "TOOL_ID", "PROGRAM_EDIT_NAME"}


def ts_of(s: str) -> str | None:
    try:
        return parse_time(s) if s else None
    except Exception:                                         # noqa: BLE001 — a malformed time stamp: use the receive time
        return None


class MTConnectConnector(Connector):
    type = "mtconnect"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.task: asyncio.Task | None = None
        self.probe: M.Probe | None = None
        self.state: dict[str, str] = {}
        self.last: dict[str, tuple] = {}
        self.conds: dict[str, M.Conditions] = {}
        self.items_to_points: dict[str, list] = {}           # data item id (or SHDR key) -> points
        self.next_seq: int | None = None
        self.instance: str | None = None
        self.last_msg: float | None = None
        self.adapter_info: dict = {}
        self.stats = {"probes": 0, "parts": 0, "observations": 0, "values": 0, "gaps": 0, "restarts": 0, "errors": 0, "lines": 0}
        self.guard = ReadOnlyGuard("mtconnect", ALLOW["mtconnect"])

    # ---------------------------------------------------------------- devices
    def _mode(self, config: dict | None = None) -> str:
        return (config or self.config).get("connection", {}).get("mode", "agent")

    def devices(self, config: dict) -> list[str]:
        if self._mode(config) == "adapter":
            return [ADAPTER]
        return sorted({p["address"]["device"] for p in config["points"]}) or [config["connection"].get("device") or "agent"]

    def device_of(self, address: dict) -> str:
        return ADAPTER if self._mode() == "adapter" else address.get("device", "agent")

    async def validate(self, config: dict) -> list[str]:
        errs = []
        c = config["connection"]
        adapter = c.get("mode", "agent") == "adapter"
        if adapter and not c.get("host"):
            errs.append("connection: adapter mode needs host")
        if not adapter and not c.get("url"):
            errs.append("connection: agent mode needs url")
        if c.get("auth") == "basic" and not (c.get("username") and c.get("password_ref")):
            errs.append("connection: auth 'basic' needs username and password_ref")
        if c.get("auth") == "bearer" and not c.get("token_ref"):
            errs.append("connection: auth 'bearer' needs token_ref")
        for p in config["points"]:
            a, t = p["address"], p["tag_id"]
            if adapter and "key" not in a:
                errs.append(f"{t}: adapter mode needs key")
            if not adapter and ("data_item" not in a or "device" not in a):
                errs.append(f"{t}: agent mode needs device and data_item")
            if a.get("field") and a.get("field") != "value" and a.get("kind", "condition") not in ("condition", "message"):
                errs.append(f"{t}: field is for conditions and messages")
        return errs

    # ---------------------------------------------------------------- HTTP
    def _ssl(self, c: dict) -> ssl.SSLContext | None:
        t = c.get("tls") or {}
        if not str(c.get("url", "")).startswith("https:"):
            return None
        ctx = ssl.create_default_context()
        if t.get("ca_cert_ref"):
            ctx.load_verify_locations(cadata=self.secret(t["ca_cert_ref"]))
        if t.get("insecure_skip_verify"):
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        return ctx

    def _headers(self, c: dict) -> dict:
        import base64
        h = {"Accept": "application/xml, text/xml"}
        if c.get("auth") == "basic":
            h["Authorization"] = "Basic " + base64.b64encode(f"{c['username']}:{self.secret(c['password_ref']).strip()}".encode()).decode()
        elif c.get("auth") == "bearer":
            h["Authorization"] = f"Bearer {self.secret(c['token_ref']).strip()}"
        return h

    def _url(self, c: dict, request: str, **params) -> str:
        base = c["url"].rstrip("/")
        if c.get("device"):
            base += "/" + urllib.parse.quote(c["device"])
        q = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        return f"{base}/{request}" + (f"?{q}" if q else "")

    async def _get(self, c: dict, request: str, **params) -> bytes:
        self.guard.check(request.upper())
        r = await http.request("GET", self._url(c, request, **params), self._headers(c), ssl_context=self._ssl(c),
                               timeout=c.get("timeout_ms", 10000) / 1000)
        if r.status in (401, 403):
            raise ConnectorError("AUTH_FAILED", f"HTTP {r.status} from the agent")
        if r.status == 404 and b"MTConnectError" not in r.body:
            raise ConnectorError("POINT_NOT_FOUND", f"HTTP 404: {self._url(c, request)} (is the device name right?)")
        if r.status >= 500 or (r.status >= 400 and b"MTConnectError" not in r.body):
            raise ConnectorError("PROTOCOL_ERROR", f"HTTP {r.status} {r.reason} from the agent")
        return r.body

    # ---------------------------------------------------------------- lifecycle
    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        self.guard = ReadOnlyGuard("mtconnect", ALLOW["mtconnect"], on_block=lambda r: sink.event(
            "guard.blocked", "critical", f"Blocked MTConnect {r}", attrs={"request": r}))
        self.task = asyncio.create_task(self._run())

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        return False

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None

    def _set_state(self, dev: str, state: str, exc=None) -> None:
        if self.state.get(dev) != state:
            self.state[dev] = state
            self.sink.device_state(dev, state, exc)

    def _all_state(self, state: str, exc=None) -> None:
        for d in self.devices(self.config):
            self._set_state(d, state, exc)

    async def _run(self) -> None:
        delay = 1.0
        while True:
            try:
                if self._mode() == "adapter":
                    await self._adapter()
                else:
                    await self._agent()
                delay = 1.0
            except (ConnectorError, Exception) as exc:                 # noqa: BLE001 — never let the loop die
                if not isinstance(exc, ConnectorError):
                    exc = ConnectorError("INTERNAL", f"{type(exc).__name__}: {exc}")
                self.stats["errors"] += 1
                self._all_state("unreachable", exc)
            await asyncio.sleep(delay * random.uniform(0.8, 1.2))
            delay = min(delay * 2, 60.0)

    # ---------------------------------------------------------------- publishing
    def _map_points(self) -> None:
        self.items_to_points = {}
        for p in self.table.points.values() if self.table else []:
            a = p.address
            if self._mode() == "adapter":
                self.items_to_points.setdefault(a["key"], []).append(p)
                continue
            it = self.probe.find(a["data_item"], a.get("device")) if self.probe else None
            if it is None:
                self.last[p.tag_id] = (None, Q.BAD_CONFIG_ERROR, ["POINT_NOT_FOUND"], None)
                self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, flags=["POINT_NOT_FOUND"])
                self.sink.event("mtconnect.data_item_unknown", "medium", f"{p.tag_id}: the agent has no data item "
                                f"'{a['data_item']}' in device '{a.get('device')}'", device=a.get("device"), attrs={"data_item": a["data_item"]})
                continue
            self.items_to_points.setdefault(it.id, []).append(p)

    def _pub(self, p, raw, ts: str | None, kind: str | None) -> None:
        a = p.address
        flags: list[str] = []
        q = Q.GOOD
        v = raw
        if kind == "condition":
            cond = self.conds.get(a.get("key") or self.items_key(p))
            lv, code, msg = cond.worst() if cond else ("UNAVAILABLE", "", "")
            f = a.get("field", "level")
            if lv == "UNAVAILABLE" and f == "level":
                v = None
            else:
                v = {"level": lv, "native_code": code, "message": msg, "active": len([x for x in (cond.active.values() if cond else []) if x[0] in ("WARNING", "FAULT")])}[f]
                if f == "level" and p.data_type not in ("string",):
                    v = LEVEL_NUM.get(lv)
        else:
            if isinstance(v, dict):
                if a.get("entry"):
                    v = v.get(a["entry"])
                    if isinstance(v, dict) and a.get("cell"):
                        v = v.get(a["cell"])
                    if v is None:
                        flags = ["ENTRY_NOT_FOUND"]
                        q = Q.UNCERTAIN
                elif p.data_type != "string":
                    v = len(v)
                else:
                    v = json.dumps(v, separators=(",", ":"))
            elif isinstance(v, list):
                nums = [float(x) for x in v if re.fullmatch(r"-?[\d.]+(e-?\d+)?", x, re.I)]
                how = a.get("series", "last")
                v = None if not nums else {"last": nums[-1], "mean": sum(nums) / len(nums), "min": min(nums), "max": max(nums)}[how]
        if v is None and not flags:
            res = (None, Q.BAD, ["UNAVAILABLE"], ts)
        elif v is None:
            res = (None, q, flags, ts)
        else:
            try:
                res = (coerce(v, p.data_type), q, flags, ts)
            except (TypeError, ValueError):
                res = (None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"], ts)
        self.last[p.tag_id] = res
        self.stats["values"] += 1
        self.sink.value(p.tag_id, res[0], res[1], ts=res[3], flags=res[2])

    def items_key(self, p) -> str:
        it = self.probe.find(p.address["data_item"], p.address.get("device")) if self.probe else None
        return it.id if it else p.address["data_item"]

    def _apply(self, streams: M.Streams) -> None:
        for o in streams.observations:
            self.stats["observations"] += 1
            pts = self.items_to_points.get(o.item_id)
            kind = None
            if o.level is not None:
                self.conds.setdefault(o.item_id, M.Conditions()).update(o.level, o.native_code, o.value or "")
                kind = "condition"
            if not pts:
                continue
            for p in pts:
                self._pub(p, o.value, ts_of(o.timestamp), kind)

    # ---------------------------------------------------------------- agent
    async def _probe(self, c: dict) -> None:
        self.probe = M.parse_probe(await self._get(c, "probe"))
        self.stats["probes"] += 1
        names = {d["name"] for d in self.probe.devices} | {d["uuid"] for d in self.probe.devices}
        for d in self.devices(self.config):
            if d not in names and d != "agent":
                self._set_state(d, "unreachable", ConnectorError("POINT_NOT_FOUND", f"the agent has no device '{d}'"))
        self._map_points()

    async def _current(self, c: dict) -> M.Streams:
        s = M.parse_streams(await self._get(c, "current"))
        self.conds = {}
        self._apply(s)
        self.next_seq, self.instance = s.next, s.instance_id
        return s

    async def _agent(self) -> None:
        c = self.config["connection"]
        prev = self.instance
        await self._probe(c)
        await self._current(c)
        if prev and self.instance and prev != self.instance:
            self.stats["restarts"] += 1
            self.sink.event("mtconnect.agent_restarted", "low", f"the agent restarted (instance {prev} -> {self.instance}); probe and current read again")
        names = {d["name"] for d in self.probe.devices} | {d["uuid"] for d in self.probe.devices}
        for d in self.devices(self.config):
            if d in names or d == "agent":
                self._set_state(d, "connected")
        self.last_msg = time.monotonic()
        if c.get("streaming", True):
            await self._stream(c)
        else:
            await self._poll(c)

    def _check(self, s: M.Streams) -> bool:
        """False when the agent restarted (new instance): probe and current again."""
        if self.instance and s.instance_id and s.instance_id != self.instance:
            self.stats["restarts"] += 1
            self.sink.event("mtconnect.agent_restarted", "low", f"the agent restarted (instance {self.instance} -> {s.instance_id}); "
                            "reading probe and current again")
            return False
        if self.next_seq is not None and s.first > self.next_seq:
            self.stats["gaps"] += 1
            self.sink.event("mtconnect.gap", "medium", f"observations {self.next_seq}–{s.first - 1} left the agent's buffer before "
                            "they were read", attrs={"from": self.next_seq, "to": s.first - 1})
        return True

    async def _poll(self, c: dict) -> None:
        scan = (self.config["acquisition"].get("default_scan_ms") or 1000) / 1000
        while True:
            await asyncio.sleep(scan)
            try:
                s = M.parse_streams(await self._get(c, "sample", **{"from": self.next_seq, "count": c.get("count", 1000)}))
            except ConnectorError as exc:
                if getattr(exc, "mtc_code", "") == "OUT_OF_RANGE":
                    self.stats["gaps"] += 1
                    self.sink.event("mtconnect.gap", "medium", "the agent's buffer moved past the next observation; reading current")
                    await self._current(c)
                    continue
                raise
            if not self._check(s):
                return
            self._apply(s)
            self.next_seq = s.next
            self.last_msg = time.monotonic()
            self.stats["parts"] += 1
            for d in self.state:
                if self.state[d] == "connected":
                    self.sink.device_ok(d)

    async def _stream(self, c: dict) -> None:
        heartbeat = c.get("heartbeat_ms", 10000)
        timeout = c.get("timeout_ms", 10000) / 1000
        while True:
            self.guard.check("SAMPLE")
            st = await http.open_stream("GET", self._url(c, "sample", **{"from": self.next_seq, "count": c.get("count", 1000),
                                                                          "interval": c.get("interval_ms", 1000), "heartbeat": heartbeat}),
                                        self._headers(c), ssl_context=self._ssl(c), timeout=timeout)
            try:
                ctype = st.response.headers.get("content-type", "")
                if st.response.status in (401, 403):
                    raise ConnectorError("AUTH_FAILED", f"HTTP {st.response.status} from the agent")
                if "multipart" not in ctype:                     # an error document, or an agent that does not stream
                    body = await st.body()
                    try:
                        s = M.parse_streams(body)
                    except ConnectorError as exc:
                        if getattr(exc, "mtc_code", "") == "OUT_OF_RANGE":
                            self.stats["gaps"] += 1
                            self.sink.event("mtconnect.gap", "medium", "the agent's buffer moved past the next observation; reading current")
                            await self._current(c)
                            continue
                        raise
                    if not self._check(s):
                        return
                    self._apply(s)
                    self.next_seq = s.next
                    self.sink.event("mtconnect.no_streaming", "low", "the agent answered without streaming; polling sample instead")
                    await self._poll(c)
                    return
                mp = http.Multipart(ctype)
                while True:
                    try:
                        chunk = await asyncio.wait_for(st.chunk(), max(heartbeat / 1000 * 3, timeout))
                    except asyncio.TimeoutError:
                        raise ConnectorError("TIMEOUT", f"no data and no heartbeat from the agent for {max(heartbeat / 1000 * 3, timeout):.0f} s") from None
                    if chunk is None:
                        raise ConnectorError("CONN_CLOSED", "the agent ended the stream")
                    for part in mp.feed(chunk):
                        if not part:
                            continue
                        try:
                            s = M.parse_streams(part)
                        except ConnectorError as exc:
                            if getattr(exc, "mtc_code", "") == "OUT_OF_RANGE":
                                raise
                            raise
                        self.stats["parts"] += 1
                        self.last_msg = time.monotonic()
                        if not self._check(s):
                            return
                        self._apply(s)
                        self.next_seq = s.next
                        for d in self.state:
                            if self.state[d] == "connected":
                                self.sink.device_ok(d)
            except ConnectorError as exc:
                if getattr(exc, "mtc_code", "") == "OUT_OF_RANGE":
                    self.stats["gaps"] += 1
                    self.sink.event("mtconnect.gap", "medium", "the agent's buffer moved past the next observation; reading current")
                    await self._current(c)
                    continue
                raise
            finally:
                st.close()

    # ---------------------------------------------------------------- adapter (SHDR)
    def _kinds(self) -> dict[str, str]:
        return {p.address["key"]: p.address.get("kind", "value") for p in (self.table.points.values() if self.table else [])}

    async def _open_adapter(self, c: dict):
        self.guard.check("CONNECT")
        try:
            return await asyncio.wait_for(asyncio.open_connection(c["host"], c.get("port", 7878)), c.get("timeout_ms", 10000) / 1000)
        except asyncio.TimeoutError:
            raise ConnectorError("CONN_TIMEOUT", f"{c['host']}:{c.get('port', 7878)}: no answer") from None
        except OSError as exc:
            raise ConnectorError("CONN_REFUSED", f"{c['host']}:{c.get('port', 7878)}: {exc.strerror or exc}") from None

    async def _adapter(self) -> None:
        c = self.config["connection"]
        r, w = await self._open_adapter(c)
        self._map_points()
        kinds = self._kinds()
        hb = c.get("heartbeat_ms", 10000) / 1000
        try:
            self.guard.check("PING")
            w.write(b"* PING\n")
            await w.drain()
            next_ping = time.monotonic() + hb
            self._set_state(ADAPTER, "connected")
            multiline = None
            while True:
                try:
                    line = await asyncio.wait_for(r.readline(), max(0.2, next_ping - time.monotonic()))
                except asyncio.TimeoutError:
                    if self.last_msg and time.monotonic() - self.last_msg > hb * 2:
                        raise ConnectorError("TIMEOUT", f"no line and no PONG from the adapter for {hb * 2:.0f} s") from None
                    self.guard.check("PING")
                    w.write(b"* PING\n")
                    await w.drain()
                    next_ping = time.monotonic() + hb
                    continue
                if not line:
                    raise ConnectorError("CONN_CLOSED", "the adapter closed the connection")
                self.last_msg = time.monotonic()
                text = line.decode("utf-8", "replace").rstrip("\r\n")
                if multiline:
                    if text.startswith(multiline):
                        multiline = None
                    continue
                if text.startswith("* "):
                    m = re.match(r"\* PONG\s*(\d+)?", text)
                    if m:
                        if m.group(1):
                            hb = int(m.group(1)) / 1000
                        self.sink.device_ok(ADAPTER)
                    else:
                        k, _, v = text[2:].partition(":")
                        self.adapter_info[k.strip()] = v.strip()
                    continue
                if "--multiline--" in text:
                    multiline = "--multiline--" + text.split("--multiline--", 1)[1].split("|", 1)[0]
                    continue
                if "|@ASSET@|" in text or "|@REMOVE_ASSET@|" in text or "|@REMOVE_ALL_ASSETS@|" in text:
                    continue
                self.stats["lines"] += 1
                ts, entries = M.parse_shdr(text, kinds)
                t = ts_of(ts) if ts else None
                for key, v, extra in entries:
                    self.stats["observations"] += 1
                    if "level" in extra:
                        self.conds.setdefault(key, M.Conditions()).update(extra["level"], extra.get("native_code", ""), v or "")
                    for p in self.items_to_points.get(key, []):
                        if "level" in extra:
                            self._pub(p, v, t, "condition")
                        elif p.address.get("kind") == "message":
                            self._pub(p, extra.get("native_code") if p.address.get("field") == "native_code" else v, t, None)
                        else:
                            self._pub(p, v, t, None)
        finally:
            w.close()

    # ---------------------------------------------------------------- admin
    async def test_connection(self, config: dict) -> dict:
        c = config["connection"]
        old = self.config
        self.config = config
        t0 = time.monotonic()
        try:
            if c.get("mode", "agent") == "adapter":
                info = await self._listen(c, config.get("acquisition", {}).get("test_listen_s") or c.get("test_listen_s", 3))
                ok = bool(info["lines"]) or info.get("pong")
                keys = {p["address"]["key"] for p in config["points"]}
                info["points_found"] = f"{len(keys & set(info['keys']))} of {len(keys)}"
                info["keys"] = ", ".join(sorted(info["keys"])[:20])
                return {"devices": [{"id": ADAPTER, "ok": True, "latency_ms": round((time.monotonic() - t0) * 1000, 1), "info": info}
                                    if ok else {"id": ADAPTER, "ok": False, "latency_ms": round((time.monotonic() - t0) * 1000, 1),
                                                "error": {"code": "TIMEOUT", "message": "connected, but the adapter sent nothing (not even a PONG)"}}]}
            probe = M.parse_probe(await self._get(c, "probe"))
            cur = M.parse_streams(await self._get(c, "current"))
            lat = round((time.monotonic() - t0) * 1000, 1)
            names = {d["name"]: d for d in probe.devices}
            names.update({d["uuid"]: d for d in probe.devices if d["uuid"]})
            out = []
            for dev in self.devices(config):
                d = names.get(dev)
                if d is None and dev != "agent":
                    out.append({"id": dev, "ok": False, "latency_ms": lat, "error": {"code": "POINT_NOT_FOUND",
                                "message": f"the agent has no device '{dev}' (it has: {', '.join(x['name'] for x in probe.devices)})"}})
                    continue
                pts = [p for p in config["points"] if p["address"].get("device") == dev]
                found = sum(1 for p in pts if probe.find(p["address"]["data_item"], dev))
                avail = next((o.value for o in cur.observations if o.device == (d or {}).get("name") and probe.items.get(o.item_id)
                              and probe.items[o.item_id].type == "AVAILABILITY"), None)
                out.append({"id": dev, "ok": True, "latency_ms": lat, "info": {
                    "version": probe.version, "instance_id": probe.instance_id, "devices": ", ".join(x["name"] for x in probe.devices),
                    "data_items": (d or {}).get("data_items", len(probe.items)), "availability": avail or "UNAVAILABLE",
                    "buffer": f"{cur.first}–{cur.last}", "points_found": f"{found} of {len(pts)}"}})
            return {"devices": out}
        except ConnectorError as exc:
            return {"devices": [{"id": d, "ok": False, "latency_ms": round((time.monotonic() - t0) * 1000, 1), "error": exc.as_dict()}
                                for d in self.devices(config)]}
        finally:
            self.config = old

    async def _listen(self, c: dict, seconds: float) -> dict:
        r, w = await self._open_adapter(c)
        keys: dict[str, dict] = {}
        info = {"lines": 0, "pong": False, "keys": keys}
        try:
            self.guard.check("PING")
            w.write(b"* PING\n")
            await w.drain()
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                try:
                    line = await asyncio.wait_for(r.readline(), end - time.monotonic())
                except asyncio.TimeoutError:
                    break
                if not line:
                    break
                text = line.decode("utf-8", "replace").rstrip("\r\n")
                if text.startswith("* PONG"):
                    info["pong"] = True
                    continue
                if text.startswith("* ") or "@ASSET@" in text or "--multiline--" in text:
                    continue
                info["lines"] += 1
                _, entries = M.parse_shdr(text, {})
                for k, v, extra in entries:
                    keys[k] = {"value": v, **extra}
        finally:
            w.close()
        return info

    async def browse(self, args: dict) -> dict:
        cfg = args.get("config") or self.config
        c = cfg["connection"]
        path = args.get("path") or ""
        if c.get("mode", "agent") == "adapter":
            info = await self._listen(c, args.get("listen_s", 5))
            items = []
            for k, x in sorted(info["keys"].items()):
                kind = "condition" if "level" in x else "data_set" if isinstance(x["value"], dict) else "value"
                v = x["value"]
                dt = "string" if kind == "condition" or not _numeric(v) else "float"
                items.append({"path": k, "name": k, "kind": "variable", "has_children": False, "data_type": dt,
                              "address": {"key": k, **({"kind": kind} if kind != "value" else {})},
                              "info": {"sample": x.get("level") if kind == "condition" else (json.dumps(v) if isinstance(v, dict) else v),
                                       **({"kind": kind} if kind != "value" else {})}})
            return {"items": items}
        probe = M.parse_probe(await self._get(c, "probe"))
        cur = M.parse_streams(await self._get(c, "current"))
        latest = {o.item_id: o for o in cur.observations}
        if not path:
            return {"items": [{"path": d["name"], "name": d["name"], "kind": "folder", "has_children": True,
                               "info": {"uuid": d["uuid"], "kind": d["kind"], "data_items": d["data_items"], **({"description": d["description"]} if d["description"] else {})}}
                              for d in probe.devices]}
        dev, _, comp = path.partition("/")
        items_here = [it for it in probe.items.values() if it.device == dev and it.component == comp]
        subs = sorted({it.component[len(comp) + 1 if comp else 0:].split("/")[0] for it in probe.items.values()
                       if it.device == dev and (it.component.startswith(comp + "/") if comp else it.component)})
        out = [{"path": f"{dev}/{comp + '/' if comp else ''}{s}", "name": s, "kind": "folder", "has_children": True} for s in subs]
        for it in items_here:
            o = latest.get(it.id)
            sample = None
            if o is not None:
                sample = o.level if o.level else (json.dumps(o.value) if isinstance(o.value, (dict, list)) else o.value)
            numeric = it.category == "SAMPLE" or it.type in NUMERIC_EVENTS or (it.category == "EVENT" and _numeric(sample))
            dt = "float" if numeric and it.representation not in ("DATA_SET", "TABLE") else "string"
            out.append({"path": f"{path}#{it.id}", "name": it.name or it.id, "kind": "variable", "has_children": False, "data_type": dt,
                        "address": {"device": dev, "data_item": it.id}, "info": {
                            "category": it.category, "type": it.type + (f":{it.sub_type}" if it.sub_type else ""),
                            **({"unit": it.units} if it.units else {}), **({"representation": it.representation} if it.representation != "VALUE" else {}),
                            "sample": "UNAVAILABLE" if o is not None and o.value is None and not o.level else sample}})
        if not out:
            raise ConnectorError("POINT_NOT_FOUND", f"'{path}': no such device or component")
        return {"items": out}

    async def read_now(self, args: dict) -> dict:
        out = []
        for t in args.get("tag_ids") or []:
            v = self.last.get(t)
            out.append({"t": t, "ts": now_iso(), **({"v": v[0], "q": v[1], **({"f": v[2]} if v[2] else {})} if v else {"v": None, "q": Q.UNCERTAIN, "f": ["NOT_RECEIVED"]})})
        addrs = args.get("addresses") or []
        if addrs and self._mode() != "adapter":
            c = self.config["connection"]
            probe = M.parse_probe(await self._get(c, "probe"))
            cur = M.parse_streams(await self._get(c, "current"))
            latest = {o.item_id: o for o in cur.observations}
            for a in addrs:
                addr, dt = a["address"], a.get("data_type", "string")
                it = probe.find(addr.get("data_item", ""), addr.get("device"))
                o = latest.get(it.id) if it else None
                if o is None:
                    out.append({"address": addr, "v": None, "q": Q.BAD_CONFIG_ERROR, "f": ["POINT_NOT_FOUND"], "ts": now_iso()})
                    continue
                v = o.level if o.level else o.value
                try:
                    out.append({"address": addr, "v": None if v is None else coerce(v if not isinstance(v, (dict, list)) else json.dumps(v), dt),
                                "q": Q.GOOD if v is not None else Q.BAD, "ts": ts_of(o.timestamp) or now_iso()})
                except (TypeError, ValueError):
                    out.append({"address": addr, "v": None, "q": Q.BAD_CONFIG_ERROR, "f": ["TYPE_MISMATCH"], "ts": now_iso()})
        return {"values": out}

    async def diagnostics(self) -> dict:
        return {**self.stats, "mode": self._mode(), "instance_id": self.instance, "next_sequence": self.next_seq,
                **({"adapter": self.adapter_info} if self.adapter_info else {}),
                **({"agent_version": self.probe.version} if self.probe else {})}


def _numeric(v) -> bool:
    return isinstance(v, (int, float)) or (isinstance(v, str) and bool(re.fullmatch(r"-?\d+(\.\d+)?([eE]-?\d+)?", v)))
