"""LwM2M server connector (spec OSS-DAQ-CON-001 section 15.26), built on opcare_connector_sdk and Opcare's own CoAP
(coap.py), DTLS 1.2 PSK (dtls.py) and LwM2M payload (codec.py) code: no third-party LwM2M, CoAP or DTLS library.

The edge node is the LwM2M server that devices register with (NB-IoT / LTE-M meters and trackers, LoRaWAN-to-LwM2M
gateways, industrial sensors). Devices are identified by their endpoint name and, over DTLS, by their PSK identity.
Points are resource paths (/3303/0/5700 temperature, /3/0/9 battery level, /6/0/0 latitude …) kept up to date by
Observe, or read every scan. Queue mode devices (binding UQ) are read while they are awake, after a registration or
update. Browse lists the objects a device registered with, and reads their resources.

Read-only (spec 12 and 15.26): the server answers the registration interface (Register, Update, De-register) and
sends only Read, Observe, Cancel Observation and Discover — no Write, Write-Attributes, Execute, Create or Delete,
and no bootstrap.
"""
from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass, field

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso
from opcare_connector_sdk import coap as C
from opcare_connector_sdk.dtls import DtlsServer

from . import codec as L

AWAKE_S = 93.0                                                  # queue mode: CoAP MAX_TRANSMIT_WAIT after the device's last message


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
        raise TypeError
    if isinstance(v, (str, bool)) and data_type != "string":
        if isinstance(v, bool):
            return int(v) if data_type in ("int", "enum") else float(v)
        v = C.number_or_text(v)
        if isinstance(v, str):
            raise TypeError
    if data_type in ("int", "enum"):
        if isinstance(v, float) and not v.is_integer():
            raise TypeError
        return int(v)
    return float(v)


@dataclass
class Registration:
    endpoint: str
    reg_id: str
    peer: tuple
    secure: bool
    transport: str
    lifetime: int
    version: str
    binding: str
    objects: list[str]
    registered_at: float = field(default_factory=time.monotonic)
    last_seen: float = field(default_factory=time.monotonic)
    observations: dict = field(default_factory=dict)            # path -> token
    not_observable: set = field(default_factory=set)            # paths the device answered without Observe: polled

    @property
    def queue(self) -> bool:
        return "Q" in self.binding

    @property
    def expired(self) -> bool:
        return time.monotonic() - self.last_seen > self.lifetime + 30

    @property
    def awake(self) -> bool:
        return not self.queue or time.monotonic() - self.last_seen < AWAKE_S


class Lwm2mConnector(Connector):
    type = "lwm2m"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.regs: dict[str, Registration] = {}                   # endpoint -> registration
        self.by_id: dict[str, str] = {}                           # registration id -> endpoint
        self.unknown: dict[str, dict] = {}                        # endpoints that registered but are not configured
        self.states: dict[str, str] = {}
        self.udp = None
        self.dtls: DtlsServer | None = None
        self.ep_udp: C.Endpoint | None = None
        self.ep_dtls: C.Endpoint | None = None
        self.task: asyncio.Task | None = None
        self.wake = asyncio.Event()
        self.ports: dict = {}
        self.stats = {"registrations": 0, "updates": 0, "deregistrations": 0, "refused": 0, "reads": 0, "notifications": 0, "observations": 0}
        self.guard = ReadOnlyGuard("lwm2m", ALLOW["lwm2m"], on_block=self._blocked)

    def _blocked(self, request: str) -> None:
        if self.sink:
            self.sink.event("guard.blocked", "critical", f"Blocked LwM2M {request}", attrs={"request": request})

    def device_of(self, address: dict) -> str:
        return address["device"]

    def devices(self, config: dict) -> list[str]:
        return [d["id"] for d in config["connection"]["devices"]]

    async def validate(self, config: dict) -> list[str]:
        errs, ids, eps, idents = [], set(), set(), set()
        for k, d in enumerate(config["connection"]["devices"]):
            for key, seen, what in (("id", ids, "device id"), ("endpoint", eps, "endpoint name")):
                if d[key] in seen:
                    errs.append(f"connection/devices/{k}: {what} '{d[key]}' is used twice")
                seen.add(d[key])
            if d.get("security", "psk") == "psk":
                if not (d.get("psk_identity") and d.get("psk_key_ref")):
                    errs.append(f"connection/devices/{k}: DTLS with PSK needs psk_identity and psk_key_ref")
                elif d["psk_identity"] in idents:
                    errs.append(f"connection/devices/{k}: PSK identity '{d['psk_identity']}' is used twice")
                idents.add(d.get("psk_identity"))
        if config["connection"].get("dtls_port", 5684) is None and any(d.get("security", "psk") == "psk" for d in config["connection"]["devices"]):
            errs.append("connection: devices use DTLS but dtls_port is switched off")
        for p in config["points"]:
            a = p["address"]
            if a["device"] not in ids:
                errs.append(f"{p['tag_id']}: unknown device '{a['device']}'")
            parts = str(a.get("path", "")).strip("/").split("/")
            if not (3 <= len(parts) <= 4 and all(x.isdigit() for x in parts)):
                errs.append(f"{p['tag_id']}: path must be a resource, /object/instance/resource (e.g. /3303/0/5700)")
            elif int(parts[0]) == 0:
                errs.append(f"{p['tag_id']}: the Security object (0) holds keys and is not read")
        return errs

    # ---------------------------------------------------------------- server side
    def _conf_by_endpoint(self, ep: str) -> dict | None:
        return next((d for d in self.config["connection"]["devices"] if d["endpoint"] == ep), None)

    def _psk(self, identity: bytes) -> bytes | None:
        ident = identity.decode("utf-8", "replace")
        d = next((x for x in self.config["connection"]["devices"] if x.get("security", "psk") == "psk" and x.get("psk_identity") == ident), None)
        if d is None:
            self.stats["refused"] += 1
            return None
        return psk_bytes(self.secret(d["psk_key_ref"]))

    async def _handle(self, transport: str, peer, req: C.Message) -> C.Message | None:
        path, q = req.path, req.query
        if req.code == C.POST and path == "/rd":
            self.guard.check("REGISTER_RESPONSE")
            return self._register(transport, peer, q, req.payload)
        if path.startswith("/rd/") and req.code in (C.POST, C.DELETE):
            self.guard.check("REGISTER_RESPONSE")
            ep = self.by_id.get(path[4:])
            reg = self.regs.get(ep) if ep else None
            if reg is None or (reg.transport, reg.peer) != (transport, peer) and not self._same_identity(reg, transport, peer):
                return C.Message(code=C.NOT_FOUND)
            if req.code == C.DELETE:
                self._drop(reg, "de-registered")
                self.stats["deregistrations"] += 1
                return C.Message(code=C.DELETED)
            reg.peer, reg.last_seen = peer, time.monotonic()
            reg.lifetime = int(q.get("lt", reg.lifetime))
            reg.binding = q.get("b", reg.binding)
            if req.payload:
                reg.objects = [x["href"] for x in C.parse_links(req.payload.decode("utf-8", "replace"))]
            self.stats["updates"] += 1
            self.wake.set()
            return C.Message(code=C.CHANGED)
        return C.Message(code=C.NOT_FOUND)

    def _same_identity(self, reg: Registration, transport: str, peer) -> bool:
        return transport == "dtls" and reg.secure and self.dtls is not None and self.dtls.identity_of(peer) == self.dtls.identity_of(reg.peer)

    def _register(self, transport: str, peer, q: dict, payload: bytes) -> C.Message:
        ep = q.get("ep")
        if not ep:
            return C.Message(code=C.BAD_REQUEST)
        conf = self._conf_by_endpoint(ep)
        secure = transport == "dtls"
        if conf is None:
            if not self.config["connection"].get("accept_unknown", True) or secure:
                self.stats["refused"] += 1
                return C.Message(code=C.FORBIDDEN)
            self.unknown[ep] = {"endpoint": ep, "peer": f"{peer[0]}:{peer[1]}", "version": q.get("lwm2m", "1.0"), "binding": q.get("b", "U"),
                                "objects": [x["href"] for x in C.parse_links(payload.decode("utf-8", "replace"))], "seen": now_iso()}
            return C.Message(code=C.FORBIDDEN)                    # listed in browse, not served until it is configured
        want_psk = conf.get("security", "psk") == "psk"
        if want_psk != secure:
            self.stats["refused"] += 1
            return C.Message(code=C.FORBIDDEN)
        if secure and self.dtls.identity_of(peer) != conf.get("psk_identity", "").encode():
            self.stats["refused"] += 1
            return C.Message(code=C.FORBIDDEN)                    # a device may only register its own endpoint
        old = self.regs.get(ep)
        if old:
            self._drop(old, None)
        reg_id = os.urandom(5).hex()
        reg = Registration(ep, reg_id, peer, secure, transport, int(q.get("lt", 86400)), q.get("lwm2m", "1.0"), q.get("b", "U"),
                           [x["href"] for x in C.parse_links(payload.decode("utf-8", "replace"))])
        self.regs[ep], self.by_id[reg_id] = reg, ep
        self.stats["registrations"] += 1
        self.sink.event("lwm2m.registered", "info", f"{ep} registered (LwM2M {reg.version}, binding {reg.binding}, lifetime {reg.lifetime} s)",
                        device=conf["id"], attrs={"endpoint": ep, "objects": reg.objects[:50]})
        self._set_state(conf["id"], "connected")
        self.wake.set()
        return C.Message(code=C.CREATED, options=[(C.O_LOCATION_PATH, b"rd"), (C.O_LOCATION_PATH, reg_id.encode())])

    def _drop(self, reg: Registration, why: str | None) -> None:
        self.regs.pop(reg.endpoint, None)
        self.by_id.pop(reg.reg_id, None)
        ep = self._endpoint(reg)
        for token in reg.observations.values():
            ep.cancel_observe(reg.peer, token)
        conf = self._conf_by_endpoint(reg.endpoint)
        if why and conf:
            self.sink.event("lwm2m.deregistered", "medium", f"{reg.endpoint} {why}", device=conf["id"], attrs={"endpoint": reg.endpoint})
            self._set_state(conf["id"], "unreachable", ConnectorError("CONN_CLOSED", f"{reg.endpoint} {why}"))
            for p in self._points(conf["id"]):
                self.sink.value(p.tag_id, None, Q.BAD_COMM_FAILURE)

    def _endpoint(self, reg: Registration) -> C.Endpoint:
        return self.ep_dtls if reg.transport == "dtls" else self.ep_udp

    def _set_state(self, dev: str, state: str, exc: ConnectorError | None = None) -> None:
        if self.states.get(dev) != state:
            self.states[dev] = state
            self.sink.device_state(dev, state, exc)

    def _points(self, dev_id: str) -> list:
        return [p for p in self.table.points.values() if p.address["device"] == dev_id] if self.table else []

    # ---------------------------------------------------------------- requests to devices
    def _timeout(self) -> float:
        return (self.config.get("acquisition") or {}).get("request_timeout_ms", 10000) / 1000

    async def _read(self, reg: Registration, path: str, accept: int | None, observe=None) -> C.Message:
        self.guard.check("OBSERVE" if observe else "READ")
        ep = self._endpoint(reg)
        opts = ([(C.O_OBSERVE, b"")] if observe else []) + ([(C.O_ACCEPT, C.uint_bytes(accept))] if accept is not None else [])
        try:
            if observe or accept is None:
                r = await ep.request(reg.peer, C.GET, path, options=opts, timeout_s=self._timeout(), observe=observe)
            else:
                r = await ep.get(reg.peer, path, accept=accept, timeout_s=self._timeout())
        except C.CoapError as exc:
            raise ConnectorError("CONN_TIMEOUT", f"{reg.endpoint}: {exc}") from None
        reg.last_seen = time.monotonic() if not reg.queue else reg.last_seen
        self.stats["reads"] += 1
        return r

    def _formats(self, reg: Registration, path: list[int]) -> list[int]:
        single = len(path) >= 3
        modern = reg.version not in ("1.0", "")
        return ([C.CF_TEXT] if single else []) + ([C.CF_SENML_JSON] if modern else []) + [C.CF_LWM2M_TLV]

    async def read_path(self, reg: Registration, path: str, observe=None) -> tuple[C.Message, dict]:
        """Read (or observe) a path in the first content format the device accepts -> (response, {path: value})."""
        nums = [int(x) for x in path.strip("/").split("/")]
        last = None
        for fmt in self._formats(reg, nums):
            r = await self._read(reg, path, fmt, observe=observe)
            if r.code == C.code(4, 6) or r.code == C.code(4, 15):
                last = r
                continue                                           # not acceptable in this format: the next one
            if r.code != C.CONTENT:
                return r, {}
            return r, L.records(r.payload, r.content_format if r.content_format is not None else fmt, nums)
        return last, {}

    def _value(self, recs: dict, r: C.Message | None, path: str, data_type: str) -> tuple:
        if r is None or r.code != C.CONTENT:
            code = r.code if r else 0
            flag = {C.NOT_FOUND: "NOT_FOUND", C.UNAUTHORIZED: "ACCESS_DENIED", C.METHOD_NOT_ALLOWED: "NOT_SUPPORTED", C.code(4, 6): "NOT_ACCEPTABLE"}.get(code, "REFUSED")
            return None, Q.BAD_CONFIG_ERROR, [flag]
        key = "/" + path.strip("/")
        v = recs.get(key)
        if v is None:
            inst = [x for k, x in recs.items() if k.startswith(key + "/")]
            v = inst[0] if inst else None                          # a multiple resource: its first instance
        if v is None:
            return None, Q.BAD_CONFIG_ERROR, ["DECODE_ERROR"]
        try:
            return to_type(v, data_type), Q.GOOD, []
        except (TypeError, ValueError):
            return None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"]

    # ---------------------------------------------------------------- lifecycle
    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        conn = config["connection"]
        loop = asyncio.get_running_loop()
        host = conn.get("bind_host", "0.0.0.0")
        server = self

        if conn.get("port", 5683) is not None:
            class P(asyncio.DatagramProtocol):
                def datagram_received(self, data, addr):
                    server.ep_udp.feed(addr, data)
            self.ep_udp = C.Endpoint(lambda peer, b: self.udp.sendto(b, peer), lambda peer, req: self._handle("udp", peer, req))
            try:
                self.udp, _ = await loop.create_datagram_endpoint(P, local_addr=(host, conn.get("port", 5683)))
            except OSError as exc:
                raise ConnectorError("CFG_INVALID", f"cannot listen on UDP {conn.get('port', 5683)}: {exc}") from None
            self.ports["coap"] = self.udp.get_extra_info("sockname")[1]
        if conn.get("dtls_port", 5684) is not None:
            self.dtls = DtlsServer(self._psk)
            self.ep_dtls = C.Endpoint(lambda peer, b: self.dtls.send(peer, b), lambda peer, req: self._handle("dtls", peer, req))
            self.dtls.on_data = lambda peer, b: self.ep_dtls.feed(peer, b)
            try:
                self.ports["coaps"] = await self.dtls.start(host, conn.get("dtls_port", 5684))
            except OSError as exc:
                raise ConnectorError("CFG_INVALID", f"cannot listen on UDP {conn.get('dtls_port', 5684)}: {exc}") from None
        for d in conn["devices"]:
            self._set_state(d["id"], "unreachable", ConnectorError("CONN_CLOSED", f"{d['endpoint']} has not registered yet"))
        self.task = asyncio.create_task(self._run())

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        if config.get("connection") != self.config.get("connection") or (config.get("acquisition") or {}) != (self.config.get("acquisition") or {}):
            return False
        self.config, self.table = config, table
        for reg in self.regs.values():
            ep = self._endpoint(reg)
            for token in reg.observations.values():
                ep.cancel_observe(reg.peer, token)
            reg.observations.clear()
        self.wake.set()
        return True

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        for ep in (self.ep_udp, self.ep_dtls):
            if ep:
                ep.close()
        if self.udp:
            self.udp.close()
        if self.dtls:
            self.dtls.close()

    async def _run(self) -> None:
        due: dict[tuple, float] = {}
        default = (self.config.get("acquisition") or {}).get("default_scan_ms", 60000)
        while True:
            now = time.monotonic()
            for reg in list(self.regs.values()):
                conf = self._conf_by_endpoint(reg.endpoint)
                if conf is None:
                    continue
                if reg.expired:
                    self._drop(reg, f"lifetime of {reg.lifetime} s expired without an update")
                    continue
                if not reg.awake:
                    continue
                try:
                    await self._serve_device(reg, conf, due, default, now)
                except ConnectorError as exc:
                    if not reg.queue:
                        self._set_state(conf["id"], "unreachable", exc)
                    continue
            self.wake.clear()
            try:
                await asyncio.wait_for(self.wake.wait(), 1.0)
            except asyncio.TimeoutError:
                pass

    async def _serve_device(self, reg: Registration, conf: dict, due: dict, default: int, now: float) -> None:
        pts = self._points(conf["id"])
        observed = {}
        for p in pts:
            path = "/" + p.address["path"].strip("/")
            if p.address.get("observe", True) and path not in reg.not_observable:
                observed.setdefault(path, []).append(p)
        for path, ps in observed.items():
            if path in reg.observations:
                continue
            token = os.urandom(4)

            def notify(m: C.Message, path=path, ps=ps, reg=reg) -> None:
                self.stats["notifications"] += 1
                if reg.queue:
                    reg.last_seen = time.monotonic()               # a sleeping device that notifies is awake
                try:
                    recs = L.records(m.payload, m.content_format, [int(x) for x in path.strip("/").split("/")])
                except (ValueError, KeyError, IndexError):
                    recs = {}
                ts = now_iso()
                for p in ps:
                    v, q, f = self._value(recs, m, path, p.data_type)
                    self.sink.value(p.tag_id, v, q, ts=ts, flags=f)
            r, recs = await self._read_with_token(reg, path, notify, token)
            reg.observations[path] = token if r is not None and r.opt(C.O_OBSERVE) is not None else b""
            self.stats["observations"] += 1 if reg.observations[path] else 0
            ts = now_iso()
            for p in ps:
                v, q, f = self._value(recs, r, path, p.data_type)
                self.sink.value(p.tag_id, v, q, ts=ts, flags=f)
            if not reg.observations[path]:
                reg.observations.pop(path)                        # not observable: read it with the polled points
                reg.not_observable.add(path)
        polled = [p for p in pts if not p.address.get("observe", True) or "/" + p.address["path"].strip("/") in reg.not_observable]
        groups: dict[int, list] = {}
        for p in polled:
            groups.setdefault(p.scan_ms or default, []).append(p)
        for ms, ps in groups.items():
            key = (reg.endpoint, ms)
            if now < due.get(key, 0) and not reg.queue:
                continue
            if reg.queue and now < due.get(key, 0) and time.monotonic() - reg.last_seen > 5:
                continue
            cache: dict = {}
            ts = now_iso()
            for p in ps:
                path = "/" + p.address["path"].strip("/")
                if path not in cache:
                    cache[path] = await self.read_path(reg, path)
                r, recs = cache[path]
                v, q, f = self._value(recs, r, path, p.data_type)
                self.sink.value(p.tag_id, v, q, ts=ts, flags=f)
            due[key] = now + ms / 1000
        self._set_state(conf["id"], "connected")

    async def _read_with_token(self, reg: Registration, path: str, notify, token: bytes):
        nums = [int(x) for x in path.strip("/").split("/")]
        ep = self._endpoint(reg)
        for fmt in self._formats(reg, nums):
            self.guard.check("OBSERVE")
            try:
                r = await ep.request(reg.peer, C.GET, path, options=[(C.O_OBSERVE, b""), (C.O_ACCEPT, C.uint_bytes(fmt))],
                                     timeout_s=self._timeout(), observe=notify, token=token)
            except C.CoapError as exc:
                ep.cancel_observe(reg.peer, token)
                raise ConnectorError("CONN_TIMEOUT", f"{reg.endpoint}: {exc}") from None
            if r.code in (C.code(4, 6), C.code(4, 15)):
                ep.cancel_observe(reg.peer, token)
                continue
            if r.code != C.CONTENT:
                ep.cancel_observe(reg.peer, token)
                return r, {}
            return r, L.records(r.payload, r.content_format if r.content_format is not None else fmt, nums)
        ep.cancel_observe(reg.peer, token)
        return None, {}

    # ---------------------------------------------------------------- admin
    async def test_connection(self, config: dict) -> dict:
        """The server side cannot call devices: report which configured endpoints are registered with the running
        source, and that the ports can be opened."""
        out = []
        running = self.config.get("source_id") == config.get("source_id") and self.config.get("connection") == config.get("connection")
        if not running:
            probe = Lwm2mConnector()
            try:
                await probe._check_ports(config)
            except ConnectorError as exc:
                return {"devices": [{"id": d["id"], "ok": False, "error": exc.as_dict(), "latency_ms": 0} for d in config["connection"]["devices"]]}
        for d in config["connection"]["devices"]:
            reg = self.regs.get(d["endpoint"]) if running else None
            if reg:
                out.append({"id": d["id"], "ok": True, "latency_ms": 0, "info": {
                    "endpoint": reg.endpoint, "address": f"{reg.peer[0]}:{reg.peer[1]}", "security": "DTLS PSK" if reg.secure else "none",
                    "lwm2m": reg.version, "binding": reg.binding, "lifetime_s": reg.lifetime, "objects": reg.objects[:40]}})
            else:
                port = config["connection"].get("dtls_port", 5684) if d.get("security", "psk") == "psk" else config["connection"].get("port", 5683)
                out.append({"id": d["id"], "ok": True, "latency_ms": 0, "info": {
                    "endpoint": d["endpoint"], "registered": False,
                    "note": f"the server port is free; save the source and point the device at {'coaps' if d.get('security', 'psk') == 'psk' else 'coap'}://<edge node>:{port}"}})
        return {"devices": out}

    async def _check_ports(self, config: dict) -> None:
        loop = asyncio.get_running_loop()
        conn = config["connection"]
        for port in (conn.get("port", 5683), conn.get("dtls_port", 5684)):
            if port is None:
                continue
            try:
                tr, _ = await loop.create_datagram_endpoint(asyncio.DatagramProtocol, local_addr=(conn.get("bind_host", "0.0.0.0"), port))
                tr.close()
            except OSError as exc:
                raise ConnectorError("CFG_INVALID", f"UDP port {port} cannot be opened: {exc}") from None

    async def browse(self, args: dict) -> dict:
        """'' -> configured devices (registered or not) and unknown endpoints that tried to register; 'dev' -> the
        object instances it registered; 'dev/3/0' -> the instance's resources with values."""
        cfg = args.get("config") or self.config
        if not cfg:
            raise ConnectorError("CFG_INVALID", "no configuration to browse")
        devices = {d["id"]: d for d in cfg["connection"]["devices"]}
        path = str(args.get("path") or "")
        if not path:
            items = []
            for d in devices.values():
                reg = self.regs.get(d["endpoint"])
                items.append({"path": d["id"], "name": d.get("name") or d["endpoint"], "kind": "folder", "has_children": reg is not None,
                              "info": {"endpoint": d["endpoint"], "registered": reg is not None, **({"lwm2m": reg.version, "binding": reg.binding} if reg else {})}})
            for ep, u in self.unknown.items():
                if not any(d["endpoint"] == ep for d in devices.values()):
                    items.append({"path": f"new:{ep}", "name": ep, "kind": "folder", "has_children": False,
                                  "info": {**u, "found": True}, "device_entry": {"id": ep.replace(":", "-")[:64], "endpoint": ep, "security": "none"}})
            return {"items": items, **({"note": "devices register with the running source: save it first"} if not self.regs and not self.unknown else {})}
        dev_id, _, rest = path.partition("/")
        d = devices.get(dev_id)
        if d is None:
            raise ConnectorError("ADDR_INVALID", f"unknown device '{dev_id}'")
        reg = self.regs.get(d["endpoint"])
        if reg is None:
            raise ConnectorError("CONN_CLOSED", f"{d['endpoint']} is not registered (devices register with the running source)")
        if not rest:
            items = []
            for href in reg.objects:
                parts = href.strip("/").split("/")
                if not parts[0].isdigit() or int(parts[0]) in (0, 2) or len(parts) < 2:
                    continue
                items.append({"path": f"{dev_id}/{parts[0]}/{parts[1]}", "name": f"/{parts[0]}/{parts[1]} · {L.object_name(int(parts[0]))}",
                              "kind": "folder", "has_children": True, "info": {"object": int(parts[0])}})
            return {"items": items}
        nums = [int(x) for x in rest.split("/")]
        r, recs = await self.read_path(reg, "/" + rest)
        if r is None or r.code != C.CONTENT:
            raise ConnectorError("ADDR_INVALID", f"/{rest}: {C.code_text(r.code) if r else 'no format accepted'}")
        items = []
        for k, v in sorted(recs.items(), key=lambda kv: [int(x) for x in kv[0].strip("/").split("/")]):
            parts = [int(x) for x in k.strip("/").split("/")]
            name, rtype = L.resource_info(nums[0], parts[2])
            items.append({"path": f"{dev_id}{k}", "name": f"{k} · {name}", "kind": "variable", "has_children": False,
                          "address": {"device": dev_id, "path": k if len(parts) == 4 else "/".join([""] + [str(x) for x in parts[:3]])},
                          "data_type": L.data_type_of(rtype) if rtype else ("float" if isinstance(v, float) else "bool" if isinstance(v, bool) else "int" if isinstance(v, int) else "string"),
                          "info": {"sample": str(v)[:80]}})
        return {"items": items}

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
            conf = next((d for d in self.config["connection"]["devices"] if d["id"] == a.get("device")), None)
            reg = self.regs.get(conf["endpoint"]) if conf else None
            if reg is None:
                v, q, f = None, Q.BAD_COMM_FAILURE, ["NOT_REGISTERED"]
            else:
                try:
                    r, recs = await self.read_path(reg, a["path"])
                    v, q, f = self._value(recs, r, a["path"], dt)
                except ConnectorError:
                    v, q, f = None, Q.BAD_COMM_FAILURE, []
            out.append({"v": v, "q": q, "ts": now_iso(), **({"f": f} if f else {}), **({"t": t} if t else {"address": a})})
        return {"values": out}

    async def diagnostics(self) -> dict:
        return {**self.stats, "ports": self.ports, "registered": {ep: {"address": f"{r.peer[0]}:{r.peer[1]}", "lwm2m": r.version, "binding": r.binding,
                                                                       "observations": len(r.observations)} for ep, r in self.regs.items()},
                "unknown_endpoints": list(self.unknown)[:50], "dtls": self.dtls.stats if self.dtls else None}
