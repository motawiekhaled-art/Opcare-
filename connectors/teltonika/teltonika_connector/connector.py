"""Teltonika connector (spec OSS-DAQ-CON-001 section 15.40), built on opcare_connector_sdk and Opcare's own AVL code
(avl.py).

Fleet trackers (Teltonika FMB / FMC / FMM / FMT: vehicles, trucks, gensets, machines, containers) connect over the
mobile network to a TCP port of the edge node and push AVL records: position, speed, heading, satellites, and IO
elements (ignition, movement, voltages, odometer, fuel, CAN and OBD data, temperatures, alarms). Configured trackers
are devices, recognised by IMEI. Each record is published with its own time (records buffered on the tracker while it
was out of coverage are delivered later and published as such); alarms, crashes, jamming, towing, unplugging and
overspeeding are events.

Read-only (spec 12 and 15.40): the connector answers what the protocol requires — the IMEI reply (accept a configured
tracker, refuse any other) and the count of records received — and nothing else; it never sends Codec 12 commands
(SMS / GPRS commands that change a tracker).
"""
from __future__ import annotations

import asyncio
import datetime as dt
import ipaddress
import struct
import time

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, iso, now_iso

from . import avl as T


def to_type(v, data_type: str):
    if v is None:
        raise TypeError
    if data_type == "string":
        return str(v)
    if data_type == "bool":
        if isinstance(v, (int, float)) and v in (0, 1):
            return bool(v)
        raise TypeError
    if isinstance(v, str):
        raise TypeError
    if data_type in ("int", "enum"):
        if isinstance(v, float) and not v.is_integer():
            raise TypeError
        return int(v)
    return float(v)


def iso_ms(ms: int) -> str:
    return iso(dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc))


class TeltonikaConnector(Connector):
    type = "teltonika"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.server: asyncio.base_events.Server | None = None
        self.tasks: list[asyncio.Task] = []
        self.by_imei: dict[str, dict] = {}
        self.states: dict[str, str] = {}
        self.last: dict[str, T.Record] = {}
        self.last_seen: dict[str, float] = {}
        self.sessions: dict[str, tuple] = {}
        self.unknown: dict[str, dict] = {}
        self.stats = {"connections": 0, "refused": 0, "packets": 0, "records": 0, "bad_packets": 0, "events": 0}
        self.guard = None

    def devices(self, config: dict) -> list[str]:
        return [d["id"] for d in config["connection"]["devices"]]

    def device_of(self, address: dict) -> str:
        return address["device"]

    async def validate(self, config: dict) -> list[str]:
        errs, seen = [], {}
        c = config["connection"]
        for d in c["devices"]:
            if d["imei"] in seen:
                errs.append(f"{d['id']}: IMEI {d['imei']} is also {seen[d['imei']]}")
            seen[d["imei"]] = d["id"]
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
            if ("field" in a) == ("io" in a):
                errs.append(f"{t}: give either field (GPS) or io (an IO element id)")
        return errs

    # ---------------------------------------------------------------- lifecycle
    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        self.by_imei = {d["imei"]: d for d in config["connection"]["devices"]}
        self.guard = ReadOnlyGuard("teltonika", ALLOW["teltonika"], on_block=self._blocked)
        self.tasks = [asyncio.create_task(self._serve()), asyncio.create_task(self._watchdog())]

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        if config["connection"] != self.config.get("connection"):
            return False
        self.config, self.table = config, table
        return True

    async def stop(self) -> None:
        if self.server:
            self.server.close()
            self.server = None
        for _, w in list(self.sessions.values()):
            w.close()
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.tasks = []

    def _blocked(self, request: str) -> None:
        if self.sink:
            self.sink.event("guard.blocked", "critical", f"Blocked Teltonika {request}", attrs={"request": request})

    async def _serve(self) -> None:
        c = self.config["connection"]
        delay = 1.0
        while True:
            try:
                self.server = await asyncio.start_server(self._session, c.get("bind_address", "0.0.0.0"), c.get("bind_port", 5027))
                self.sink.event("teltonika.listening", "info", f"Waiting for trackers on TCP port {c.get('bind_port', 5027)}")
                await self.server.serve_forever()
            except OSError as exc:
                err = ConnectorError("CONN_REFUSED", f"cannot listen on TCP {c.get('bind_port', 5027)}: {exc.strerror or exc}")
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

    async def _session(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        peer = (w.get_extra_info("peername") or ("?",))[0]
        self.stats["connections"] += 1
        if not self._allowed_peer(peer):                                   # spec 2 rule 4: closed before anything is read
            self.stats["refused"] += 1
            w.close()
            return
        dev = None
        timeout = self.config["connection"].get("session_timeout_s", 600)
        try:
            buf = b""
            while True:
                imei, used = T.parse_imei(buf)
                if imei:
                    buf = buf[used:]
                    break
                d = await asyncio.wait_for(r.read(64), 30)
                if not d:
                    return
                buf += d
            d = self.by_imei.get(imei)
            self.guard.check("IMEI_REPLY")
            if d is None:
                self.stats["refused"] += 1
                u = self.unknown.setdefault(imei, {"count": 0})
                u.update(count=u["count"] + 1, peer=peer, last=now_iso())
                w.write(b"\x00")
                await w.drain()
                return
            dev = d["id"]
            w.write(b"\x01")
            await w.drain()
            if dev in self.sessions:
                self.sessions[dev][1].close()                              # the tracker reconnected: drop the old session
            self.sessions[dev] = (peer, w)
            self._alive(dev)
            while True:
                n = T.packet_length(buf)
                while n is None or len(buf) < n:
                    data = await asyncio.wait_for(r.read(4096), timeout)
                    if not data:
                        return
                    buf += data
                    n = T.packet_length(buf)
                pkt, buf = buf[:n], buf[n:]
                self.stats["packets"] += 1
                try:
                    codec, recs = T.parse_packet(pkt)
                except T.AvlError as exc:
                    self.stats["bad_packets"] += 1
                    self.sink.event("teltonika.bad_packet", "low", f"{dev}: {exc}", device=dev)
                    self.guard.check("RECORDS_ACK")
                    w.write(struct.pack(">I", 0))                          # nothing accepted: the tracker sends them again
                    await w.drain()
                    continue
                for rec in sorted(recs, key=lambda x: x.time_ms):
                    self.handle(dev, rec)
                self.guard.check("RECORDS_ACK")
                w.write(struct.pack(">I", len(recs)))
                await w.drain()
        except (asyncio.TimeoutError, ConnectionError, OSError, T.AvlError):
            pass
        finally:
            if dev and self.sessions.get(dev, (None, None))[1] is w:
                self.sessions.pop(dev, None)
            w.close()

    def _alive(self, dev: str) -> None:
        self.last_seen[dev] = time.monotonic()
        if self.states.get(dev) != "connected":
            self._state(dev, "connected")
        self.sink.device_ok(dev)

    def _state(self, dev: str, state: str, exc=None) -> None:
        if self.states.get(dev) != state:
            self.states[dev] = state
            self.sink.device_state(dev, state, exc)

    def handle(self, dev: str, rec: T.Record) -> None:
        self.stats["records"] += 1
        self._alive(dev)
        prev = self.last.get(dev)
        if prev is None or rec.time_ms >= prev.time_ms:
            self.last[dev] = rec
        ts = iso_ms(rec.time_ms)
        gps = rec.gps()
        for p in self.table.by_device(dev) if self.table else []:
            if not p.enabled:
                continue
            a = p.address
            if "field" in a:
                v = gps.get(a["field"])
                if v is None:
                    self.sink.value(p.tag_id, None, Q.UNCERTAIN, ts=ts, flags=["NO_GPS_FIX"], record=True)
                    continue
            else:
                if a["io"] not in rec.io:
                    continue                                            # not in this record (trackers send changed IO only)
                v = T.io_value(a["io"], rec.io[a["io"]], rec.sizes.get(a["io"], 4), a.get("factor"), a.get("signed"))
                if a.get("offset"):
                    v = v + a["offset"]
            try:
                self.sink.value(p.tag_id, to_type(v, p.data_type), Q.GOOD, ts=ts, record=True)
            except (TypeError, ValueError):
                self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, ts=ts, flags=["TYPE_MISMATCH"], record=True)
        ev = T.EVENTS.get(rec.event_io)
        if ev and rec.io.get(rec.event_io):
            self.stats["events"] += 1
            self.sink.event(ev[0], ev[1], f"{dev}: {ev[2]}", device=dev,
                            attrs={"io": rec.event_io, "value": T.io_value(rec.event_io, rec.io[rec.event_io], rec.sizes.get(rec.event_io, 1)),
                                   "time": ts, **({"latitude": rec.latitude, "longitude": rec.longitude} if rec.latitude is not None else {})})

    async def _watchdog(self) -> None:
        started = time.monotonic()
        while True:
            await asyncio.sleep(1)
            for d in self.config["connection"]["devices"]:
                limit = d.get("silence_s", 900)
                if time.monotonic() - self.last_seen.get(d["id"], started) > limit and self.states.get(d["id"]) != "unreachable":
                    self._state(d["id"], "unreachable", ConnectorError("TIMEOUT", f"tracker {d['imei']} has sent nothing for {limit} s"))

    # ---------------------------------------------------------------- admin
    def _fields(self, dev: str, rec: T.Record | None) -> list:
        items = []
        gps = rec.gps() if rec else {}
        for k, (n, u) in T.GPS_FIELDS.items():
            items.append({"path": f"{dev}/{k}", "name": n, "kind": "variable", "has_children": False, "data_type": "float" if k in ("latitude", "longitude") else "int",
                          "address": {"device": dev, "field": k}, "info": {**({"unit": u} if u else {}), **({"sample": gps[k]} if gps.get(k) is not None else {})}})
        for iid in sorted((rec.io if rec else {})):
            name, factor, unit, _ = T.IO_NAMES.get(iid, (f"IO {iid}", 1, "", False))
            v = T.io_value(iid, rec.io[iid], rec.sizes.get(iid, 4))
            items.append({"path": f"{dev}/io{iid}", "name": f"{name} (IO {iid})", "kind": "variable", "has_children": False,
                          "data_type": "string" if isinstance(v, str) else "float" if isinstance(v, float) else "int",
                          "address": {"device": dev, "io": iid}, "info": {**({"unit": unit} if unit else {}), "sample": v}})
        return items

    async def test_connection(self, config: dict) -> dict:
        """With the source running: each tracker's session and last record. Before saving: binds the port for
        test_listen_s seconds and reports which configured trackers connected (refusing others as usual)."""
        t0 = time.monotonic()
        if self.tasks and self.server:
            return {"devices": [self._test_entry(d, t0) for d in config["connection"]["devices"]]}
        tmp = TeltonikaConnector()
        tmp.config = config
        tmp.by_imei = {d["imei"]: d for d in config["connection"]["devices"]}
        tmp.guard = ReadOnlyGuard("teltonika", ALLOW["teltonika"])
        tmp.sink = _NullSink()
        c = config["connection"]
        try:
            srv = await asyncio.start_server(tmp._session, c.get("bind_address", "0.0.0.0"), c.get("bind_port", 5027))
        except OSError as exc:
            err = {"code": "CONN_REFUSED", "message": f"cannot listen on TCP {c.get('bind_port', 5027)}: {exc.strerror or exc}"}
            return {"devices": [{"id": d["id"], "ok": False, "error": err, "latency_ms": 0} for d in c["devices"]]}
        try:
            end = time.monotonic() + c.get("test_listen_s", 20)
            want = {d["id"] for d in c["devices"]}
            while time.monotonic() < end and not want <= set(tmp.last):
                await asyncio.sleep(0.2)
        finally:
            srv.close()
            for _, w in list(tmp.sessions.values()):
                w.close()
        self.unknown.update(tmp.unknown)
        return {"devices": [tmp._test_entry(d, t0) for d in c["devices"]]}

    def _test_entry(self, d: dict, t0: float) -> dict:
        e = {"id": d["id"], "latency_ms": round((time.monotonic() - t0) * 1000, 1)}
        rec = self.last.get(d["id"])
        if rec is None:
            e.update(ok=False, error={"code": "TIMEOUT", "message": f"tracker {d['imei']} has not connected yet (trackers send every 1-5 min; check its server "
                                      f"address and port in the Teltonika Configurator){'; refused IMEIs: ' + ', '.join(self.unknown) if self.unknown else ''}"})
        else:
            e.update(ok=True, info={"imei": d["imei"], "peer": self.sessions.get(d["id"], ("not connected now",))[0], "last_record": iso_ms(rec.time_ms),
                                    "latitude": rec.latitude, "longitude": rec.longitude, "speed": rec.speed, "satellites": rec.satellites,
                                    "io_elements": len(rec.io), "records": self.stats["records"]})
        return e

    async def browse(self, args: dict) -> dict:
        cfg = args.get("config") or self.config
        path = args.get("path") or ""
        devs = {d["id"]: d for d in cfg["connection"]["devices"]}
        if not path:
            items = [{"path": d["id"], "name": d.get("name") or d["id"], "kind": "folder", "has_children": True,
                      "info": {"imei": d["imei"], "connected": d["id"] in self.sessions,
                               **({"last_record": iso_ms(self.last[d["id"]].time_ms)} if d["id"] in self.last else {})}} for d in devs.values()]
            known = {d["imei"] for d in devs.values()}
            for imei, u in sorted(self.unknown.items()):
                if imei not in known:
                    items.append({"path": f"refused:{imei}", "name": f"Tracker {imei} (refused: not configured)", "kind": "folder", "has_children": False,
                                  "info": {"found": True, **u}, "device_entry": {"id": f"tracker-{imei[-6:]}", "name": f"Tracker {imei}", "imei": imei}})
            return {"items": items}
        d = devs.get(path)
        if d is None:
            raise ConnectorError("ADDR_INVALID", f"unknown device '{path}'")
        rec = self.last.get(path)
        if rec is None and not self.tasks:
            raise ConnectorError("TIMEOUT", "no record from this tracker yet: save the source and wait for the tracker's next report")
        return {"items": self._fields(path, rec)}

    async def read_now(self, args: dict) -> dict:
        wanted = [(t, self.table.points[t].address, self.table.points[t].data_type) for t in args.get("tag_ids") or [] if self.table and t in self.table.points]
        wanted += [(None, a["address"], a.get("data_type", "float")) for a in args.get("addresses") or []]
        out = []
        for t, a, dtp in wanted:
            rec = self.last.get(a["device"])
            v, ts = None, now_iso()
            if rec:
                ts = iso_ms(rec.time_ms)
                v = rec.gps().get(a["field"]) if "field" in a else (T.io_value(a["io"], rec.io[a["io"]], rec.sizes.get(a["io"], 4)) if a["io"] in rec.io else None)
            try:
                res = {"v": to_type(v, dtp), "q": Q.GOOD} if v is not None else {"v": None, "q": Q.BAD_COMM_FAILURE, "f": ["NOT_REPORTED"]}
            except (TypeError, ValueError):
                res = {"v": None, "q": Q.BAD_CONFIG_ERROR, "f": ["TYPE_MISMATCH"]}
            out.append({**res, "ts": ts, **({"t": t} if t else {"address": a})})
        return {"values": out}

    async def diagnostics(self) -> dict:
        return {**self.stats, "sessions": len(self.sessions), "refused_imeis": len(self.unknown)}


class _NullSink:
    def value(self, *a, **k):
        pass

    def device_state(self, *a, **k):
        pass

    def device_ok(self, *a, **k):
        pass

    def event(self, *a, **k):
        pass
