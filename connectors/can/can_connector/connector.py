"""CAN connector (spec OSS-DAQ-CON-001 section 15.37), built on opcare_connector_sdk and Opcare's own CAN code
(opcare_connector_sdk/canbus.py, j1939.py, dbc.py, canopen.py).

Reads vehicles, engines, gensets and machines on a CAN bus, through a SocketCAN interface of the edge node, an SLCAN
adapter (serial or TCP), a CAN-to-Ethernet gateway (13-byte frames over TCP or UDP) or a Yacht Devices RAW gateway:
- SAE J1939: standard parameters by SPN (engine speed, temperatures, pressures, fuel, hours, generator AC ...), any
  other parameter by PGN and bit position, and DM1 active fault codes (lamps, codes, events);
- any CAN signal described by a DBC file (imported into points when the source is configured);
- CANopen nodes: state from heartbeats, emergency messages as events, PDO signals, and object-dictionary entries read
  with SDO upload.

Frames are decoded as they arrive and the newest value of each point is published every scan (default 1 s), with the
frame's reception time.

Read-only (spec 12 and 15.37): the bus is opened listen-only unless the configuration needs a request. The only frames
ever sent are the J1939 request (PGN 59904) for parameters sent on request, preceded by one address claim, and
CANopen SDO upload requests (spec 12 rule 7). Never NMT, SYNC, SDO download, RPDOs or any J1939 command.
"""
from __future__ import annotations

import asyncio
import hashlib
import random
import struct
import time

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, iso
from opcare_connector_sdk import canbus as CB

from . import canopen as CO
from . import dbc as DBC
from . import j1939 as J

DM1_FIELDS = ("active_count", "dtcs", "lamp_mil", "lamp_red", "lamp_amber", "lamp_protect")


def kind_of(a: dict) -> str:
    if "spn" in a or "pgn" in a or "dm1" in a:
        return "j1939"
    if "can_id" in a:
        return "signal"
    if "pdo" in a:
        return "pdo"
    if "index" in a:
        return "sdo"
    if a.get("field") == "state":
        return "state"
    return "?"


def to_type(v, data_type: str):
    if v is None:
        raise TypeError
    if data_type == "string":
        return str(v)
    if data_type == "bool":
        return bool(v)
    if isinstance(v, str):
        raise TypeError
    if data_type in ("int", "enum"):
        if isinstance(v, float) and not v.is_integer():
            raise TypeError
        return int(v)
    return float(v)


def j1939_params(a: dict) -> tuple[int, int, int, float, float, bool] | None:
    """(pgn, start_bit, length, factor, offset, signed) of a J1939 value point."""
    if "spn" in a and "start_bit" not in a:
        s = J.SPNS.get(a["spn"])
        return (s.pgn, s.start_bit, s.length, s.factor, s.offset, False) if s else None
    if "pgn" in a and "start_bit" in a:
        return a["pgn"], a["start_bit"], a["length"], a.get("factor", 1), a.get("offset", 0), a.get("signed", False)
    return None


class Latest:
    """The newest decoded state of the bus."""

    def __init__(self):
        self.j1939: dict[tuple[int, int], tuple[bytes, float]] = {}    # (source, pgn) -> data, time
        self.frames: dict[tuple[int, bool], tuple[bytes, float]] = {}  # (id, extended) -> data, time
        self.pdo: dict[tuple[int, int], tuple[bytes, float]] = {}      # (node, pdo number) -> data, time
        self.nodes: dict[int, tuple[str, float]] = {}                   # CANopen node -> state, time
        self.dm1: dict[int, tuple[dict, float]] = {}                    # J1939 source -> parsed DM1, time
        self.sources: dict[int, dict] = {}                              # J1939 source -> {pgn: count}
        self.std_ids: dict[int, int] = {}
        self.ext_ids: dict[int, int] = {}
        self.emcy: dict[int, tuple[int, int, float]] = {}


class CanConnector(Connector):
    type = "can"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.tasks: list[asyncio.Task] = []
        self.bus = None
        self.latest = Latest()
        self.tp = CB.TransportAssembler()
        self.sdo: CO.SdoClient | None = None
        self.states: dict[str, str] = {}
        self.last_seen: dict[str, float] = {}
        self.published: dict[str, float] = {}
        self.claimed = False
        self.stats = {"frames": 0, "j1939": 0, "canopen": 0, "signals": 0, "requests": 0, "sdo": 0, "reconnects": 0, "dm1_changes": 0}

    # ---------------------------------------------------------------- configuration
    def devices(self, config: dict) -> list[str]:
        return [d["id"] for d in config["connection"]["devices"]]

    def device_of(self, address: dict) -> str:
        return address["device"]

    def _needs_transmit(self, config: dict) -> bool:
        c = config["connection"]
        return bool(c.get("request_pgns")) or any(kind_of(p["address"]) == "sdo" for p in config["points"])

    async def validate(self, config: dict) -> list[str]:
        errs = []
        c = config["connection"]
        devs = {d["id"]: d for d in c["devices"]}
        seen_sa, seen_node = {}, {}
        for d in c["devices"]:
            k = d.get("kind", "j1939")
            if k == "j1939" and d.get("source_address") is not None:
                if d["source_address"] in seen_sa:
                    errs.append(f"{d['id']}: source address {d['source_address']} is also {seen_sa[d['source_address']]}")
                seen_sa[d["source_address"]] = d["id"]
            if k == "canopen":
                if d.get("node_id") is None:
                    errs.append(f"{d['id']}: a CANopen device needs its node_id")
                elif d["node_id"] in seen_node:
                    errs.append(f"{d['id']}: node {d['node_id']} is also {seen_node[d['node_id']]}")
                else:
                    seen_node[d["node_id"]] = d["id"]
        if c.get("adapter", "socketcan") == "socketcan" and not c.get("interface"):
            errs.append("SocketCAN needs the interface name (e.g. can0)")
        if c.get("adapter") in ("slcan", "canet", "ydraw"):
            if c.get("transport", "tcp") == "serial" and not (c.get("serial") or {}).get("device"):
                errs.append("a serial adapter needs its serial port")
            if c.get("transport", "tcp") != "serial" and not (c.get("host") and c.get("port")):
                errs.append("a network adapter needs host and port")
        for r in c.get("request_pgns") or []:
            if r.get("device") and r["device"] not in devs:
                errs.append(f"request of PGN {r['pgn']}: unknown device '{r['device']}'")
        for p in config["points"]:
            a, t = p["address"], p["tag_id"]
            d = devs.get(a["device"])
            if d is None:
                errs.append(f"{t}: unknown device '{a['device']}'")
                continue
            k, dk = kind_of(a), d.get("kind", "j1939")
            if k == "j1939":
                if dk != "j1939":
                    errs.append(f"{t}: J1939 parameters belong to a J1939 device ('{a['device']}' is {dk})")
                if "spn" in a and "start_bit" not in a and a["spn"] not in J.SPNS:
                    errs.append(f"{t}: SPN {a['spn']} is not in the built-in table; give its pgn, start_bit, length, factor and offset")
                if "dm1" in a and a["dm1"] not in DM1_FIELDS:
                    errs.append(f"{t}: dm1 is one of {', '.join(DM1_FIELDS)}")
                if "pgn" in a and "start_bit" in a and a["start_bit"] + a["length"] > 8 * 1785:
                    errs.append(f"{t}: the field ends after the largest J1939 message")
            elif k in ("pdo", "sdo", "state"):
                if dk != "canopen":
                    errs.append(f"{t}: CANopen addresses belong to a CANopen device ('{a['device']}' is {dk})")
                if k == "pdo" and a["start_bit"] + a["length"] > 64:
                    errs.append(f"{t}: a PDO holds 64 bits")
            elif k == "signal":
                if not a.get("extended", False) and a["can_id"] > 0x7FF:
                    errs.append(f"{t}: identifier 0x{a['can_id']:X} needs extended: true (29 bits)")
                if a.get("byte_order", "little_endian") == "little_endian" and a["start_bit"] + a["length"] > 64:
                    errs.append(f"{t}: the signal does not fit in 8 bytes")
            else:
                errs.append(f"{t}: the address names no J1939 parameter, CAN signal or CANopen object")
            if p["data_type"] == "string" and k not in ("sdo", "state") and not ("dm1" in a and a["dm1"] == "dtcs"):
                errs.append(f"{t}: only SDO strings, the node state and the DTC list are text")
        if c.get("listen_only") and self._needs_transmit(config):
            errs.append("listen_only is set, but J1939 requests or SDO reads need to send on the bus")
        return errs

    # ---------------------------------------------------------------- lifecycle
    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        self.tasks = [asyncio.create_task(self._run()), asyncio.create_task(self._publish_loop()), asyncio.create_task(self._watchdog())]

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        if config["connection"] != self.config.get("connection") or self._needs_transmit(config) != self._needs_transmit(self.config):
            return False
        self.config, self.table = config, table
        self.published.clear()
        return True

    async def stop(self) -> None:
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.tasks = []
        if self.bus:
            await self.bus.close()
            self.bus = None

    def _guard(self) -> ReadOnlyGuard:
        return ReadOnlyGuard("can", ALLOW["can"], on_block=self._blocked)

    def _blocked(self, request: str) -> None:
        if self.sink:
            self.sink.event("guard.blocked", "critical", f"Blocked CAN {request}", attrs={"request": request})

    async def _open(self, config: dict, transmit: bool | None = None) -> CB.Bus:
        c = config["connection"]
        tx = self._needs_transmit(config) if transmit is None else transmit
        return await CB.open_bus(c, listen_only=not tx or bool(c.get("listen_only")))

    async def _run(self) -> None:
        delay = 1.0
        while True:
            try:
                self.bus = await self._open(self.config)
                self.sdo = CO.SdoClient(self.bus, self._guard(), self.config["connection"].get("sdo_timeout_ms", 1000) / 1000)
                self.claimed = False
                self.sink.event("can.bus_open", "info", f"Reading the CAN bus through {self.bus.adapter} {self.bus.key}",
                                attrs={"listen_only": self.bus.listen_only})
                delay = 1.0
                side = [asyncio.create_task(self._requests()), asyncio.create_task(self._sdo_loop())]
                try:
                    while True:
                        self.handle(await self.bus.recv())
                finally:
                    for t in side:
                        t.cancel()
                    await asyncio.gather(*side, return_exceptions=True)
            except ConnectorError as exc:
                self.stats["reconnects"] += 1
                for d in self.config["connection"]["devices"]:
                    self._state(d["id"], "unreachable", exc)
            finally:
                if self.bus:
                    await self.bus.close()
                    self.bus = None
            await asyncio.sleep(delay * random.uniform(0.8, 1.2))
            delay = min(delay * 2, 30.0)

    # ---------------------------------------------------------------- receiving
    def handle(self, f: CB.CanFrame, latest: Latest | None = None) -> None:
        L = latest or self.latest
        live = latest is None
        self.stats["frames"] += live
        if f.extended:
            L.ext_ids[f.can_id] = L.ext_ids.get(f.can_id, 0) + 1
            L.frames[(f.can_id, True)] = (f.data, f.ts)
            prio, pgn, sa, da = CB.j1939_split(f.can_id)
            msg = (pgn, sa, f.data)
            if pgn in (CB.TransportAssembler.TP_CM, CB.TransportAssembler.TP_DT):
                done = self.tp.feed(pgn, sa, f.data, f.ts)
                msg = done if done else None
            if msg:
                pgn, sa, data = msg
                L.j1939[(sa, pgn)] = (data, f.ts)
                src = L.sources.setdefault(sa, {})
                src[pgn] = src.get(pgn, 0) + 1
                if pgn == J.DM1:
                    self._dm1(sa, data, f.ts, L, live)
                if live:
                    self.stats["j1939"] += 1
                    self._seen_j1939(sa)
            return
        L.std_ids[f.can_id] = L.std_ids.get(f.can_id, 0) + 1
        L.frames[(f.can_id, False)] = (f.data, f.ts)
        if live and self.sdo and self.sdo.deliver(f):
            return
        cls = CO.classify(f.can_id)
        if cls:
            fn, node = cls
            if fn == "heartbeat" and f.data:
                state = CO.STATES.get(f.data[0] & 0x7F, f"state {f.data[0]}")
                prev = L.nodes.get(node, (None,))[0]
                L.nodes[node] = (state, f.ts)
                if live:
                    self.stats["canopen"] += 1
                    self._seen_node(node, state, prev)
            elif fn.startswith("tpdo"):
                L.pdo[(node, int(fn[-1]))] = (f.data, f.ts)
                if live:
                    self._seen_node(node, None, None)
            elif fn == "emcy" and live:
                code, reg, text = CO.emcy_text(f.data)
                L.emcy[node] = (code, reg, f.ts)
                dev = self._node_device(node)
                if dev:
                    self.sink.event("canopen.emcy_cleared" if code == 0 else "canopen.emcy", "info" if code == 0 else "medium",
                                    f"{dev['id']}: {text}", device=dev["id"], attrs={"code": code, "error_register": reg, "data": f.data.hex()})

    def _devices_of_kind(self, kind: str) -> list[dict]:
        return [d for d in self.config["connection"]["devices"] if d.get("kind", "j1939") == kind]

    def _node_device(self, node: int) -> dict | None:
        return next((d for d in self._devices_of_kind("canopen") if d["node_id"] == node), None)

    def _seen_j1939(self, sa: int) -> None:
        for d in self._devices_of_kind("j1939"):
            if d.get("source_address") in (None, sa):
                self._alive(d["id"])

    def _seen_node(self, node: int, state: str | None, prev: str | None) -> None:
        d = self._node_device(node)
        if not d:
            return
        self._alive(d["id"])
        if state and prev and state != prev:
            self.sink.event("canopen.state", "medium" if state != "operational" else "info", f"{d['id']}: {prev} → {state}",
                            device=d["id"], attrs={"state": state, "previous": prev})
            if state == "boot-up":
                self.sink.event("device.restart", "medium", f"{d['id']}: node {node} restarted (boot-up message)", device=d["id"])

    def _alive(self, dev: str) -> None:
        self.last_seen[dev] = time.monotonic()
        if self.states.get(dev) != "connected":
            self._state(dev, "connected")
        self.sink.device_ok(dev)

    def _dm1(self, sa: int, data: bytes, ts: float, L: Latest, live: bool) -> None:
        dm = J.parse_dm1(data)
        prev = L.dm1.get(sa, ({"dtcs": [], "lamps": {}},))[0]
        L.dm1[sa] = (dm, ts)
        if not live:
            return
        before = {(x.spn, x.fmi) for x in prev["dtcs"]}
        now = {(x.spn, x.fmi) for x in dm["dtcs"]}
        dev = next((d for d in self._devices_of_kind("j1939") if d.get("source_address") == sa), None)
        if dev is None or before == now:
            return
        self.stats["dm1_changes"] += 1
        sev = "high" if dm["lamps"].get("red") or dm["lamps"].get("protect") else "medium"
        for x in dm["dtcs"]:
            if (x.spn, x.fmi) not in before:
                self.sink.event("j1939.dtc_active", sev, f"{dev['id']}: {x.text()}", device=dev["id"],
                                attrs={"spn": x.spn, "fmi": x.fmi, "occurrences": x.occurrences, **{f"lamp_{k}": v for k, v in dm["lamps"].items()}})
        for spn, fmi in before - now:
            self.sink.event("j1939.dtc_cleared", "info", f"{dev['id']}: SPN {spn} FMI {fmi} no longer active", device=dev["id"],
                            attrs={"spn": spn, "fmi": fmi})

    # ---------------------------------------------------------------- values
    def value_of(self, a: dict, L: Latest | None = None) -> tuple:
        """(value, quality, flags, epoch time | None) of a frame-based point from the latest state."""
        L = L or self.latest
        dev = next((d for d in self.config["connection"]["devices"] if d["id"] == a["device"]), {})
        k = kind_of(a)
        if k == "j1939":
            sa = dev.get("source_address")
            if "dm1" in a:
                got = L.dm1.get(sa) if sa is not None else (max(L.dm1.values(), key=lambda x: x[1]) if L.dm1 else None)
                if got is None:
                    return None, None, [], None
                dm, ts = got
                f = a["dm1"]
                if f == "active_count":
                    return len(dm["dtcs"]), Q.GOOD, [], ts
                if f == "dtcs":
                    return "; ".join(f"{x.spn}/{x.fmi}" for x in dm["dtcs"]), Q.GOOD, [], ts
                return dm["lamps"].get(f[5:], 0), Q.GOOD, [], ts
            params = j1939_params(a)
            pgn = params[0]
            got = L.j1939.get((sa, pgn)) if sa is not None else max((v for (s, p), v in L.j1939.items() if p == pgn), key=lambda x: x[1], default=None)
            if got is None:
                return None, None, [], None
            data, ts = got
            v, st = J.decode(data, *params[1:])
            if st == "ok":
                return v, Q.GOOD, [], ts
            return None, {"na": Q.BAD_CONFIG_ERROR, "error": Q.BAD_DEVICE_FAILURE}.get(st, Q.BAD), \
                [{"na": "NOT_AVAILABLE", "error": "SENSOR_ERROR", "short": "SHORT_FRAME"}.get(st, "RESERVED")], ts
        if k == "signal":
            got = L.frames.get((a["can_id"], a.get("extended", False)))
            if got is None:
                return None, None, [], None
            data, ts = got
            return self._signal(data, a, ts)
        if k == "pdo":
            got = L.pdo.get((dev.get("node_id"), a["pdo"]))
            if got is None:
                return None, None, [], None
            data, ts = got
            if a.get("float"):
                raw = DBC.extract(data, a["start_bit"], a["length"], "little_endian")
                if raw is None:
                    return None, Q.BAD_CONFIG_ERROR, ["SHORT_FRAME"], ts
                v = struct.unpack("<f", raw.to_bytes(4, "little"))[0] if a["length"] == 32 else struct.unpack("<d", raw.to_bytes(8, "little"))[0]
                return v * a.get("factor", 1) + a.get("offset", 0), Q.GOOD, [], ts
            return self._signal(data, {**a, "byte_order": "little_endian"}, ts)
        if k == "state":
            got = L.nodes.get(dev.get("node_id"))
            return (got[0], Q.GOOD, [], got[1]) if got else (None, None, [], None)
        return None, None, [], None

    def _signal(self, data: bytes, a: dict, ts: float) -> tuple:
        if "mux_value" in a:
            mux = DBC.extract(data, a["mux_start_bit"], a["mux_length"], a.get("mux_byte_order", "little_endian"))
            if mux != a["mux_value"]:
                return None, None, [], None                       # another multiplexed page: keep the last value
        raw = DBC.extract(data, a["start_bit"], a["length"], a.get("byte_order", "little_endian"), a.get("signed", False))
        if raw is None:
            return None, Q.BAD_CONFIG_ERROR, ["SHORT_FRAME"], ts
        v = raw * a.get("factor", 1) + a.get("offset", 0)
        return (round(v, 9) if isinstance(v, float) else v), Q.GOOD, [], ts

    def _publish(self, p, v, q, flags, ts: float) -> None:
        try:
            v = to_type(v, p.data_type) if v is not None else None
        except (TypeError, ValueError):
            v, q, flags = None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"]
        self.sink.value(p.tag_id, v, q, ts=iso_of(ts), flags=flags)

    async def _publish_loop(self) -> None:
        """Every scan: the newest value of each frame-based point, once per new frame (its reception time)."""
        while True:
            scan = self.config["acquisition"].get("default_scan_ms", 1000) / 1000
            stale = self.config["connection"].get("stale_s", 10)
            now = time.time()
            for p in list(self.table.points.values()) if self.table else []:
                if not p.enabled or kind_of(p.address) == "sdo" or self.states.get(p.address["device"]) != "connected":
                    continue
                v, q, flags, ts = self.value_of(p.address)
                if ts is None:
                    continue
                if ts <= self.published.get(p.tag_id, 0):
                    if now - ts > stale and self.published.get(p.tag_id + ":stale") != ts:
                        self.published[p.tag_id + ":stale"] = ts            # the PGN or frame stopped: last usable value
                        lv = self.value_of(p.address)
                        if lv[1] == Q.GOOD:
                            self._publish(p, lv[0], Q.UNCERTAIN_LAST_USABLE, ["STALE"], now)
                    continue
                self.published[p.tag_id] = ts
                self._publish(p, v, q, flags, ts)
            await asyncio.sleep(scan)

    async def _sdo_loop(self) -> None:
        """SDO points are read one after another, each scan (their own scan_ms when set)."""
        due: dict[str, float] = {}
        while True:
            pts = [p for p in (self.table.points.values() if self.table else []) if p.enabled and kind_of(p.address) == "sdo"]
            now = time.monotonic()
            for p in pts:
                if now < due.get(p.tag_id, 0) or self.states.get(p.address["device"]) == "unreachable":
                    continue
                due[p.tag_id] = now + (p.scan_ms or self.config["acquisition"].get("default_scan_ms", 1000) * 5) / 1000
                v, q, flags = await self._sdo_read(p.address, p.data_type)
                self._publish(p, v, q, flags, time.time())
            await asyncio.sleep(0.2)

    async def _sdo_read(self, a: dict, data_type: str) -> tuple:
        dev = next(d for d in self.config["connection"]["devices"] if d["id"] == a["device"])
        kind = a.get("data_kind") or ("string" if data_type == "string" else "f32" if data_type == "float" else "i32")
        try:
            raw = await self.sdo.upload(dev["node_id"], a["index"], a.get("subindex", 0))
            self.stats["sdo"] += 1
            v = CO.decode_value(raw, kind)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                v = v * a.get("factor", 1) + a.get("offset", 0)
            return v, Q.GOOD, []
        except ConnectorError as exc:
            if exc.code == "POINT_NOT_FOUND":
                return None, Q.BAD_CONFIG_ERROR, ["NOT_FOUND"]
            if exc.code == "OP_FORBIDDEN":
                return None, Q.BAD_CONFIG_ERROR, ["ACCESS_DENIED"]
            if exc.code == "TYPE_MISMATCH":
                return None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"]
            return None, Q.BAD_COMM_FAILURE, [exc.code]

    # ---------------------------------------------------------------- J1939 requests (spec 12 rule 7)
    def _own_name(self) -> int:
        """A 64-bit J1939 NAME for the address claim: not arbitrary-address capable, industry group 0, function 129
        (off-board diagnostic tool), identity number from the source id."""
        ident = int.from_bytes(hashlib.sha256(str(self.config.get("source_id", "")).encode()).digest()[:3], "big") & 0x1FFFFF
        return ident | (2047 << 21) | (129 << 40)

    async def _requests(self) -> None:
        reqs = self.config["connection"].get("request_pgns") or []
        if not reqs:
            return
        guard = self._guard()
        own = self.config["connection"].get("own_address", 249)
        due = [0.0] * len(reqs)
        await asyncio.sleep(0.5)
        while True:
            if not self.claimed:
                guard.check("ADDRESS_CLAIM")
                await self.bus.send(CB.CanFrame(CB.j1939_id(J.ADDRESS_CLAIM, own, 6, 255), self._own_name().to_bytes(8, "little")))
                self.claimed = True
                await asyncio.sleep(0.25)                                  # J1939-81: wait before using the address
            now = time.monotonic()
            for i, r in enumerate(reqs):
                if now < due[i]:
                    continue
                due[i] = now + r.get("interval_s", 60)
                dest = 255
                if r.get("device"):
                    d = next((x for x in self.config["connection"]["devices"] if x["id"] == r["device"]), {})
                    dest = d.get("source_address", 255) if d.get("source_address") is not None else 255
                guard.check("REQUEST_PGN")
                await self.bus.send(CB.CanFrame(CB.j1939_id(J.REQUEST, own, 6, dest), r["pgn"].to_bytes(3, "little")))
                self.stats["requests"] += 1
            await asyncio.sleep(0.5)

    # ---------------------------------------------------------------- device states
    def _state(self, dev: str, state: str, exc=None) -> None:
        if self.states.get(dev) != state:
            self.states[dev] = state
            self.sink.device_state(dev, state, exc)

    async def _watchdog(self) -> None:
        started = time.monotonic()
        while True:
            await asyncio.sleep(1)
            for d in self.config["connection"]["devices"]:
                limit = d.get("silence_s", 10)
                if time.monotonic() - self.last_seen.get(d["id"], started) > limit and self.states.get(d["id"]) != "unreachable":
                    what = {"j1939": f"source address {d.get('source_address', 'any')}", "canopen": f"CANopen node {d.get('node_id')}",
                            "frames": "its CAN identifiers"}[d.get("kind", "j1939")]
                    self._state(d["id"], "unreachable", ConnectorError("TIMEOUT", f"nothing heard from {what} for {limit} s"))
            for d in self._devices_of_kind("frames"):                      # a frames device without signals: any frame
                if self.table and not any(kind_of(p.address) == "signal" and p.address["device"] == d["id"] for p in self.table.points.values()) \
                        and self.latest.frames and time.time() - max(t for _, t in self.latest.frames.values()) < 2:
                    self._alive(d["id"])
            if self.table:
                for p in self.table.points.values():
                    if kind_of(p.address) == "signal":
                        got = self.latest.frames.get((p.address["can_id"], p.address.get("extended", False)))
                        if got and time.time() - got[1] < 2:
                            self._alive(p.address["device"])

    # ---------------------------------------------------------------- admin operations
    async def _listen(self, config: dict, seconds: float, transmit: bool = False, work=None):
        """Open the bus (listen-only unless transmit) and collect a Latest for a few seconds; work(bus, latest, sdo)
        runs meanwhile when given."""
        bus = await self._open(config, transmit)
        L = Latest()
        sdo = CO.SdoClient(bus, self._guard(), config["connection"].get("sdo_timeout_ms", 1000) / 1000)
        tp_saved, self.tp = self.tp, CB.TransportAssembler()

        async def rx():
            while True:
                f = await bus.recv()
                if not sdo.deliver(f):
                    self.handle(f, L)
        task = asyncio.create_task(rx())
        result = None
        try:
            t0 = time.monotonic()
            if work:
                await asyncio.sleep(min(1.5, seconds))
                result = await work(bus, L, sdo)
            await asyncio.sleep(max(0, seconds - (time.monotonic() - t0)))
            if task.done() and task.exception():
                raise task.exception()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await bus.close()
            self.tp = tp_saved
        return L, result, bus.stats

    async def test_connection(self, config: dict) -> dict:
        """Listens 3 s (and reads each CANopen node's name and identity with SDO when the source reads objects) and
        reports, per device, what was heard."""
        t0 = time.monotonic()
        canopen_sdo = self._needs_transmit(config) and not config["connection"].get("listen_only")

        async def work(bus, L, sdo):
            out = {}
            if canopen_sdo:
                for d in config["connection"]["devices"]:
                    if d.get("kind") == "canopen":
                        try:
                            out[d["id"]] = {"name": CO.decode_value(await sdo.upload(d["node_id"], 0x1008, 0), "string"),
                                            "vendor_id": f"0x{CO.decode_value(await sdo.upload(d['node_id'], 0x1018, 1), 'u32'):08X}"}
                        except ConnectorError as exc:
                            out[d["id"]] = {"sdo_error": exc.message}
            return out
        try:
            L, sdo_info, stats = await self._listen(config, config["connection"].get("test_listen_s", 3), canopen_sdo, work)
        except ConnectorError as exc:
            return {"devices": [{"id": d["id"], "ok": False, "error": exc.as_dict(), "latency_ms": round((time.monotonic() - t0) * 1000, 1)}
                                for d in config["connection"]["devices"]]}
        out = []
        for d in config["connection"]["devices"]:
            e = {"id": d["id"], "latency_ms": round((time.monotonic() - t0) * 1000, 1)}
            k = d.get("kind", "j1939")
            if k == "j1939":
                sa = d.get("source_address")
                pgns = {p: n for s, src in L.sources.items() if sa in (None, s) for p, n in src.items()}
                if not pgns:
                    e.update(ok=False, error={"code": "TIMEOUT", "message": f"no J1939 message from {'source ' + str(sa) if sa is not None else 'any source'} "
                                              f"({stats['frames']} frame(s) on the bus)"})
                else:
                    dm = L.dm1.get(sa, ({"dtcs": []},))[0] if sa is not None else {"dtcs": []}
                    e.update(ok=True, info={"pgns": len(pgns), "known": [J.PGN_NAMES[p].split()[0] for p in sorted(pgns) if p in J.PGN_NAMES][:12],
                                            "active_dtcs": len(dm["dtcs"]), "frames": stats["frames"],
                                            "sources": sorted(s for s in L.sources if sa in (None, s))[:16]})
            elif k == "canopen":
                st = L.nodes.get(d["node_id"])
                pdos = sorted(n for (node, n) in L.pdo if node == d["node_id"])
                extra = (sdo_info or {}).get(d["id"], {})
                if not st and not pdos and "name" not in extra:
                    e.update(ok=False, error={"code": "TIMEOUT", "message": f"node {d['node_id']}: no heartbeat, PDO or SDO answer"})
                else:
                    e.update(ok=True, info={"state": st[0] if st else None, "tpdos": pdos, **extra})
            else:
                wanted = {(p["address"]["can_id"], p["address"].get("extended", False)) for p in config["points"]
                          if p["address"]["device"] == d["id"] and "can_id" in p["address"]}
                heard = [w for w in wanted if w in L.frames]
                if wanted and not heard:
                    e.update(ok=False, error={"code": "TIMEOUT", "message": f"none of the {len(wanted)} configured identifier(s) heard ({stats['frames']} frame(s) on the bus)"})
                elif not wanted and not stats["frames"]:
                    e.update(ok=False, error={"code": "TIMEOUT", "message": "no frame on the bus"})
                else:
                    e.update(ok=True, info={"identifiers_heard": len(heard), "identifiers_configured": len(wanted), "frames": stats["frames"],
                                            "standard_ids": len(L.std_ids), "extended_ids": len(L.ext_ids)})
            out.append(e)
        return {"devices": out}

    async def browse(self, args: dict) -> dict:
        """"" -> devices, "heard" (everything on the bus) and "dbc" (with args.dbc = a DBC file's text);
        "<j1939 device>" -> its parameters with samples and DM1; "<canopen device>" -> identity, TPDO mappings
        read by SDO, state; "<frames device>" -> identifiers heard."""
        cfg = args.get("config") or self.config
        path = args.get("path") or ""
        devs = {d["id"]: d for d in cfg["connection"]["devices"]}
        if path == "dbc":
            return self._browse_dbc(args, devs)
        if not path:
            items = [{"path": d["id"], "name": d.get("name") or d["id"], "kind": "folder", "has_children": True,
                      "info": {"kind": d.get("kind", "j1939"), **({"source_address": d["source_address"]} if d.get("source_address") is not None else {}),
                               **({"node_id": d["node_id"]} if d.get("node_id") is not None else {})}} for d in devs.values()]
            items.append({"path": "heard", "name": "Everything heard on the bus (J1939 sources, CANopen nodes, identifiers)", "kind": "folder", "has_children": True})
            return {"items": items}
        L = self.latest if self.tasks and cfg is self.config else None
        listen = args.get("listen_s", 4)
        if path == "heard":
            if L is None:
                L, _, _ = await self._listen(cfg, listen)
            return {"items": self._heard_items(L, devs)}
        d = devs.get(path)
        if d is None:
            raise ConnectorError("ADDR_INVALID", f"unknown device '{path}'")
        k = d.get("kind", "j1939")
        if k == "canopen":
            return {"items": await self._browse_canopen(cfg, d, L, listen)}
        if L is None:
            L, _, _ = await self._listen(cfg, listen)
        if k == "j1939":
            return {"items": self._browse_j1939(d, L)}
        return {"items": [{"path": f"{path}/{'x' if e else 's'}{cid:X}", "name": f"0x{cid:0{8 if e else 3}X}{' (29-bit)' if e else ''}", "kind": "object",
                           "has_children": False, "info": {"sample": L.frames[(cid, e)][0].hex(" ").upper(), "frames": (L.ext_ids if e else L.std_ids).get(cid, 0)}}
                          for (cid, e) in sorted(L.frames)][:500]}

    def _browse_dbc(self, args: dict, devs: dict) -> dict:
        text = args.get("dbc") or ""
        if not text.strip():
            raise ConnectorError("CFG_INVALID", "send the DBC file's text as args.dbc")
        try:
            msgs = DBC.parse(text)
        except ValueError as exc:
            raise ConnectorError("CFG_INVALID", f"DBC: {exc}") from None
        dev = args.get("device") or next((d["id"] for d in devs.values() if d.get("kind") == "frames"), None)
        if dev is None:
            raise ConnectorError("CFG_INVALID", "add a device of kind 'frames' (CAN signals) first")
        items = []
        for m in msgs:
            for s in m.signals:
                if s.mux == "M":
                    continue
                items.append({"path": f"dbc/{m.name}/{s.name}", "name": f"{m.name}.{s.name}", "kind": "variable", "has_children": False,
                              "data_type": "int" if s.factor == 1 and s.offset == 0 and float(s.factor).is_integer() and not s.values == {} else "float",
                              "address": {"device": dev, **DBC.to_address(m, s)},
                              "info": {"message": f"0x{m.can_id:X}{' (29-bit)' if m.extended else ''}", "unit": s.unit, "description": s.comment or m.comment,
                                       "bits": f"{s.start_bit}|{s.length}@{'1' if s.byte_order == 'little_endian' else '0'}{'-' if s.signed else '+'}",
                                       **({"values": "; ".join(f"{k}={v}" for k, v in list(s.values.items())[:8])} if s.values else {})}})
        return {"items": items, "note": f"{len(msgs)} message(s), {len(items)} signal(s)"}

    def _heard_items(self, L: Latest, devs: dict) -> list:
        items = []
        known_sa = {d.get("source_address") for d in devs.values() if d.get("kind", "j1939") == "j1939"}
        known_node = {d.get("node_id") for d in devs.values() if d.get("kind") == "canopen"}
        for sa, pgns in sorted(L.sources.items()):
            names = [J.PGN_NAMES[p].split()[0] for p in sorted(pgns) if p in J.PGN_NAMES]
            items.append({"path": f"heard/sa{sa}", "name": f"J1939 source address {sa} (0x{sa:02X})", "kind": "folder", "has_children": False,
                          "info": {"found": True, "known": sa in known_sa, "pgns": len(pgns), "messages": ", ".join(names[:10])},
                          "device_entry": {"id": f"ecu-{sa}", "name": f"ECU at source address {sa}", "kind": "j1939", "source_address": sa}})
        for node, (state, _) in sorted(L.nodes.items()):
            items.append({"path": f"heard/node{node}", "name": f"CANopen node {node} ({state})", "kind": "folder", "has_children": False,
                          "info": {"found": True, "known": node in known_node, "state": state},
                          "device_entry": {"id": f"node-{node}", "name": f"CANopen node {node}", "kind": "canopen", "node_id": node}})
        nodes = set(L.nodes)
        other = sorted(cid for cid in L.std_ids if not (CO.classify(cid) and CO.classify(cid)[1] in nodes))
        if other:
            items.append({"path": "heard/std", "name": f"{len(other)} other 11-bit identifier(s): {', '.join(f'0x{c:03X}' for c in other[:12])}",
                          "kind": "object", "has_children": False, "info": {"frames": sum(L.std_ids[c] for c in other)}})
        return items

    def _browse_j1939(self, d: dict, L: Latest) -> list:
        sa = d.get("source_address")
        items = []
        for s in sorted(J.SPNS.values(), key=lambda s: (s.pgn, s.start_bit)):
            got = L.j1939.get((sa, s.pgn)) if sa is not None else max((v for (x, p), v in L.j1939.items() if p == s.pgn), key=lambda x: x[1], default=None)
            if got is None:
                continue
            v, st = J.decode(got[0], s.start_bit, s.length, s.factor, s.offset)
            if st == "na":
                continue
            items.append({"path": f"{d['id']}/spn{s.spn}", "name": f"SPN {s.spn} · {s.name}", "kind": "variable", "has_children": False,
                          "data_type": "float" if not float(s.factor).is_integer() else "int" if s.length < 8 else "float",
                          "address": {"device": d["id"], "spn": s.spn},
                          "info": {"unit": s.unit, "sample": round(v, 3) if v is not None else st, "pgn": f"{s.pgn} {s.acronym}"}})
        if any(p == J.DM1 for (x, p) in L.j1939 if sa in (None, x)):
            for f, label, dt in (("active_count", "DM1 · number of active faults", "int"), ("dtcs", "DM1 · active faults (SPN/FMI)", "string"),
                                 ("lamp_mil", "DM1 · malfunction indicator lamp", "bool"), ("lamp_red", "DM1 · red stop lamp", "bool"),
                                 ("lamp_amber", "DM1 · amber warning lamp", "bool"), ("lamp_protect", "DM1 · protect lamp", "bool")):
                v = self.value_of({"device": d["id"], "dm1": f}, L)[0] if d["id"] in {x["id"] for x in self.config.get("connection", {}).get("devices", [])} else None
                items.append({"path": f"{d['id']}/dm1/{f}", "name": label, "kind": "variable", "has_children": False, "data_type": dt,
                              "address": {"device": d["id"], "dm1": f}, "info": {**({"sample": v} if v is not None else {})}})
        others = sorted(p for (x, p) in L.j1939 if sa in (None, x) and p not in {s.pgn for s in J.SPNS.values()} and p != J.DM1)
        for p in dict.fromkeys(others):
            got = L.j1939.get((sa, p)) if sa is not None else None
            items.append({"path": f"{d['id']}/pgn{p}", "name": f"PGN {p} (0x{p:04X}){' · ' + J.PGN_NAMES[p] if p in J.PGN_NAMES else ''}", "kind": "object",
                          "has_children": False, "info": {"sample": got[0].hex(" ").upper() if got else "", "note": "add its parameters by start bit and length"}})
        return items

    async def _browse_canopen(self, cfg: dict, d: dict, L: Latest | None, listen: float) -> list:
        node = d["node_id"]

        async def work(bus, LL, sdo):
            got = {}
            for idx, sub, kind, label in CO.STANDARD_OBJECTS:
                try:
                    got[(idx, sub)] = (label, CO.decode_value(await sdo.upload(node, idx, sub), kind))
                except ConnectorError as exc:
                    if exc.code == "TIMEOUT" and not got:
                        raise
                    got[(idx, sub)] = (label, None)
            maps = {}
            for n in range(4):
                try:
                    count = CO.decode_value(await sdo.upload(node, 0x1A00 + n, 0), "u8")
                    entries = []
                    for i in range(1, min(count, 8) + 1):
                        entries.append(CO.decode_value(await sdo.upload(node, 0x1A00 + n, i), "u32"))
                    maps[n + 1] = entries
                except ConnectorError:
                    pass
            values = {}
            for n, entries in maps.items():
                for e in entries:
                    idx, sub, bits = e >> 16, (e >> 8) & 0xFF, e & 0xFF
                    try:
                        values[(idx, sub)] = await sdo.upload(node, idx, sub)
                    except ConnectorError:
                        pass
            return got, maps, values
        LL, res, _ = await self._listen(cfg, max(2.0, listen / 2), transmit=not cfg["connection"].get("listen_only"), work=work)
        L = L or LL
        got, maps, values = res
        items = []
        st = L.nodes.get(node)
        items.append({"path": f"{d['id']}/state", "name": "Node state (heartbeat)", "kind": "variable", "has_children": False, "data_type": "string",
                      "address": {"device": d["id"], "field": "state"}, "info": {"sample": st[0] if st else "not heard"}})
        for (idx, sub), (label, v) in got.items():
            if v is None:
                continue
            kind = next(k for i, s, k, _ in CO.STANDARD_OBJECTS if (i, s) == (idx, sub))
            items.append({"path": f"{d['id']}/{idx:04X}.{sub}", "name": f"0x{idx:04X}:{sub} · {label}", "kind": "variable", "has_children": False,
                          "data_type": "string" if kind == "string" else "int",
                          "address": {"device": d["id"], "index": idx, "subindex": sub, "data_kind": kind},
                          "info": {"sample": v if kind == "string" else (f"0x{v:08X}" if idx in (0x1000, 0x1018) else v), "sdo": True}})
        for n, entries in maps.items():
            bit = 0
            for e in entries:
                idx, sub, bits = e >> 16, (e >> 8) & 0xFF, e & 0xFF
                raw = values.get((idx, sub))
                kind = {8: "u8", 16: "i16", 32: "i32"}.get(bits, "u32")
                sample = None
                if raw is not None and bits in (8, 16, 32):
                    try:
                        sample = CO.decode_value(raw, kind)
                    except ConnectorError:
                        sample = None
                items.append({"path": f"{d['id']}/tpdo{n}/{bit}", "name": f"TPDO{n} bits {bit}-{bit + bits - 1} · object 0x{idx:04X}:{sub}", "kind": "variable",
                              "has_children": False, "data_type": "int" if bits <= 32 else "float",
                              "address": {"device": d["id"], "pdo": n, "start_bit": bit, "length": bits, "signed": bits in (16, 32)},
                              "info": {"sample": sample, "mapping": f"0x{e:08X}", "cob_id": f"0x{CO.TPDO[n - 1] + node:03X}"}})
                bit += bits
        return items

    async def read_now(self, args: dict) -> dict:
        wanted = [(t, self.table.points[t].address, self.table.points[t].data_type) for t in args.get("tag_ids") or [] if self.table and t in self.table.points]
        wanted += [(None, a["address"], a.get("data_type", "float")) for a in args.get("addresses") or []]
        out = []
        for t, a, dtp in wanted:
            if kind_of(a) == "sdo":
                if not self.sdo or not self.bus:
                    v, q, f = None, Q.BAD_COMM_FAILURE, ["NOT_CONNECTED"]
                else:
                    v, q, f = await self._sdo_read(a, dtp)
                ts = time.time()
            else:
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
        return {**self.stats, **({f"bus_{k}": v for k, v in self.bus.stats.items()} if self.bus else {}),
                "j1939_sources": len(self.latest.sources), "canopen_nodes": len(self.latest.nodes), "identifiers": len(self.latest.frames),
                **({"sdo_" + k: v for k, v in self.sdo.stats.items()} if self.sdo else {})}


def iso_of(ts: float) -> str:
    import datetime as dt
    return iso(dt.datetime.fromtimestamp(ts, dt.timezone.utc))
