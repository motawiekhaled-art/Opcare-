"""OCPP connector (spec OSS-DAQ-CON-001 section 15.41): a read-only, transparent OCPP-J proxy for EV chargers,
built on opcare_connector_sdk (WebSocket: opcare_connector_sdk.websocket) and Opcare's own OCPP code (ocpp.py).

Chargers (OCPP 1.6J or 2.0.1) are pointed at the edge node — ws(s)://<edge>:<port>/<prefix>/<ChargePointId> — instead
of their central system (CSMS). For each charger that connects, the connector opens the same WebSocket to the real
CSMS (same charge point id, same offered subprotocols, the charger's own Authorization header) and only then accepts
the charger, with the subprotocol the CSMS chose. From then on every frame is forwarded unchanged in both directions,
and read on the way: boot information, connector / EVSE status and error codes, charging state, transactions and
meter values become values; faults, transactions and the CSMS's change requests become events.

Read-only (spec 12 rule 8): the connector never builds an OCPP message. It does not answer anything itself: if the
CSMS cannot be reached the charger's connection is refused (HTTP 502) and the charger keeps its data and retries, as
it does when its CSMS is down. Every decision — accepting a charger or an ID tag, starting a transaction, remote
commands — stays with the CSMS. ID tags / tokens are personal data and are never published or logged.
"""
from __future__ import annotations

import asyncio
import ipaddress
import re
import ssl
import time
import urllib.parse

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso
from opcare_connector_sdk import websocket as W

from . import ocpp as O


def to_type(v, data_type: str):
    if v is None:
        raise TypeError
    if data_type == "string":
        return str(v)
    if data_type == "bool":
        if isinstance(v, bool) or (isinstance(v, (int, float)) and v in (0, 1)):
            return bool(v)
        raise TypeError
    if isinstance(v, str):
        raise TypeError
    if data_type in ("int", "enum"):
        return int(round(float(v)))
    return float(v)


def slug(s: str) -> str:
    return (re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-") or "charger")[:63]


class OcppConnector(Connector):
    type = "ocpp"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.server: asyncio.base_events.Server | None = None
        self.tasks: list[asyncio.Task] = []
        self.by_cp: dict[str, dict] = {}
        self.chargers: dict[str, O.ChargerState] = {}       # charge point id -> state (configured or not)
        self.sessions: dict[str, tuple] = {}                # charge point id -> (peer, charger ws, csms ws, subprotocol, since)
        self.states: dict[str, str] = {}
        self.last_seen: dict[str, float] = {}
        self.unknown: dict[str, dict] = {}
        self.upstream_error: dict | None = None
        self.stats = {"connections": 0, "refused": 0, "upstream_failures": 0, "frames_from_chargers": 0, "frames_from_csms": 0,
                      "bad_frames": 0, "values": 0, "events": 0}
        self.guard: ReadOnlyGuard | None = None

    def devices(self, config: dict) -> list[str]:
        return [d["id"] for d in config["connection"]["devices"]]

    def device_of(self, address: dict) -> str:
        return address["device"]

    async def validate(self, config: dict) -> list[str]:
        errs, seen = [], {}
        c = config["connection"]
        for d in c["devices"]:
            if d["charge_point_id"] in seen:
                errs.append(f"{d['id']}: charge point id '{d['charge_point_id']}' is also {seen[d['charge_point_id']]}")
            seen[d["charge_point_id"]] = d["id"]
        for n in c.get("allowed_networks") or []:
            try:
                ipaddress.ip_network(n, strict=False)
            except ValueError:
                errs.append(f"allowed_networks: '{n}' is not an address or network (CIDR)")
        ids = {d["id"] for d in c["devices"]}
        for p in config["points"]:
            a, t = p["address"], p["tag_id"]
            if a["device"] not in ids:
                errs.append(f"{t}: unknown device '{a['device']}'")
            if ("field" in a) == ("measurand" in a):
                errs.append(f"{t}: give either field or measurand")
            if a.get("field") in O.STATION_FIELDS and a.get("connector", 0) != 0:
                errs.append(f"{t}: '{a['field']}' belongs to the charger, not a connector (leave connector out)")
            want = O.FIELDS.get(a.get("field"), (None, None))[1]
            if want == "string" and p["data_type"] != "string" or "measurand" in a and p["data_type"] in ("string", "bool"):
                errs.append(f"{t}: data_type '{p['data_type']}' does not fit {a.get('field') or a.get('measurand')}")
        return errs

    # ---------------------------------------------------------------- lifecycle
    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        self.by_cp = {d["charge_point_id"]: d for d in config["connection"]["devices"]}
        self.guard = ReadOnlyGuard("ocpp", ALLOW["ocpp"], on_block=self._blocked)
        self.tasks = [asyncio.create_task(self._serve()), asyncio.create_task(self._watchdog())]

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        if config["connection"] != self.config.get("connection"):
            return False
        self.config, self.table = config, table
        for cp, st in self.chargers.items():                 # new points get the values already known
            d = self.by_cp.get(cp)
            if d:
                self._publish(d["id"], st, list(st.values))
        return True

    async def stop(self) -> None:
        if self.server:
            self.server.close()
            self.server = None
        for s in list(self.sessions.values()):
            for ws in (s[1], s[2]):
                await ws.close(1001, "proxy stopping")
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.tasks = []

    def _blocked(self, request: str) -> None:
        if self.sink:
            self.sink.event("guard.blocked", "critical", f"Blocked OCPP {request}", attrs={"request": request})

    def _server_ssl(self, c: dict) -> ssl.SSLContext | None:
        st = c.get("server_tls")
        if not st:
            return None
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(self.secret_path(st["cert_ref"]), self.secret_path(st["key_ref"]))
        return ctx

    def _upstream_ssl(self, c: dict) -> ssl.SSLContext | None:
        up = c["upstream"]
        if not up["url"].startswith("wss://"):
            return None
        t = up.get("tls") or {}
        ctx = ssl.create_default_context(cafile=str(self.secret_path(t["ca_cert_ref"])) if t.get("ca_cert_ref") else None)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        if t.get("insecure_skip_verify"):
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        if t.get("client_cert_ref"):
            ctx.load_cert_chain(self.secret_path(t["client_cert_ref"]), self.secret_path(t["client_key_ref"]) if t.get("client_key_ref") else None)
        return ctx

    async def _serve(self) -> None:
        c = self.config["connection"]
        delay = 1.0
        while True:
            try:
                self.server = await asyncio.start_server(self._session, c.get("bind_address", "0.0.0.0"), c.get("bind_port", 9000),
                                                         ssl=self._server_ssl(c), limit=2 ** 20)
                self.sink.event("ocpp.listening", "info", f"Waiting for chargers on {'wss' if c.get('server_tls') else 'ws'} port {c.get('bind_port', 9000)}"
                                                         f" (forwarding to {c['upstream']['url']})")
                await self.server.serve_forever()
            except (OSError, ssl.SSLError, ConnectorError) as exc:
                err = exc if isinstance(exc, ConnectorError) else ConnectorError("CONN_REFUSED", f"cannot listen on port {c.get('bind_port', 9000)}: {getattr(exc, 'strerror', None) or exc}")
                for d in c["devices"]:
                    self._state(d["id"], "unreachable", err)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 60)

    def _allowed_peer(self, ip: str) -> bool:
        nets = self.config["connection"].get("allowed_networks") or []
        if not nets:
            return True
        try:
            a = ipaddress.ip_address(ip)
            return any(a in ipaddress.ip_network(n, strict=False) for n in nets)
        except ValueError:
            return False

    def _charge_point(self, path: str) -> str | None:
        prefix = "/" + (self.config["connection"].get("path_prefix") or "").strip("/")
        p = urllib.parse.urlsplit(path).path
        if prefix != "/":
            if not (p == prefix or p.startswith(prefix + "/")):
                return None
            p = p[len(prefix):]
        cp = urllib.parse.unquote(p.strip("/"))
        return cp if cp and "/" not in cp and len(cp) <= 64 else None

    async def _session(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        peer = (w.get_extra_info("peername") or ("?",))[0]
        self.stats["connections"] += 1
        if not self._allowed_peer(peer):                                   # spec 2 rule 4: closed before anything is read
            self.stats["refused"] += 1
            w.close()
            return
        hdrs = await W.read_request(r, w)
        if hdrs is None:
            return
        if not W.is_upgrade(hdrs):
            await W.refuse(w, 400)
            return
        cp = self._charge_point(hdrs[":path"])
        c = self.config["connection"]
        if cp is None:
            self.stats["refused"] += 1
            await W.refuse(w, 404)
            return
        d = self.by_cp.get(cp)
        if d is None:
            u = self.unknown.setdefault(cp, {"count": 0})
            u.update(count=u["count"] + 1, peer=peer, last=now_iso(), forwarded=c.get("unknown_chargers", "forward") == "forward")
            if not u["forwarded"]:
                self.stats["refused"] += 1
                await W.refuse(w, 404)
                return
        offered = W.offered_subprotocols(hdrs)
        url = c["upstream"]["url"].rstrip("/") + "/" + urllib.parse.quote(cp, safe="")
        headers = {}
        if c["upstream"].get("forward_authorization", True) and hdrs.get("authorization"):
            headers["Authorization"] = hdrs["authorization"]
        try:
            self.guard.check("UPSTREAM_CONNECT")
            up = await W.connect(url, headers=headers, subprotocol=", ".join(offered), ssl_context=self._upstream_ssl(c),
                                 timeout=c["upstream"].get("connect_timeout_ms", 10000) / 1000)
        except ConnectorError as exc:
            self.stats["upstream_failures"] += 1
            self.upstream_error = {"code": exc.code, "message": exc.message, "at": now_iso()}
            self.sink.event("ocpp.upstream_failed", "medium", f"{cp}: the central system refused or did not answer: {exc.message}",
                            device=d["id"] if d else None, attrs={"charge_point_id": cp, "code": exc.code})
            if d:
                self._state(d["id"], "unreachable", ConnectorError(exc.code, f"central system: {exc.message}"))
            await W.refuse(w, 401 if exc.code == "AUTH_FAILED" else 502)   # the charger keeps its data and retries
            return
        self.upstream_error = None
        try:
            ws = await W.respond(r, w, hdrs, up.subprotocol)
        except (ConnectionError, OSError):
            await up.close(1001)
            return
        version = O.VERSIONS.get(up.subprotocol)
        st = self.chargers.setdefault(cp, O.ChargerState())
        if version:
            st.version = version
        old = self.sessions.get(cp)
        if old:                                                            # the charger reconnected: drop the old legs
            for x in (old[1], old[2]):
                await x.close(1001, "replaced by a new connection")
        self.sessions[cp] = (peer, ws, up, up.subprotocol, now_iso())
        dev = d["id"] if d else None
        if dev:
            self._alive(dev)
            self._publish(dev, st, [(0, "online")], online=True)
        self.sink.event("ocpp.connected", "info", f"Charger {cp} connected ({up.subprotocol or 'no subprotocol'}) from {peer}", device=dev,
                        attrs={"charge_point_id": cp, "subprotocol": up.subprotocol, "peer": peer})
        a = asyncio.create_task(self._pump(cp, dev, st, ws, up, from_charger=True, parse=bool(version)))
        b = asyncio.create_task(self._pump(cp, dev, st, up, ws, from_charger=False, parse=bool(version)))
        done, pending = await asyncio.wait({a, b}, return_when=asyncio.FIRST_COMPLETED)
        for t in pending:
            t.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        if self.sessions.get(cp, (None, ws))[1] is ws:
            self.sessions.pop(cp, None)
            if dev:
                self._publish(dev, st, [(0, "online")], online=False)
                self._state(dev, "unreachable", ConnectorError("CONN_CLOSED", f"charger {cp} disconnected"))
        self.sink.event("ocpp.disconnected", "info", f"Charger {cp} disconnected", device=dev, attrs={"charge_point_id": cp})

    async def _pump(self, cp: str, dev: str | None, st: O.ChargerState, src: W.WebSocket, dst: W.WebSocket, from_charger: bool, parse: bool) -> None:
        try:
            while True:
                msg = await src.recv()
                self.guard.check("FORWARD")
                await dst.send(msg)                                        # unchanged, before anything else
                self.stats["frames_from_chargers" if from_charger else "frames_from_csms"] += 1
                if from_charger and dev:
                    self._alive(dev)
                if not parse or not isinstance(msg, str):
                    continue
                try:
                    frame = O.parse(msg)
                except O.OcppError:
                    self.stats["bad_frames"] += 1
                    continue
                now = now_iso()
                changed, events = st.from_charger(frame, now) if from_charger else st.from_csms(frame, now)
                if dev:
                    self._publish(dev, st, changed)
                for typ, sev, text, attrs in events:
                    self.stats["events"] += 1
                    self.sink.event(typ, sev, f"{cp}: {text}", device=dev, attrs={"charge_point_id": cp, **attrs})
        except W.Closed:
            code = src.close_code or 1000
            await dst.close(code if code in (1000, 1001) or 3000 <= code < 5000 else 1000)
        except asyncio.CancelledError:
            raise
        except ConnectorError:
            await src.close(1008)
            await dst.close(1008)

    def _alive(self, dev: str) -> None:
        self.last_seen[dev] = time.monotonic()
        if self.states.get(dev) != "connected":
            self._state(dev, "connected")
        self.sink.device_ok(dev)

    def _state(self, dev: str, state: str, exc=None) -> None:
        if self.states.get(dev) != state:
            self.states[dev] = state
            self.sink.device_state(dev, state, exc)

    @staticmethod
    def _key_of(a: dict):
        if "field" in a:
            return (0 if a["field"] in O.STATION_FIELDS else a.get("connector", 1), a["field"])
        return (a.get("connector", 1), ("m", a["measurand"], a.get("phase"), a.get("location", "Outlet")))

    def _publish(self, dev: str, st: O.ChargerState, changed: list, online: bool | None = None) -> None:
        if not changed or not self.table:
            return
        want = set(changed)
        for p in self.table.by_device(dev):
            if not p.enabled:
                continue
            k = self._key_of(p.address)
            if k not in want:
                continue
            if k[1] == "online":
                v, ts, rec = (online if online is not None else st.values.get(k, O.Sample(False, now_iso())).value), now_iso(), False
                st.values[k] = O.Sample(v, ts)
            else:
                s = st.values.get(k)
                if s is None:
                    continue
                v, ts, rec = s.value, s.ts, s.record
            if "measurand" in p.address or p.address.get("field") in O.FIELD_UNITS:
                v = v * p.address.get("factor", 1) + p.address.get("offset", 0) if isinstance(v, (int, float)) and not isinstance(v, bool) else v
            try:
                self.sink.value(p.tag_id, to_type(v, p.data_type), Q.GOOD, ts=ts, record=rec)
                self.stats["values"] += 1
            except (TypeError, ValueError):
                self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, ts=ts, flags=["TYPE_MISMATCH"])

    async def _watchdog(self) -> None:
        started = time.monotonic()
        while True:
            await asyncio.sleep(1)
            for d in self.config["connection"]["devices"]:
                limit = d.get("silence_s", 900)
                if time.monotonic() - self.last_seen.get(d["id"], started) > limit and self.states.get(d["id"]) != "unreachable":
                    self._state(d["id"], "unreachable", ConnectorError("TIMEOUT", f"charger {d['charge_point_id']} has sent nothing for {limit} s"))

    # ---------------------------------------------------------------- admin
    def _items(self, dev: str, cp: str) -> list:
        st = self.chargers.get(cp)
        items = []
        for f in sorted(O.STATION_FIELDS):
            s = st.values.get((0, f)) if st else None
            if f == "boot_reason" and st and st.version == "1.6":
                continue
            name, dtp = O.FIELDS[f]
            items.append({"path": f"{dev}/{f}", "name": f"Charger · {name}", "kind": "variable", "has_children": False, "data_type": dtp,
                          "address": {"device": dev, "field": f}, "info": {**({"sample": s.value} if s else {})}})
        conns = sorted((st.connectors if st else set()) | ({1} if not st or not st.connectors - {0} else set()))
        for cn in conns:
            label = "Station / main meter" if cn == 0 else f"{'EVSE' if st and st.version != '1.6' else 'Connector'} {cn}"
            for f, (name, dtp) in O.FIELDS.items():
                if f in O.STATION_FIELDS or (cn == 0 and f not in ("status", "error_code")):
                    continue
                if f == "error_code" and st and st.version != "1.6":
                    continue
                s = st.values.get((cn, f)) if st else None
                items.append({"path": f"{dev}/{cn}/{f}", "name": f"{label} · {name}", "kind": "variable", "has_children": False, "data_type": dtp,
                              "address": {"device": dev, "connector": cn, "field": f},
                              "info": {**({"unit": O.FIELD_UNITS[f]} if f in O.FIELD_UNITS else {}), **({"sample": s.value} if s else {})}})
            for (c2, k), s in sorted(((k, s) for k, s in (st.values.items() if st else []) if k[0] == cn and isinstance(k[1], tuple)), key=lambda x: str(x[0])):
                _, m, ph, loc = k
                items.append({"path": f"{dev}/{cn}/{m}/{ph or ''}/{loc}", "name": f"{label} · {O.measurand_label(m, ph, loc)}", "kind": "variable",
                              "has_children": False, "data_type": "float",
                              "address": {"device": dev, "connector": cn, "measurand": m, **({"phase": ph} if ph else {}), **({"location": loc} if loc != "Outlet" else {})},
                              "info": {"unit": s.unit, "sample": round(s.value, 6), "time": s.ts}})
        return items

    async def browse(self, args: dict) -> dict:
        cfg = args.get("config") or self.config
        path = args.get("path") or ""
        devs = {d["id"]: d for d in cfg["connection"]["devices"]}
        if not path:
            items = []
            for d in devs.values():
                st, s = self.chargers.get(d["charge_point_id"]), self.sessions.get(d["charge_point_id"])
                items.append({"path": d["id"], "name": d.get("name") or d["id"], "kind": "folder", "has_children": True,
                              "info": {"charge_point_id": d["charge_point_id"], "connected": bool(s), **({"ocpp": O.VERSIONS.get(s[3], s[3] or "?")} if s else {}),
                                       **({k: st.boot[k] for k in ("vendor", "model", "firmware") if k in st.boot} if st else {}),
                                       **({"connectors": len(st.connectors - {0})} if st and st.connectors - {0} else {})}})
            known = {d["charge_point_id"] for d in devs.values()}
            for cp, u in sorted(self.unknown.items()):
                if cp in known:
                    continue
                st = self.chargers.get(cp)
                items.append({"path": f"unknown:{cp}", "name": f"Charger {cp} ({'forwarded, not recorded' if u.get('forwarded') else 'refused'}: not configured)",
                              "kind": "folder", "has_children": False,
                              "info": {"found": True, "peer": u.get("peer"), "count": u.get("count"), "last": u.get("last"),
                                       **({k: st.boot[k] for k in ("vendor", "model", "firmware") if k in st.boot} if st else {})},
                              "device_entry": {"id": slug(cp), "name": f"Charger {cp}", "charge_point_id": cp}})
            return {"items": items}
        d = devs.get(path)
        if d is None:
            raise ConnectorError("ADDR_INVALID", f"unknown device '{path}'")
        return {"items": self._items(path, d["charge_point_id"]),
                **({} if d["charge_point_id"] in self.chargers else {"note": "This charger has not connected through the proxy yet: measurands appear once it sends meter values."})}

    async def read_now(self, args: dict) -> dict:
        wanted = [(t, self.table.points[t].address, self.table.points[t].data_type) for t in args.get("tag_ids") or [] if self.table and t in self.table.points]
        wanted += [(None, a["address"], a.get("data_type", "float")) for a in args.get("addresses") or []]
        devs = {d["id"]: d for d in self.config["connection"]["devices"]}
        out = []
        for t, a, dtp in wanted:
            d = devs.get(a.get("device"))
            st = self.chargers.get(d["charge_point_id"]) if d else None
            k = self._key_of(a)
            s = st.values.get(k) if st else None
            if k[1] == "online":
                s = O.Sample(bool(d and d["charge_point_id"] in self.sessions), now_iso())
            if s is None:
                res, ts = {"v": None, "q": Q.BAD_COMM_FAILURE, "f": ["NOT_REPORTED"]}, now_iso()
            else:
                ts = s.ts
                try:
                    res = {"v": to_type(s.value, dtp), "q": Q.GOOD}
                except (TypeError, ValueError):
                    res = {"v": None, "q": Q.BAD_CONFIG_ERROR, "f": ["TYPE_MISMATCH"]}
            out.append({**res, "ts": ts, **({"t": t} if t else {"address": a})})
        return {"values": out}

    async def _upstream_reachable(self, c: dict) -> dict | None:
        """TCP (+ TLS) to the CSMS only: no WebSocket, so the CSMS never sees a fake charger."""
        u = urllib.parse.urlsplit(c["upstream"]["url"])
        port = u.port or (443 if u.scheme == "wss" else 80)
        t0 = time.monotonic()
        try:
            ctx = self._upstream_ssl(c)
            _, w = await asyncio.wait_for(asyncio.open_connection(u.hostname, port, ssl=ctx, server_hostname=u.hostname if ctx else None),
                                          c["upstream"].get("connect_timeout_ms", 10000) / 1000)
            w.close()
            return {"reachable": True, "ms": round((time.monotonic() - t0) * 1000, 1)}
        except asyncio.TimeoutError:
            return {"error": {"code": "CONN_TIMEOUT", "message": f"central system {u.hostname}:{port}: no answer"}}
        except ssl.SSLError as exc:
            return {"error": {"code": "TLS_FAILED", "message": f"central system {u.hostname}:{port}: {exc}"}}
        except ConnectorError as exc:
            return {"error": {"code": exc.code, "message": exc.message}}
        except OSError as exc:
            return {"error": {"code": "CONN_REFUSED", "message": f"central system {u.hostname}:{port}: {exc.strerror or exc}"}}

    async def test_connection(self, config: dict) -> dict:
        """The central system's address (TCP / TLS only), then: with the source running, each charger's session; before
        saving, a temporary proxy on the port for test_listen_s seconds, reporting the chargers that connect through it."""
        t0 = time.monotonic()
        c = config["connection"]
        up = await self._upstream_reachable(c) if not self.server else {"reachable": self.upstream_error is None}
        if up.get("error"):
            return {"devices": [{"id": d["id"], "ok": False, "latency_ms": round((time.monotonic() - t0) * 1000, 1), "error": up["error"]} for d in c["devices"]]}
        if self.tasks and self.server:
            return {"devices": [self._test_entry(d, t0) for d in c["devices"]]}
        tmp = OcppConnector()
        tmp.config, tmp.secrets_dir = config, self.secrets_dir
        tmp.by_cp = {d["charge_point_id"]: d for d in c["devices"]}
        tmp.guard = ReadOnlyGuard("ocpp", ALLOW["ocpp"])
        tmp.sink = _NullSink()
        try:
            srv = await asyncio.start_server(tmp._session, c.get("bind_address", "0.0.0.0"), c.get("bind_port", 9000), ssl=tmp._server_ssl(c), limit=2 ** 20)
        except (OSError, ssl.SSLError, ConnectorError) as exc:
            err = {"code": getattr(exc, "code", "CONN_REFUSED"), "message": f"cannot listen on port {c.get('bind_port', 9000)}: {getattr(exc, 'message', None) or getattr(exc, 'strerror', None) or exc}"}
            return {"devices": [{"id": d["id"], "ok": False, "error": err, "latency_ms": 0} for d in c["devices"]]}
        try:
            end = time.monotonic() + c.get("test_listen_s", 30)
            want = {d["charge_point_id"] for d in c["devices"]}
            while time.monotonic() < end and not all(cp in tmp.chargers and tmp.chargers[cp].values for cp in want):
                await asyncio.sleep(0.2)
            await asyncio.sleep(0.3)
        finally:
            srv.close()
            for s in list(tmp.sessions.values()):
                for ws in (s[1], s[2]):
                    await ws.close(1001, "test finished")
        self.unknown.update(tmp.unknown)
        for cp, st in tmp.chargers.items():
            self.chargers.setdefault(cp, st)
        return {"devices": [tmp._test_entry(d, t0, seen_only=True) for d in c["devices"]]}

    def _test_entry(self, d: dict, t0: float, seen_only: bool = False) -> dict:
        e = {"id": d["id"], "latency_ms": round((time.monotonic() - t0) * 1000, 1)}
        cp = d["charge_point_id"]
        st, s = self.chargers.get(cp), self.sessions.get(cp)
        if st is None or (not seen_only and s is None and not st.values):
            more = f"; other charge point ids seen: {', '.join(self.unknown)}" if self.unknown else ""
            e.update(ok=False, error={"code": "TIMEOUT" if not self.upstream_error else self.upstream_error["code"],
                                      "message": (f"central system: {self.upstream_error['message']}" if self.upstream_error else
                                                  f"charger {cp} has not connected (set its central system URL to this edge node: "
                                                  f"ws://<edge>:{self.config['connection'].get('bind_port', 9000)}/{(self.config['connection'].get('path_prefix') or '').strip('/') + '/' if self.config['connection'].get('path_prefix') else ''}{cp}){more}")})
            return e
        conns = sorted(st.connectors - {0})
        status = {cn: st.values[(cn, "status")].value for cn in conns if (cn, "status") in st.values}
        e.update(ok=True, info={"charge_point_id": cp, "ocpp": st.version, **{k: st.boot[k] for k in ("vendor", "model", "firmware") if k in st.boot},
                                "connected": bool(s) or seen_only, "connectors": len(conns), "status": ", ".join(f"{k}: {v}" for k, v in status.items()),
                                "messages": sum(v for k, v in st.actions.items() if not k.startswith("csms:")),
                                "measurands": len({k[1][1] for k in st.values if isinstance(k[1], tuple)})})
        return e

    async def diagnostics(self) -> dict:
        return {**self.stats, "sessions": len(self.sessions), "unknown_chargers": len(self.unknown),
                **({"upstream_error": self.upstream_error} if self.upstream_error else {})}


class _NullSink:
    def value(self, *a, **k):
        pass

    def event(self, *a, **k):
        pass

    def device_state(self, *a, **k):
        pass

    def device_ok(self, *a, **k):
        pass
