"""gRPC connector (spec OSS-DAQ-CON-001 section 15.45), two modes on Opcare's own HTTP/2, HPACK, protobuf and gRPC code
(no gRPC or protobuf library in the image):

  gnmi     — streaming telemetry from network devices (switches, routers, firewalls, optical and 5G gear, gNMI-capable
             industrial switches) with OpenConfig or vendor YANG paths: Capabilities, then one Subscribe (STREAM; SAMPLE,
             ON_CHANGE or TARGET_DEFINED per path) or periodic Get. JSON / JSON_IETF containers are flattened into leaf
             paths; counters can be published as per-second rates.
  generic  — any gRPC service that offers server reflection: request messages are built from the configuration (JSON),
             responses decoded with the descriptors the server sends, and each point takes one value with a JSON pointer
             (plus [key=value] filters). Unary methods are polled at the point's scan rate; server-streaming methods are
             kept open and every message is used.

Read-only (spec 12 rule 10): in gnmi mode only Capabilities, Get and Subscribe are ever called (Set is not even
defined in gnmi.py). In generic mode a method is called only when its name starts with a read verb (Get, List, Read,
Query, Search, Watch, Subscribe, Stream, Fetch, Describe, Lookup, Find, Count, Check, Monitor) and the server
describes it as unary or server-streaming; anything else is refused before a request is sent (event grpc.method_refused,
points BAD_CONFIG_ERROR).
"""
from __future__ import annotations

import asyncio
import json
import random
import re
import ssl
import time

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso
from opcare_connector_sdk.records import coerce, leaves as json_leaves, pointer_get

from . import gnmi as N
from . import grpc as G
from . import protobuf as pb
from .reflection import SERVICES as REFLECTION_SERVICES
from .reflection import Reflection

DEVICE = "server"
READ_VERBS = ("Get", "List", "Read", "Query", "Search", "Watch", "Subscribe", "Stream", "Fetch", "Describe", "Lookup", "Find",
              "Count", "Check", "Monitor")
READ_METHOD = re.compile(r"^(%s)([A-Z0-9_]|$)" % "|".join(READ_VERBS))
M = ".gnmi."


def read_verb(method: str) -> bool:
    return bool(READ_METHOD.match(method.rsplit("/", 1)[-1]))


def split_method(method: str) -> tuple[str, str]:
    m = method.lstrip("/")
    svc, _, name = m.rpartition("/")
    if not svc or not name:
        raise ConnectorError("ADDR_INVALID", f"'{method}': a method is 'package.Service/Method'")
    return svc, name


def canon(path: str) -> str:
    return N.path_text(N.parse_path(path))


def _ns_iso(ns: int) -> str | None:
    if not ns:
        return None
    t = ns / 1e9
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + f".{int((t % 1) * 1000):03d}Z"


class GrpcConnector(Connector):
    type = "grpc"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.tasks: list[asyncio.Task] = []
        self.ch: G.Channel | None = None
        self.state: str | None = None
        self.last: dict[str, tuple] = {}                     # tag -> (value, quality, flags, ts)
        self.prev: dict[str, tuple[float, float]] = {}       # tag -> (counter, seconds) for rates
        self.caps: dict = {}
        self.refused: dict[str, str] = {}                    # method -> reason
        self.bad_paths: set[str] = set()                     # gNMI paths a Get was refused for
        self.reported: set[str] = set()                      # … and already reported in an event
        self.last_msg: float | None = None
        self.stats = {"connects": 0, "messages": 0, "notifications": 0, "updates": 0, "values": 0, "calls": 0, "errors": 0,
                      "refused": 0, "unmatched_paths": 0}
        self.guard = ReadOnlyGuard("grpc", ALLOW["grpc"])     # replaced in start() by one that reports blocks

    def devices(self, config: dict) -> list[str]:
        return [DEVICE]

    def device_of(self, address: dict) -> str:
        return DEVICE

    # ---------------------------------------------------------------- config
    async def validate(self, config: dict) -> list[str]:
        errs = []
        c = config["connection"]
        mode = c.get("mode", "gnmi")
        if c.get("auth") == "password" and not (c.get("username") and c.get("password_ref")):
            errs.append("connection: auth 'password' needs username and password_ref")
        if c.get("auth") == "bearer" and not c.get("token_ref"):
            errs.append("connection: auth 'bearer' needs token_ref")
        for k in c.get("metadata") or {}:
            if k.lower() in ("authorization", "username", "password") or k.startswith(":") or k.lower().startswith("grpc-"):
                errs.append(f"connection/metadata: '{k}' cannot be set here (use auth)")
        for p in config["points"]:
            a, t = p["address"], p["tag_id"]
            if mode == "gnmi":
                if "path" not in a:
                    errs.append(f"{t}: gnmi mode needs a path")
                    continue
                try:
                    pp = N.parse_path(a["path"])
                    if any(v == "*" for e in pp["elem"] for v in (e.get("key") or {}).values()) or any(e["name"] in ("*", "...") for e in pp["elem"]):
                        errs.append(f"{t}: wildcards are not allowed in a point's path (browse to pick the leaf)")
                except N.PathError as exc:
                    errs.append(f"{t}: {exc}")
                if a.get("rate") and p["data_type"] not in ("float", "double"):
                    errs.append(f"{t}: a rate is a float or double")
            else:
                if "method" not in a or "pointer" not in a:
                    errs.append(f"{t}: generic mode needs method and pointer")
                    continue
                try:
                    split_method(a["method"])
                except ConnectorError as exc:
                    errs.append(f"{t}: {exc.message}")
                    continue
                if not read_verb(a["method"]):
                    errs.append(f"{t}: {a['method']} is not a read method (spec 12 rule 10: the name must start with "
                                f"{', '.join(READ_VERBS)})")
                if not a["pointer"].startswith("/") and a["pointer"] != "":
                    errs.append(f"{t}: '{a['pointer']}' is not a JSON pointer (it starts with /)")
        return errs

    # ---------------------------------------------------------------- connection
    def _ssl(self, c: dict) -> ssl.SSLContext | None:
        t = c.get("tls") or {}
        if not t.get("enabled"):
            return None
        ctx = ssl.create_default_context()
        if t.get("ca_cert_ref"):
            ctx.load_verify_locations(cadata=self.secret(t["ca_cert_ref"]))
        if t.get("insecure_skip_verify"):
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        if t.get("client_cert_ref"):
            ctx.load_cert_chain(str(self.secret_path(t["client_cert_ref"])), str(self.secret_path(t["client_key_ref"])) if t.get("client_key_ref") else None)
        return ctx

    def _metadata(self, c: dict) -> dict:
        md = dict(c.get("metadata") or {})
        if c.get("auth") == "password":
            md["username"] = c["username"]
            md["password"] = self.secret(c["password_ref"]).strip()
        elif c.get("auth") == "bearer":
            md["authorization"] = f"Bearer {self.secret(c['token_ref']).strip()}"
        return md

    async def _channel(self, c: dict) -> G.Channel:
        ch = G.Channel(f"{c['host']}:{c['port']}", tls=self._ssl(c), metadata=self._metadata(c), authority=c.get("authority"),
                       timeout=c.get("call_timeout_ms", 10000) / 1000, guard=self.guard)
        await ch.connect()
        return ch

    # ---------------------------------------------------------------- lifecycle
    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        self.guard = ReadOnlyGuard("grpc", ALLOW["grpc"], on_block=lambda r: sink.event(
            "guard.blocked", "critical", f"Blocked gRPC {r}", attrs={"request": r}))
        self.tasks = [asyncio.create_task(self._run())]

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        return False                                           # subscriptions and calls depend on the points: restart

    async def stop(self) -> None:
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.tasks = []
        if self.ch:
            await self.ch.close()
            self.ch = None

    def _set_state(self, state: str, exc=None) -> None:
        if state != self.state:
            self.state = state
            self.sink.device_state(DEVICE, state, exc)
        elif state == "connected":
            self.sink.device_ok(DEVICE)

    async def _run(self) -> None:
        c = self.config["connection"]
        delay = 1.0
        while True:
            try:
                self.ch = await self._channel(c)
                self.stats["connects"] += 1
                if c.get("mode", "gnmi") == "gnmi":
                    await self._gnmi(c)
                else:
                    await self._generic(c)
                delay = 1.0
            except ConnectorError as exc:
                self.stats["errors"] += 1
                self._set_state("unreachable", exc)
            finally:
                if self.ch:
                    await self.ch.close()
                    self.ch = None
            await asyncio.sleep(delay * random.uniform(0.8, 1.2))
            delay = min(delay * 2, 60.0)

    # ---------------------------------------------------------------- publishing
    def _publish(self, p, raw, ts: str | None, secs: float | None = None) -> None:
        if raw is None:
            res = (None, Q.BAD, ["NULL"], ts)
        elif p.address.get("rate"):
            try:
                v = float(raw)
            except (TypeError, ValueError):
                res = (None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"], ts)
            else:
                now = secs if secs is not None else time.time()
                before = self.prev.get(p.tag_id)
                self.prev[p.tag_id] = (v, now)
                if before is None or now <= before[1]:
                    return                                     # the first sample of a rate
                if v < before[0]:
                    return                                     # the counter was reset or wrapped
                res = ((v - before[0]) / (now - before[1]) * float(p.address.get("rate_factor", 1)), Q.GOOD, [], ts)
        else:
            try:
                res = (coerce(raw, p.data_type), Q.GOOD, [], ts)
            except TypeError:
                res = (None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"], ts)
        self.last[p.tag_id] = res
        self.stats["values"] += 1
        self.sink.value(p.tag_id, res[0], res[1], ts=res[3], flags=res[2])

    def _bad(self, points, q: int, flag: str) -> None:
        for p in points:
            self.last[p.tag_id] = (None, q, [flag], None)
            self.sink.value(p.tag_id, None, q, flags=[flag])

    # ---------------------------------------------------------------- gNMI
    async def _capabilities(self, ch: G.Channel) -> dict:
        raw = await ch.unary(f"/{N.SERVICE}/Capabilities", N.G.encode(M + "CapabilityRequest", {}), guard_name="GNMI_CAPABILITIES")
        return N.G.decode(M + "CapabilityResponse", raw)

    def _encoding(self, c: dict) -> str:
        want = c.get("encoding", "JSON_IETF")
        have = self.caps.get("supported_encodings") or []
        if have and want not in have:
            for alt in ("JSON_IETF", "JSON", "PROTO", "ASCII"):
                if alt in have:
                    return alt
        return want

    def _by_path(self) -> dict[str, list]:
        out: dict[str, list] = {}
        for p in self.table.points.values() if self.table else []:
            out.setdefault(canon(p.address["path"]), []).append(p)
        return out

    def _notification(self, n: dict, by_path: dict) -> None:
        self.stats["notifications"] += 1
        for path, v, ts in N.notification_leaves(n):
            self.stats["updates"] += 1
            pts = by_path.get(path)
            if not pts:
                self.stats["unmatched_paths"] += 1
                continue
            for p in pts:
                self._publish(p, v, _ns_iso(ts), ts / 1e9 if ts else None)

    async def _gnmi(self, c: dict) -> None:
        ch = self.ch
        try:
            self.caps = await self._capabilities(ch)
        except G.GrpcError as exc:
            if exc.status in (7, 16):
                raise
            self.caps = {}                                     # some targets do not implement Capabilities
        self._set_state("connected")
        by_path = self._by_path()
        if not by_path:
            await ch.conn.closed.wait()
            return
        if c.get("gnmi_method", "subscribe") == "get":
            await self._gnmi_poll(c, by_path)
        else:
            await self._gnmi_subscribe(c, by_path)

    async def _gnmi_poll(self, c: dict, by_path: dict) -> None:
        classes = self.table.scan_classes()
        next_due = {ms: time.monotonic() for ms in classes}
        while True:
            now = time.monotonic()
            for ms, pts in classes.items():
                if now < next_due[ms]:
                    continue
                next_due[ms] = now + ms / 1000
                paths = sorted({canon(p.address["path"]) for p in pts})
                good = [x for x in paths if x not in self.bad_paths]
                # a Get is all-or-nothing: paths the target refused are asked for one by one, so they cannot spoil the rest
                for batch in ([good] if good else []) + [[x] for x in paths if x in self.bad_paths]:
                    await self._gnmi_get(c, batch, by_path)
                self._set_state("connected")
            await asyncio.sleep(max(0.01, min(next_due.values()) - time.monotonic()))

    async def _gnmi_get(self, c: dict, paths: list[str], by_path: dict) -> None:
        req = {"path": [N.parse_path(x) for x in paths], "type": c.get("data_type", "ALL"), "encoding": self._encoding(c)}
        if c.get("target"):
            req["prefix"] = {"target": c["target"]}
        try:
            raw = await self.ch.unary(f"/{N.SERVICE}/Get", N.G.encode(M + "GetRequest", req), guard_name="GNMI_GET")
        except G.GrpcError as exc:
            if exc.status not in (5, 3):                          # NOT_FOUND / INVALID_ARGUMENT: the paths, not the target
                raise
            if len(paths) > 1:
                self.bad_paths.update(paths)                      # find the culprit(s) one by one
                for x in paths:
                    await self._gnmi_get(c, [x], by_path)
                return
            if paths[0] not in self.reported:
                self.reported.add(paths[0])
                self.sink.event("grpc.path_error", "medium", f"gNMI Get {paths[0]}: {exc.message}", device=DEVICE, attrs={"path": paths[0]})
            self.bad_paths.add(paths[0])
            self._bad(by_path[paths[0]], Q.BAD_CONFIG_ERROR, "PATH_NOT_FOUND")
            return
        self.stats["calls"] += 1
        self.stats["messages"] += 1
        self.last_msg = time.monotonic()
        if len(paths) == 1:
            self.bad_paths.discard(paths[0])
            self.reported.discard(paths[0])
        for n in N.G.decode(M + "GetResponse", raw).get("notification", []):
            self._notification(n, by_path)

    def _subscription_list(self, c: dict, by_path: dict) -> dict:
        subs = {}
        silence = c.get("silence_s", 0)
        for path, pts in by_path.items():
            p = pts[0]
            mode = p.address.get("mode", "sample").upper()
            interval = min(x.address.get("sample_interval_ms", x.scan_ms) for x in pts)
            s = {"path": N.parse_path(p.address["path"]), "mode": mode}
            if mode == "SAMPLE":
                s["sample_interval"] = int(interval) * 1_000_000
            if mode in ("ON_CHANGE", "TARGET_DEFINED") and silence:
                s["heartbeat_interval"] = int(silence * 1e9 / 2)
            subs[path] = s
        sl = {"subscription": list(subs.values()), "mode": "STREAM", "encoding": self._encoding(c)}
        if c.get("target"):
            sl["prefix"] = {"target": c["target"]}
        if c.get("updates_only"):
            sl["updates_only"] = True
        return sl

    async def _gnmi_subscribe(self, c: dict, by_path: dict) -> None:
        call = await self.ch.open(f"/{N.SERVICE}/Subscribe", guard_name="GNMI_SUBSCRIBE")
        await call.send(N.G.encode(M + "SubscribeRequest", {"subscribe": self._subscription_list(c, by_path)}))
        silence = c.get("silence_s", 0)
        synced = False
        try:
            while True:
                try:
                    msg = await (asyncio.wait_for(call.recv(), silence) if silence else call.recv())
                except asyncio.TimeoutError:
                    raise ConnectorError("TIMEOUT", f"no gNMI update for {silence} s") from None
                except G.GrpcError as exc:
                    if exc.status in (5, 3) and not synced:
                        self._bad(self.table.points.values(), Q.BAD_CONFIG_ERROR, "PATH_NOT_FOUND")
                        self.sink.event("grpc.path_error", "medium", f"gNMI Subscribe: {exc.message}", device=DEVICE)
                    raise
                if msg is None:
                    raise ConnectorError("CONN_CLOSED", "the target ended the subscription")
                self.stats["messages"] += 1
                self.last_msg = time.monotonic()
                r = N.G.decode(M + "SubscribeResponse", msg)
                if r.get("sync_response"):
                    synced = True
                    self.sink.event("grpc.synced", "info", "gNMI subscription synchronised", device=DEVICE)
                if "error" in r:
                    raise ConnectorError("PROTOCOL_ERROR", f"gNMI error {r['error'].get('message', '')}")
                if "update" in r:
                    self._set_state("connected")
                    self._notification(r["update"], by_path)
        finally:
            await call.cancel()

    # ---------------------------------------------------------------- generic gRPC
    async def _describe(self, refl: Reflection, method: str) -> dict:
        svc, name = split_method(method)
        if not read_verb(method):
            raise ConnectorError("OP_FORBIDDEN", f"{method}: not a read method (spec 12 rule 10)")
        try:
            methods = await refl.describe(svc)
        except G.GrpcError as exc:
            raise ConnectorError("POINT_NOT_FOUND", f"{svc}: {exc.message}") from None
        m = next((x for x in methods if x["name"] == name), None)
        if m is None:
            raise ConnectorError("POINT_NOT_FOUND", f"{method}: the service has no such method")
        if m["client_streaming"]:
            raise ConnectorError("OP_FORBIDDEN", f"{method}: client-streaming and bidirectional methods are refused (spec 12 rule 10)")
        return m

    async def _call(self, ch: G.Channel, reg: pb.Registry, method: str, m: dict, request: dict, first_only: bool = True):
        svc, name = split_method(method)
        body = reg.encode(m["input"], request or {})
        if not m["server_streaming"]:
            raw = await ch.unary(f"/{svc}/{name}", body, guard_name="READ_METHOD")
            self.stats["calls"] += 1
            return pb.to_json(reg.decode(m["output"], raw, defaults=True))
        call = await ch.open(f"/{svc}/{name}", timeout=None, guard_name="READ_METHOD")
        await call.send(body, end=True)
        try:
            msg = await asyncio.wait_for(call.recv(), ch.timeout)
        except asyncio.TimeoutError:
            raise ConnectorError("TIMEOUT", f"{method}: no message in {ch.timeout:.0f} s") from None
        finally:
            await call.cancel()
        self.stats["calls"] += 1
        return None if msg is None else pb.to_json(reg.decode(m["output"], msg, defaults=True))

    def _apply(self, doc, pts) -> None:
        self.stats["messages"] += 1
        self.last_msg = time.monotonic()
        for p in pts:
            try:
                raw = pointer_get(doc, p.address["pointer"]) if p.address["pointer"] else doc
            except KeyError:
                self._publish_missing(p)
                continue
            self._publish(p, raw, None)

    def _publish_missing(self, p) -> None:
        self.last[p.tag_id] = (None, Q.BAD_CONFIG_ERROR, ["POINTER_NOT_FOUND"], None)
        self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, flags=["POINTER_NOT_FOUND"])

    async def _generic(self, c: dict) -> None:
        refl = Reflection(self.ch, self.ch.timeout)
        try:
            groups: dict[tuple, list] = {}
            for p in self.table.points.values():
                key = (p.address["method"], json.dumps(p.address.get("request") or {}, sort_keys=True))
                groups.setdefault(key, []).append(p)
            described: dict[str, dict] = {}
            for method in sorted({k[0] for k in groups}):
                try:
                    described[method] = await self._describe(refl, method)
                except ConnectorError as exc:
                    if exc.code not in ("OP_FORBIDDEN", "POINT_NOT_FOUND"):
                        raise
                    pts = [p for k, v in groups.items() if k[0] == method for p in v]
                    if method not in self.refused:
                        self.refused[method] = exc.message
                        self.stats["refused"] += exc.code == "OP_FORBIDDEN"
                        self.sink.event("grpc.method_refused" if exc.code == "OP_FORBIDDEN" else "grpc.method_unknown",
                                        "high" if exc.code == "OP_FORBIDDEN" else "medium", exc.message, device=DEVICE,
                                        attrs={"method": method})
                    self._bad(pts, Q.BAD_CONFIG_ERROR, "METHOD_REFUSED" if exc.code == "OP_FORBIDDEN" else "METHOD_NOT_FOUND")
        finally:
            await refl.close()
        self._set_state("connected")
        reg = refl.registry
        tasks = []
        unary: dict[int, list] = {}
        for (method, req), pts in groups.items():
            m = described.get(method)
            if m is None:
                continue
            if m["server_streaming"]:
                tasks.append(asyncio.create_task(self._stream(c, reg, method, m, json.loads(req), pts)))
            else:
                for p in pts:
                    unary.setdefault(p.scan_ms, []).append(p)
        if unary:
            tasks.append(asyncio.create_task(self._poll_unary(reg, described, unary)))
        if not tasks:
            await self.ch.conn.closed.wait()
            raise ConnectorError("CONN_CLOSED", "the server closed the connection")
        try:
            done, _ = await asyncio.wait({*tasks, asyncio.ensure_future(self.ch.conn.closed.wait())}, return_when=asyncio.FIRST_COMPLETED)
            for t in done:
                if t in tasks and t.exception():
                    raise t.exception()
            raise ConnectorError("CONN_CLOSED", "the server closed the connection")
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _poll_unary(self, reg, described, classes: dict[int, list]) -> None:
        next_due = {ms: time.monotonic() for ms in classes}
        while True:
            now = time.monotonic()
            for ms, pts in classes.items():
                if now < next_due[ms]:
                    continue
                next_due[ms] = now + ms / 1000
                calls: dict[tuple, list] = {}
                for p in pts:
                    calls.setdefault((p.address["method"], json.dumps(p.address.get("request") or {}, sort_keys=True)), []).append(p)
                for (method, req), group in calls.items():
                    try:
                        doc = await self._call(self.ch, reg, method, described[method], json.loads(req))
                    except G.GrpcError as exc:
                        if exc.status in (16, 7, 14):
                            raise
                        self.stats["errors"] += 1
                        self._bad(group, Q.BAD_CONFIG_ERROR if exc.status in (3, 5, 12) else Q.BAD, f"GRPC_{G.STATUS.get(exc.status, exc.status)}")
                        continue
                    except pb.ProtoError as exc:
                        self._bad(group, Q.BAD_CONFIG_ERROR, "REQUEST_INVALID")
                        self.sink.event("grpc.request_invalid", "medium", f"{method}: {exc}", device=DEVICE)
                        continue
                    self._set_state("connected")
                    self._apply(doc, group)
            await asyncio.sleep(max(0.01, min(next_due.values()) - time.monotonic()))

    async def _stream(self, c: dict, reg, method: str, m: dict, request: dict, pts) -> None:
        svc, name = split_method(method)
        silence = c.get("silence_s", 0)
        call = await self.ch.open(f"/{svc}/{name}", guard_name="READ_METHOD")
        try:
            await call.send(reg.encode(m["input"], request), end=True)
            while True:
                try:
                    msg = await (asyncio.wait_for(call.recv(), silence) if silence else call.recv())
                except asyncio.TimeoutError:
                    raise ConnectorError("TIMEOUT", f"{method}: no message for {silence} s") from None
                if msg is None:
                    raise ConnectorError("CONN_CLOSED", f"{method}: the server ended the stream")
                self._set_state("connected")
                self._apply(pb.to_json(reg.decode(m["output"], msg, defaults=True)), pts)
        finally:
            await call.cancel()

    # ---------------------------------------------------------------- admin
    async def _with_channel(self, config: dict):
        c = config["connection"]
        if self.ch is not None and self.ch.alive and c == self.config.get("connection"):
            return self.ch, False
        return await self._channel(c), True

    async def test_connection(self, config: dict) -> dict:
        t0 = time.monotonic()
        c = config["connection"]
        ch = None
        own = False
        try:
            ch, own = await self._with_channel(config)
            info: dict = {"target": f"{c['host']}:{c['port']}", "tls": bool((c.get("tls") or {}).get("enabled"))}
            if c.get("mode", "gnmi") == "gnmi":
                caps = await self._capabilities(ch)
                info.update({"gnmi_version": caps.get("gNMI_version", ""), "encodings": ", ".join(caps.get("supported_encodings", [])),
                             "models": len(caps.get("supported_models", []))})
                paths = sorted({canon(p["address"]["path"]) for p in config["points"] if "path" in p.get("address", {})})[:20]
                if paths:
                    found = 0
                    for x in paths:
                        try:
                            await ch.unary(f"/{N.SERVICE}/Get", N.G.encode(M + "GetRequest", {"path": [N.parse_path(x)], "encoding": c.get("encoding", "JSON_IETF")}),
                                           guard_name="GNMI_GET")
                            found += 1
                        except G.GrpcError as exc:
                            if exc.status in (16, 7):
                                raise
                    info["paths_found"] = f"{found} of {len(paths)}"
            else:
                refl = Reflection(ch, ch.timeout)
                try:
                    svcs = [s for s in await refl.services() if s not in REFLECTION_SERVICES]
                    info["reflection"] = refl.version
                    info["services"] = ", ".join(svcs[:10])
                    methods = sorted({p["address"]["method"] for p in config["points"] if "method" in p.get("address", {})})
                    ok, bad = 0, []
                    for meth in methods:
                        try:
                            await self._describe(refl, meth)
                            ok += 1
                        except ConnectorError as exc:
                            bad.append(exc.message)
                    info["methods_ok"] = f"{ok} of {len(methods)}"
                    if bad:
                        info["refused"] = "; ".join(bad)[:500]
                finally:
                    await refl.close()
            return {"devices": [{"id": DEVICE, "ok": True, "latency_ms": round((time.monotonic() - t0) * 1000, 1), "info": info}]}
        except ConnectorError as exc:
            return {"devices": [{"id": DEVICE, "ok": False, "latency_ms": round((time.monotonic() - t0) * 1000, 1), "error": exc.as_dict()}]}
        finally:
            if own and ch:
                await ch.close()

    async def browse(self, args: dict) -> dict:
        cfg = args.get("config") or self.config
        c = cfg["connection"]
        ch, own = await self._with_channel(cfg)
        try:
            if c.get("mode", "gnmi") == "gnmi":
                return await self._browse_gnmi(ch, c, args)
            return await self._browse_generic(ch, args)
        finally:
            if own:
                await ch.close()

    async def _browse_gnmi(self, ch, c: dict, args: dict) -> dict:
        path = args.get("path") or "/"
        try:
            base = canon(path)
        except N.PathError as exc:
            raise ConnectorError("ADDR_INVALID", str(exc)) from None
        req = {"path": [N.parse_path(base)], "encoding": self._encoding(c) if self.caps else c.get("encoding", "JSON_IETF")}
        if c.get("target"):
            req["prefix"] = {"target": c["target"]}
        try:
            raw = await ch.unary(f"/{N.SERVICE}/Get", N.G.encode(M + "GetRequest", req), guard_name="GNMI_GET")
        except G.GrpcError as exc:
            raise ConnectorError("POINT_NOT_FOUND" if exc.status == 5 else exc.code, exc.message) from None
        lv = [x for n in N.G.decode(M + "GetResponse", raw).get("notification", []) for x in N.notification_leaves(n)]
        children: dict[str, dict] = {}
        root = "" if base == "/" else base
        for p, v, _ in lv:
            if p.startswith(root + "[") and root:                # a keyless list path: one folder per entry
                keys = _first_segment(p[len(root):])
                child = root + keys
                if child not in children:
                    children[child] = {"path": child, "name": root.rsplit("/", 1)[-1] + keys, "kind": "folder", "has_children": True}
                continue
            if not p.startswith(root + "/") and p != root:
                continue
            rest = p[len(root) + 1:] if p != root else ""
            if not rest:
                children[p] = {"path": p, "name": p.rsplit("/", 1)[-1], "kind": "variable", "has_children": False, "data_type": _dt(v),
                               "address": {"path": p}, "info": {"sample": v if not isinstance(v, str) else v[:120]}}
                continue
            seg = _first_segment(rest)
            child = f"{root}/{seg}"
            if seg == rest:
                children[child] = {"path": child, "name": seg, "kind": "variable", "has_children": False, "data_type": _dt(v),
                                   "address": {"path": child, **({"rate": True} if _counter(seg, v) else {})}, "info": {"sample": v if not isinstance(v, str) else v[:120]}}
            elif child not in children:
                children[child] = {"path": child, "name": seg, "kind": "folder", "has_children": True}
        items = list(children.values())[: args.get("max_items", 500)]
        if base == "/" and self.caps:
            for it in items:
                it.setdefault("info", {})
        return {"items": items}

    async def _browse_generic(self, ch, args: dict) -> dict:
        path = args.get("path") or ""
        refl = Reflection(ch, ch.timeout)
        try:
            if not path:
                svcs = [s for s in await refl.services() if s not in REFLECTION_SERVICES]
                return {"items": [{"path": f"svc:{s}", "name": s, "kind": "folder", "has_children": True} for s in svcs]}
            if path.startswith("svc:"):
                svc = path[4:]
                methods = await refl.describe(svc)
                items = []
                for m in methods:
                    full = f"{svc}/{m['name']}"
                    ok = read_verb(full) and not m["client_streaming"]
                    kind = "bidirectional" if m["client_streaming"] and m["server_streaming"] else "client-streaming" if m["client_streaming"] \
                        else "server-streaming" if m["server_streaming"] else "unary"
                    items.append({"path": f"method:{full}", "name": m["name"], "kind": "folder" if ok else "object", "has_children": ok,
                                  "info": {"call": kind, "request": m["input"].lstrip("."), "response": m["output"].lstrip("."),
                                           "read_only": ok, **({} if ok else {"refused": "not a read method (spec 12 rule 10)"})}})
                return {"items": items}
            if path.startswith("method:"):
                method = path[7:]
                m = await self._describe(refl, method)
                request = args.get("request") or {}
                try:
                    doc = await self._call(ch, refl.registry, method, m, request)
                except G.GrpcError as exc:
                    raise ConnectorError(exc.code, f"{exc.message} (give the request fields in 'request')") from None
                items = []
                for ptr, v in json_leaves(doc, max_items=args.get("max_items", 500)):
                    items.append({"path": f"{path}{ptr}", "name": ptr, "kind": "variable", "has_children": False, "data_type": _dt(v),
                                  "address": {"method": method, **({"request": request} if request else {}), "pointer": ptr},
                                  "info": {"sample": v if not isinstance(v, str) else v[:120]}})
                return {"items": items}
            raise ConnectorError("ADDR_INVALID", f"'{path}': browse paths are svc:<service> or method:<service>/<method>")
        finally:
            await refl.close()

    async def read_now(self, args: dict) -> dict:
        out = []
        for t in args.get("tag_ids") or []:
            v = self.last.get(t)
            out.append({"t": t, "ts": now_iso(), **({"v": v[0], "q": v[1], **({"f": v[2]} if v[2] else {})} if v else {"v": None, "q": Q.UNCERTAIN, "f": ["NOT_RECEIVED"]})})
        addrs = args.get("addresses") or []
        if addrs:
            c = self.config["connection"]
            ch, own = await self._with_channel(self.config)
            try:
                for a in addrs:
                    addr, dt = a["address"], a.get("data_type", "float")
                    try:
                        if c.get("mode", "gnmi") == "gnmi":
                            raw = await ch.unary(f"/{N.SERVICE}/Get", N.G.encode(M + "GetRequest", {"path": [N.parse_path(addr["path"])],
                                                                                                    "encoding": c.get("encoding", "JSON_IETF")}), guard_name="GNMI_GET")
                            want = canon(addr["path"])
                            vals = [v for n in N.G.decode(M + "GetResponse", raw).get("notification", []) for p, v, _ in N.notification_leaves(n) if p == want]
                            if not vals:
                                raise ConnectorError("POINT_NOT_FOUND", f"{want}: not a leaf")
                            v = vals[0]
                        else:
                            refl = Reflection(ch, ch.timeout)
                            try:
                                m = await self._describe(refl, addr["method"])
                                doc = await self._call(ch, refl.registry, addr["method"], m, addr.get("request") or {})
                            finally:
                                await refl.close()
                            v = pointer_get(doc, addr["pointer"]) if addr["pointer"] else doc
                        out.append({"address": addr, "v": coerce(v, dt), "q": Q.GOOD, "ts": now_iso()})
                    except (ConnectorError, KeyError, TypeError) as exc:
                        out.append({"address": addr, "v": None, "q": Q.BAD_CONFIG_ERROR if not isinstance(exc, ConnectorError) or exc.code in
                                    ("POINT_NOT_FOUND", "OP_FORBIDDEN", "ADDR_INVALID") else Q.BAD_COMM_FAILURE,
                                    "f": [getattr(exc, "code", "NOT_FOUND")], "ts": now_iso()})
            finally:
                if own:
                    await ch.close()
        return {"values": out}

    async def diagnostics(self) -> dict:
        return {**self.stats, "connected": bool(self.ch and self.ch.alive), "mode": self.config.get("connection", {}).get("mode", "gnmi"),
                **({"gnmi_version": self.caps.get("gNMI_version")} if self.caps.get("gNMI_version") else {}),
                **({"refused_methods": list(self.refused)} if self.refused else {})}


def _dt(v) -> str:
    return "bool" if isinstance(v, bool) else "float" if isinstance(v, (int, float)) else \
        "float" if isinstance(v, str) and re.fullmatch(r"-?\d+(\.\d+)?", v) else "string"


def _counter(seg: str, v) -> bool:
    return bool(re.search(r"(octets|pkts|packets|bytes|errors|discards)$", seg)) and _dt(v) == "float"


def _first_segment(rest: str) -> str:
    depth, i = 0, 0
    while i < len(rest):
        ch = rest[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
        elif ch == "/" and depth == 0:
            return rest[:i]
        i += 1
    return rest
