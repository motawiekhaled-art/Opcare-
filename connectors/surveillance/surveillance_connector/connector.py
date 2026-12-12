"""Air traffic surveillance connector (spec OSS-DAQ-CON-001 section 15.50): aircraft seen by an ADS-B / Mode S
receiver (Beast binary, AVR or SBS-1 BaseStation over TCP, from dump1090, readsb, Radarcape and others) or reported
by an air traffic surveillance system in ASTERIX over UDP (CAT021 ADS-B, CAT048 monoradar, CAT062 system tracks).

Aircraft are kept in a table, updated message by message: identification, position (CPR global and local
decoding), altitude, velocity, squawk and emergency status. Points follow an aircraft (by 24-bit address, callsign
or track number) or the receiver as a whole; emergencies and watch-list aircraft become events.
Strictly passive: the connector receives; nothing is ever sent to the receiver or onto the radio channel.
"""
from __future__ import annotations

import asyncio
import fnmatch
import math
import random
import socket
import time

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso
from opcare_connector_sdk.records import coerce, parse_time

from . import asterix as AX
from . import feeds as FD
from . import modes as MS

FIELDS = ["callsign", "lat", "lon", "altitude", "geo_altitude", "ground_speed", "track", "heading", "vertical_rate", "squawk", "emergency",
          "on_ground", "category", "age", "distance", "messages"]
SUMMARY = ["aircraft", "positions", "messages", "messages_per_s", "max_range_km", "emergencies"]
DEFAULT_PORTS = {"beast": 30005, "avr": 30002, "sbs": 30003, "asterix": 8600}


def haversine_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 6371.0088 * 2 * math.asin(math.sqrt(min(1.0, h)))


class Aircraft:
    __slots__ = ("key", "icao", "track_number", "data", "seen", "pos_t", "cpr", "messages", "source")

    def __init__(self, key: str, icao: str | None = None, track_number: str | None = None):
        self.key, self.icao, self.track_number = key, icao, track_number
        self.data: dict = {}
        self.seen = self.pos_t = 0.0
        self.cpr: dict = {}                                # parity -> (cpr, monotonic time, surface)
        self.messages = 0
        self.source = None


class SurveillanceConnector(Connector):
    type = "surveillance"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.tasks: list[asyncio.Task] = []
        self.aircraft: dict[str, Aircraft] = {}
        self.by_icao: dict[str, Aircraft] = {}
        self.sent: dict[str, tuple] = {}
        self.emerg: dict[str, str] = {}
        self.watched: set[str] = set()
        self.state = None
        self.transport = None
        self.rate: list[tuple[float, int]] = []
        self.stats = {"messages": 0, "bad_crc": 0, "decoded": 0, "positions": 0, "rejected_positions": 0, "asterix_records": 0,
                      "frames_lost": 0, "connections": 0, "events": 0}
        self.guard = ReadOnlyGuard("surveillance", ALLOW["surveillance"])

    # ---------------------------------------------------------------- configuration
    def devices(self, config: dict) -> list[str]:
        return ["receiver"]

    def device_of(self, address: dict) -> str:
        return "receiver"

    async def validate(self, config: dict) -> list[str]:
        c, errs = config["connection"], []
        if c["input"] in ("beast", "avr", "sbs") and not c.get("host"):
            errs.append(f"connection: input '{c['input']}' needs host")
        return errs

    @property
    def _ref(self) -> tuple[float, float] | None:
        r = self.config.get("connection", {}).get("receiver")
        return (r["lat"], r["lon"]) if r else None

    # ---------------------------------------------------------------- lifecycle
    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        self.guard = ReadOnlyGuard("surveillance", ALLOW["surveillance"], on_block=lambda r: sink.event(
            "guard.blocked", "critical", f"Blocked surveillance request {r}", attrs={"request": r}))
        c = config["connection"]
        self.tasks = [asyncio.create_task(self._tcp(c) if c["input"] != "asterix" else self._udp(c)), asyncio.create_task(self._publisher())]

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        return False

    async def stop(self) -> None:
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.tasks = []
        if self.transport:
            self.transport.close()
            self.transport = None

    def _set_state(self, state: str, exc=None) -> None:
        if self.state != state:
            self.state = state
            self.sink.device_state("receiver", state, exc)

    async def _tcp(self, c: dict) -> None:
        delay = 1.0
        host, port = c["host"], c.get("port", DEFAULT_PORTS[c["input"]])
        while True:
            w = None
            try:
                self.guard.check("CONNECT")
                r, w = await asyncio.wait_for(asyncio.open_connection(host, port), c.get("timeout_ms", 5000) / 1000)
                self.stats["connections"] += 1
                self._set_state("connected")
                delay = 1.0
                beast = FD.BeastParser()
                pending = b""
                idle = c.get("idle_timeout_s", 60)
                while True:
                    data = await asyncio.wait_for(r.read(65536), idle)
                    if not data:
                        raise ConnectorError("CONN_CLOSED", f"{host}:{port}: the receiver closed the connection")
                    if c["input"] == "beast":
                        for typ, _sig, msg in beast.feed(data):
                            if typ != 0x31:
                                self._modes(msg)
                        self.stats["frames_lost"] = beast.bad
                    else:
                        pending += data
                        *lines, pending = pending.split(b"\n")
                        if len(pending) > 4096:
                            pending = b""
                        for ln in lines:
                            s = ln.decode("ascii", "replace")
                            if c["input"] == "avr":
                                msg = FD.avr(s)
                                if msg:
                                    self._modes(msg)
                            else:
                                rep = FD.sbs(s)
                                if rep:
                                    self._report(rep["icao"], None, rep, "sbs")
            except asyncio.CancelledError:
                raise
            except Exception as exc:                                  # noqa: BLE001 — never let the loop die
                if isinstance(exc, asyncio.TimeoutError):
                    exc = ConnectorError("CONN_TIMEOUT", f"{host}:{port}: no data for {c.get('idle_timeout_s', 60)} s")
                elif isinstance(exc, OSError):
                    exc = ConnectorError("CONN_REFUSED", f"{host}:{port}: {exc.strerror or exc}")
                elif not isinstance(exc, ConnectorError):
                    exc = ConnectorError("INTERNAL", f"{type(exc).__name__}: {exc}")
                self._set_state("unreachable", exc)
                await asyncio.sleep(delay * random.uniform(0.8, 1.2))
                delay = min(delay * 2, 30.0)
            finally:
                if w:
                    w.close()

    async def _udp(self, c: dict) -> None:
        self.guard.check("LISTEN")
        loop = asyncio.get_running_loop()
        me = self
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        group = c.get("multicast_group")
        sock.bind((group if group else c.get("bind_host", "0.0.0.0"), c.get("port", DEFAULT_PORTS["asterix"])))
        if group:
            iface = socket.inet_aton(c.get("interface", "0.0.0.0"))
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, socket.inet_aton(group) + iface)
        allowed = set(c.get("senders") or [])

        class P(asyncio.DatagramProtocol):
            def datagram_received(self, data, addr):
                if allowed and addr[0] not in allowed:
                    return
                try:
                    for cat, rec in AX.records(data):
                        me.stats["asterix_records"] += 1
                        me._asterix(AX.interpret(cat, rec))
                    me._set_state("connected")
                except ConnectorError:
                    me.stats["frames_lost"] += 1
        self.transport, _ = await loop.create_datagram_endpoint(P, sock=sock)
        silent = c.get("idle_timeout_s", 60)
        while True:
            await asyncio.sleep(1)
            last = max((a.seen for a in self.aircraft.values()), default=0)
            if self.state == "connected" and time.monotonic() - last > silent:
                self._set_state("unreachable", ConnectorError("CONN_TIMEOUT", f"no ASTERIX data for {silent} s"))

    # ---------------------------------------------------------------- decoding into the table
    def _get(self, key: str, icao: str | None = None, track: str | None = None) -> Aircraft:
        a = self.aircraft.get(key)
        if a is None:
            a = self.aircraft[key] = Aircraft(key, icao, track)
            if icao:
                self.by_icao[icao] = a
        return a

    def _modes(self, msg: bytes) -> None:
        self.stats["messages"] += 1
        d = MS.decode(msg)
        if d is None:
            self.stats["bad_crc"] += 1
            return
        if "icao" in d:
            icao = d["icao"]
        else:
            icao = d.pop("icao_ap")                          # address/parity: only for aircraft already known
            if icao not in self.by_icao:
                return
        self.stats["decoded"] += 1
        a = self._get(icao, icao)
        a.messages += 1
        a.seen = time.monotonic()
        a.source = "adsb" if d["df"] in (17, 18) else a.source or "modes"
        fields = {k: d[k] for k in ("callsign", "category", "altitude", "ground_speed", "track", "heading", "vertical_rate", "squawk",
                                    "on_ground") if d.get(k) is not None}
        if d.get("emergency") or (d.get("tc") == 28 and "squawk" in d):
            fields["emergency"] = d.get("emergency")
        a.data.update(fields)
        if "cpr" in d:
            self._position(a, d)
        self._check_events(a)

    def _position(self, a: Aircraft, d: dict) -> None:
        now = time.monotonic()
        surface = d["kind"] == "surface"
        a.cpr[d["odd"]] = (d["cpr"], now, surface)
        other = a.cpr.get(not d["odd"])
        pos = None
        ref = self._ref
        if other and other[2] == surface and now - other[1] < (25 if surface else 10):
            even, odd = (a.cpr[False][0], a.cpr[True][0])
            pos = MS.cpr_global(even, odd, d["odd"], surface, ref or ((a.data["lat"], a.data["lon"]) if "lat" in a.data else None))
        last = (a.data["lat"], a.data["lon"]) if "lat" in a.data and now - a.pos_t < 30 else None
        if pos is None and (last or ref):
            pos = MS.cpr_local(d["cpr"], d["odd"], last or ref, surface)
        if pos is None:
            return
        max_km = self.config["connection"].get("max_range_km", 500)
        if (ref and haversine_km(ref, pos) > max_km) or (last and haversine_km(last, pos) > 50):
            self.stats["rejected_positions"] += 1
            return
        a.data["lat"], a.data["lon"] = pos
        a.pos_t = now
        self.stats["positions"] += 1

    def _report(self, icao: str | None, track: str | None, rep: dict, source: str) -> None:
        key = icao or f"TRK-{track}"
        a = self._get(key, icao, track)
        a.messages += 1
        a.seen = time.monotonic()
        a.source = source
        for k in ("callsign", "lat", "lon", "altitude", "geo_altitude", "ground_speed", "track", "vertical_rate", "squawk", "emergency", "on_ground",
                  "range_nm", "azimuth"):
            if rep.get(k) is not None:
                a.data[k] = rep[k]
        if "lat" in rep:
            a.pos_t = a.seen
            self.stats["positions"] += 1
        if source == "sbs" and "emergency" not in rep and "squawk" in rep:
            a.data.pop("emergency", None)
        self._check_events(a)

    def _asterix(self, t: dict) -> None:
        track = f"{t.get('sac', 0)}/{t.get('sic', 0)}/{t['track_number']}" if "track_number" in t else None
        if t.get("ended") and track:
            gone = self.aircraft.pop(t.get("icao") or f"TRK-{track}", None)
            if gone and gone.icao:
                self.by_icao.pop(gone.icao, None)
            return
        if not t.get("icao") and not track:
            return
        if t["cat"] == 48 and "range_nm" in t and self.config["connection"].get("radar"):
            r = self.config["connection"]["radar"]                 # polar -> WGS-84 around the radar (spherical earth)
            d, az = t["range_nm"] * 1.852 / 6371.0088, math.radians(t["azimuth"])
            la1, lo1 = math.radians(r["lat"]), math.radians(r["lon"])
            la2 = math.asin(math.sin(la1) * math.cos(d) + math.cos(la1) * math.sin(d) * math.cos(az))
            lo2 = lo1 + math.atan2(math.sin(az) * math.sin(d) * math.cos(la1), math.cos(d) - math.sin(la1) * math.sin(la2))
            t["lat"], t["lon"] = round(math.degrees(la2), 6), round((math.degrees(lo2) + 540) % 360 - 180, 6)
        src = {21: "asterix-021", 48: "asterix-048", 62: "asterix-062"}[t["cat"]]
        self._report(t.get("icao"), track, t, src)
        if track and t.get("icao"):
            self.aircraft[t["icao"]].track_number = track

    # ---------------------------------------------------------------- events
    def _check_events(self, a: Aircraft) -> None:
        emg = a.data.get("emergency") or MS.SQUAWK_EMERGENCY.get(a.data.get("squawk", ""))
        prev = self.emerg.get(a.key)
        if emg and emg != prev:
            self.emerg[a.key] = emg
            cs = a.data.get("callsign") or a.key
            self._event("surveillance.emergency", "critical" if a.data.get("squawk") in ("7500", "7700") or emg in ("general", "unlawful interference") else "high",
                        f"{cs}: emergency — {emg}" + (f" (squawk {a.data['squawk']})" if a.data.get("squawk") else ""), a, {"change": "new", "emergency": emg})
        elif not emg and prev:
            self.emerg.pop(a.key)
            self._event("surveillance.emergency", "info", f"{a.data.get('callsign') or a.key}: emergency cleared", a, {"change": "cleared"})
        watch = self.config["connection"].get("watch") or []
        if watch and a.key not in self.watched:
            ids = [a.key, a.data.get("callsign") or ""]
            if any(fnmatch.fnmatchcase(x.upper(), w.upper()) for w in watch for x in ids if x):
                self.watched.add(a.key)
                self._event("surveillance.watch", "medium", f"{a.data.get('callsign') or a.key} is in view", a, {"change": "appeared"})

    def _event(self, typ: str, sev: str, msg: str, a: Aircraft, extra: dict) -> None:
        attrs = {"aircraft": a.key, "icao": a.icao, "callsign": a.data.get("callsign"), "squawk": a.data.get("squawk"), "lat": a.data.get("lat"),
                 "lon": a.data.get("lon"), "altitude": a.data.get("altitude"), "track_number": a.track_number, **extra}
        self.sink.event(typ, sev, msg, device="receiver", attrs={k: v for k, v in attrs.items() if v is not None})
        self.stats["events"] += 1

    def _expire(self) -> None:
        now, max_age = time.monotonic(), self.config["connection"].get("max_age_s", 60)
        for k, a in list(self.aircraft.items()):
            if now - a.seen > max_age:
                del self.aircraft[k]
                if a.icao:
                    self.by_icao.pop(a.icao, None)
                if k in self.watched:
                    self.watched.discard(k)
                    self._event("surveillance.watch", "info", f"{a.data.get('callsign') or k} is out of view", a, {"change": "lost"})
                self.emerg.pop(k, None)

    # ---------------------------------------------------------------- values
    def _find(self, addr: dict) -> Aircraft | None:
        if "aircraft" in addr:
            return self.by_icao.get(addr["aircraft"].upper()) or self.aircraft.get(addr["aircraft"].upper())
        if "callsign" in addr:
            cs = addr["callsign"].upper()
            return next((a for a in self.aircraft.values() if (a.data.get("callsign") or "").upper() == cs), None)
        if "track" in addr:
            return next((a for a in self.aircraft.values() if a.track_number == addr["track"]), None)
        return None

    def value_of(self, addr: dict, data_type: str) -> tuple:
        now = time.monotonic()
        if "summary" in addr:
            f = addr["summary"]
            if f == "aircraft":
                v = len(self.aircraft)
            elif f == "positions":
                v = sum(1 for a in self.aircraft.values() if now - a.pos_t < 60 and "lat" in a.data)
            elif f == "messages":
                v = self.stats["messages"] + self.stats["asterix_records"]
            elif f == "emergencies":
                v = len(self.emerg)
            elif f == "messages_per_s":
                total = self.stats["messages"] + self.stats["asterix_records"]
                self.rate = [x for x in self.rate if now - x[0] <= 10] + [(now, total)]
                v = round((self.rate[-1][1] - self.rate[0][1]) / max(self.rate[-1][0] - self.rate[0][0], 1e-6), 1) if len(self.rate) > 1 else 0.0
            else:
                ref = self._ref
                if not ref:
                    return None, Q.BAD_CONFIG_ERROR, ["NO_RECEIVER_POSITION"], None
                v = round(max((haversine_km(ref, (a.data["lat"], a.data["lon"])) for a in self.aircraft.values()
                               if "lat" in a.data and now - a.pos_t < 60), default=0.0), 1)
            return coerce(v, data_type), Q.GOOD, [], None
        a = self._find(addr)
        if a is None:
            return None, Q.BAD, ["NOT_IN_VIEW"], None
        f = addr.get("field", "altitude")
        if f == "age":
            v = round(now - a.seen, 1)
        elif f == "messages":
            v = a.messages
        elif f == "distance":
            if not self._ref or "lat" not in a.data:
                return None, Q.BAD, ["NO_POSITION"], None
            v = round(haversine_km(self._ref, (a.data["lat"], a.data["lon"])), 2)
        else:
            v = a.data.get(f)
            if f == "emergency" and v is None:
                v = MS.SQUAWK_EMERGENCY.get(a.data.get("squawk", "")) or "none"
            if v is None:
                return None, Q.BAD, ["NOT_REPORTED"], None
        stale = f in ("lat", "lon") and now - a.pos_t > 30
        try:
            v = coerce(v, data_type)
        except (TypeError, ValueError):
            return None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"], None
        return v, (Q.UNCERTAIN_LAST_USABLE if stale else Q.GOOD), (["STALE_POSITION"] if stale else []), None

    async def _publisher(self) -> None:
        while True:
            try:
                self._expire()
                for p in list(self.table.points.values()):
                    v, q, f, ts = self.value_of(p.address, p.data_type)
                    key = (v, q, tuple(f))
                    if self.sent.get(p.tag_id) != key:
                        self.sent[p.tag_id] = key
                        self.sink.value(p.tag_id, v, q, ts=ts, flags=f)
            except Exception as exc:                                  # noqa: BLE001
                self.sink.event("connector.error", "medium", f"surveillance publisher: {type(exc).__name__}: {exc}")
            await asyncio.sleep(max(self.config["acquisition"].get("default_scan_ms", 1000), 200) / 1000)

    # ---------------------------------------------------------------- admin
    async def test_connection(self, config: dict) -> dict:
        return (await self._probe(config))[0]

    async def _probe(self, config: dict, listen_s: float | None = None) -> tuple[dict, "SurveillanceConnector | None"]:
        """Listen for a while with a separate aircraft table: -> (test result, the probe that heard the traffic)."""
        c = config["connection"]
        t0 = time.monotonic()
        listen_s = c.get("test_listen_s", 5) if listen_s is None else listen_s
        if c["input"] == "asterix":
            if self.transport and config.get("connection") == self.config.get("connection"):
                n0 = self.stats["asterix_records"]
                await asyncio.sleep(min(listen_s, 3))
                n = self.stats["asterix_records"] - n0
                return {"devices": [{"id": "receiver", "ok": n > 0, "latency_ms": 0, "info": {"records": n, "aircraft": len(self.aircraft)},
                                     **({} if n else {"error": {"code": "CONN_TIMEOUT", "message": "no ASTERIX records arrived"}})}]}, self
            probe = SurveillanceConnector()
            probe.config = {**config, "acquisition": {"default_scan_ms": 1000}}
            probe.sink = _Quiet()
            try:
                task = asyncio.create_task(probe._udp(c))
                await asyncio.sleep(listen_s)
            except OSError as exc:
                return {"devices": [{"id": "receiver", "ok": False, "error": {"code": "CONN_REFUSED", "message": f"cannot listen: {exc}"}}]}, None
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                if probe.transport:
                    probe.transport.close()
            n = probe.stats["asterix_records"]
            cats = sorted({a.source for a in probe.aircraft.values() if a.source})
            if not n:
                return {"devices": [{"id": "receiver", "ok": False, "latency_ms": 0, "error": {
                    "code": "CONN_TIMEOUT", "message": f"no ASTERIX records on udp/{c.get('port', 8600)} in {listen_s} s"
                                                       + (f" (group {c['multicast_group']})" if c.get("multicast_group") else "")}}]}, None
            return {"devices": [{"id": "receiver", "ok": True, "latency_ms": 0, "info": {
                "records": n, "aircraft": len(probe.aircraft), "with_position": sum(1 for a in probe.aircraft.values() if "lat" in a.data),
                "sources": ", ".join(cats), "decode_errors": probe.stats["frames_lost"]}}]}, probe
        host, port = c["host"], c.get("port", DEFAULT_PORTS[c["input"]])
        try:
            r, w = await asyncio.wait_for(asyncio.open_connection(host, port), c.get("timeout_ms", 5000) / 1000)
        except (OSError, asyncio.TimeoutError) as exc:
            return {"devices": [{"id": "receiver", "ok": False, "latency_ms": round((time.monotonic() - t0) * 1000, 1),
                                 "error": {"code": "CONN_TIMEOUT" if isinstance(exc, asyncio.TimeoutError) else "CONN_REFUSED",
                                           "message": f"{host}:{port}: {getattr(exc, 'strerror', None) or exc or 'no answer'}"}}]}, None
        lat = round((time.monotonic() - t0) * 1000, 1)
        probe = SurveillanceConnector()
        probe.config = config
        probe.sink = _Quiet()
        end, buf, beast = time.monotonic() + listen_s, b"", FD.BeastParser()
        try:
            while time.monotonic() < end:
                try:
                    data = await asyncio.wait_for(r.read(65536), max(0.1, end - time.monotonic()))
                except asyncio.TimeoutError:
                    break
                if not data:
                    break
                if c["input"] == "beast":
                    for typ, _s, msg in beast.feed(data):
                        if typ != 0x31:
                            probe._modes(msg)
                else:
                    buf += data
                    *lines, buf = buf.split(b"\n")
                    for ln in lines:
                        s = ln.decode("ascii", "replace")
                        if c["input"] == "avr" and (m := FD.avr(s)):
                            probe._modes(m)
                        elif c["input"] == "sbs" and (rep := FD.sbs(s)):
                            probe._report(rep["icao"], None, rep, "sbs")
        finally:
            w.close()
        s = probe.stats
        n = s["messages"] or sum(a.messages for a in probe.aircraft.values())
        info = {"format": c["input"], "messages": n, "aircraft": len(probe.aircraft), "with_position": sum(1 for a in probe.aircraft.values() if "lat" in a.data)}
        if c["input"] != "sbs":
            info["crc_errors"] = s["bad_crc"]
        if n == 0:
            return {"devices": [{"id": "receiver", "ok": False, "latency_ms": lat, "info": info,
                                 "error": {"code": "PROTOCOL_ERROR", "message": f"connected, but no {c['input']} data arrived in {listen_s} s — check the port and format"}}]}, None
        return {"devices": [{"id": "receiver", "ok": True, "latency_ms": lat, "info": info}]}, probe

    async def read_now(self, args: dict) -> dict:
        out = []
        for tag in args.get("tag_ids", []):
            p = self.table.points.get(tag) if self.table else None
            if p is None:
                raise ConnectorError("POINT_NOT_FOUND", f"unknown tag {tag}")
            v, q, _, _ = self.value_of(p.address, p.data_type)
            out.append({"t": tag, "v": v, "q": q, "ts": now_iso()})
        for item in args.get("addresses", []):
            v, q, _, _ = self.value_of(item["address"], item["data_type"])
            out.append({"address": item["address"], "v": v, "q": q, "ts": now_iso()})
        return {"values": out}

    async def browse(self, args: dict) -> dict:
        path = args.get("path") or ""
        if not self.tasks and args.get("config"):                     # not running yet (a new source): listen a moment and list what was heard
            res, probe = await self._probe(args["config"], min(args["config"]["connection"].get("test_listen_s", 3), 3))
            d = res["devices"][0]
            if not d["ok"] or probe is None:
                raise ConnectorError(d["error"]["code"], d["error"]["message"])
            if probe is not self:
                return await probe.browse({k: v for k, v in args.items() if k != "config"})
        unit = {"altitude": "ft", "geo_altitude": "ft", "ground_speed": "kt", "track": "°", "heading": "°", "vertical_rate": "ft/min",
                "age": "s", "distance": "km", "lat": "°", "lon": "°"}
        num = {"lat", "lon", "altitude", "geo_altitude", "ground_speed", "track", "heading", "vertical_rate", "age", "distance", "messages"}
        if not path:
            items = [{"path": f"#summary-{k}", "name": f"Receiver: {k.replace('_', ' ')}", "kind": "variable", "has_children": False,
                      "data_type": "float" if k in ("messages_per_s", "max_range_km") else "int", "address": {"summary": k},
                      "info": {"sample": str(self.value_of({"summary": k}, "float")[0])}} for k in SUMMARY]
            now = time.monotonic()
            for a in sorted(self.aircraft.values(), key=lambda x: x.data.get("callsign") or x.key)[:args.get("max_items", 300)]:
                name = " · ".join(x for x in (a.data.get("callsign"), a.icao or a.track_number, f"{a.data['altitude']} ft" if a.data.get("altitude") is not None else None,
                                               a.data.get("squawk")) if x)
                items.append({"path": a.key, "name": name, "kind": "folder", "has_children": True,
                              "info": {"source": a.source, "age_s": round(now - a.seen, 1), "messages": a.messages}})
            return {"items": items, "note": "Aircraft come and go: follow one by its address (stays the same) or its callsign (changes per flight)."}
        a = self.aircraft.get(path)
        if a is None:
            raise ConnectorError("ADDR_INVALID", f"'{path}' is not in view any more")
        key = {"aircraft": a.icao} if a.icao else {"track": a.track_number}
        items = []
        for f in FIELDS:
            v = self.value_of({**key, "field": f}, "string")[0]
            if v is None and f not in ("lat", "lon", "altitude", "ground_speed", "track", "squawk", "callsign"):
                continue
            items.append({"path": f"{path}#{f}", "name": f.replace("_", " "), "kind": "variable", "has_children": False,
                          "data_type": "float" if f in num else "bool" if f == "on_ground" else "string",
                          "address": {**key, "field": f}, "info": {"sample": "—" if v is None else v, **({"unit": unit[f]} if f in unit else {})}})
        if a.data.get("callsign"):
            items.append({"path": f"{path}#by-callsign", "name": f"altitude, following callsign {a.data['callsign']}", "kind": "variable",
                          "has_children": False, "data_type": "float", "address": {"callsign": a.data["callsign"], "field": "altitude"},
                          "info": {"unit": "ft", "sample": str(a.data.get("altitude"))}})
        return {"items": items}

    async def diagnostics(self) -> dict:
        return {**self.stats, "aircraft": len(self.aircraft), "emergencies": dict(self.emerg)}


class _Quiet:
    def event(self, *a, **k):
        pass

    def device_state(self, *a, **k):
        pass

    def value(self, *a, **k):
        pass
