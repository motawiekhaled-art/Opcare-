"""AIS connector (spec OSS-DAQ-CON-001 section 15.39), built on opcare_connector_sdk and Opcare's own AIS code (ais.py).

Receives AIS (ITU-R M.1371) from a receiver or transponder that outputs NMEA 0183 !AIVDM / !AIVDO sentences: by
connecting to its TCP port (or an AIS data service), by listening for its UDP datagrams, or on a serial line.
Configured vessels (by MMSI) are devices: their position, speed, course, heading, navigational status and their
static and voyage data become values, time-stamped at reception; a vessel not heard for its silence limit is
unreachable. A "receiver" device reports the feed itself (vessels in range, messages per minute). Every vessel heard
is listed in browse, so it can be added.

Read-only (spec 12 and 15.39): it only receives; nothing is ever sent to the receiver or transmitted.
"""
from __future__ import annotations

import asyncio
import random
import time

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso
from opcare_connector_sdk.lines import open_stream

from . import ais as A

RECEIVER_FIELDS = {"vessels": ("Vessels heard in the last 10 minutes", ""), "messages_per_min": ("Messages per minute", "/min"),
                   "bad_sentences": ("Sentences with a wrong checksum", "")}


def to_type(v, data_type: str):
    if v is None:
        raise TypeError
    if data_type == "string":
        return str(v)
    if data_type == "bool":
        if isinstance(v, bool) or v in (0, 1):
            return bool(v)
        raise TypeError
    if isinstance(v, str):
        raise TypeError
    if data_type in ("int", "enum"):
        if isinstance(v, float) and not v.is_integer():
            raise TypeError
        return int(v)
    return float(v)


class Feed:
    """Lines from a TCP connection or a serial port, or datagrams from allowed UDP senders."""

    def __init__(self, conn: dict, guard: ReadOnlyGuard):
        self.conn, self.guard = conn, guard
        self.stream = None
        self.udp = None
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=20000)
        self.buf = b""
        self.rejected: dict[str, int] = {}
        self.peer = None

    async def open(self) -> None:
        c = self.conn
        mode = c.get("mode", "client")
        self.guard.check("CONNECT")
        if mode == "udp":
            feed = self

            class Proto(asyncio.DatagramProtocol):
                def datagram_received(self, data, addr):
                    if addr[0] not in (c.get("allowed_senders") or []):         # spec 2 rule 4
                        feed.rejected[addr[0]] = feed.rejected.get(addr[0], 0) + 1
                        return
                    feed.peer = addr[0]
                    for ln in data.replace(b"\r", b"\n").split(b"\n"):
                        if ln.strip():
                            try:
                                feed.queue.put_nowait(ln)
                            except asyncio.QueueFull:
                                pass
            try:
                self.udp, _ = await asyncio.get_running_loop().create_datagram_endpoint(Proto, local_addr=(c.get("bind_address", "0.0.0.0"), c["bind_port"]))
            except OSError as exc:
                raise ConnectorError("CONN_REFUSED", f"cannot listen on UDP {c['bind_port']}: {exc.strerror or exc}") from None
            return
        if mode == "serial":
            self.stream = await open_stream({"transport": "serial", "serial": {"baud": 38400, **c["serial"]}}, 10)
        else:
            self.stream = await open_stream({"transport": "tcp", "host": c["host"], "port": c["port"]}, 10)
        self.peer = c.get("host")

    async def line(self) -> bytes:
        if self.udp:
            return await self.queue.get()
        while b"\n" not in self.buf:
            self.guard.check("RECEIVE")
            data = await self.stream.read(4096)
            if not data:
                raise ConnectorError("CONN_CLOSED", "the AIS feed closed the connection")
            self.buf += data.replace(b"\r", b"\n")
        ln, self.buf = self.buf.split(b"\n", 1)
        return ln

    async def close(self) -> None:
        if self.stream:
            await self.stream.close()
        if self.udp:
            self.udp.close()


class Vessels:
    def __init__(self):
        self.data: dict[int, dict] = {}            # mmsi -> merged fields, with times
        self.seen: dict[int, float] = {}
        self.times: list[float] = []

    def add(self, r: A.Report) -> None:
        now = time.time()
        d = self.data.setdefault(r.mmsi, {})
        for k, v in r.fields.items():
            d[k] = (v, now)
        self.seen[r.mmsi] = now
        self.times.append(now)
        if len(self.times) > 5000:
            self.times = self.times[-5000:]
        if len(self.data) > 5000:
            oldest = min(self.seen, key=self.seen.get)
            self.data.pop(oldest, None)
            self.seen.pop(oldest, None)

    def summary(self, mmsi: int) -> dict:
        d = self.data.get(mmsi, {})
        return {k: d[k][0] for k in ("name", "class", "ship_type", "nav_status", "latitude", "longitude", "sog", "destination", "callsign") if k in d}


class AisConnector(Connector):
    type = "ais"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.tasks: list[asyncio.Task] = []
        self.feed: Feed | None = None
        self.asm = A.SentenceAssembler()
        self.vessels = Vessels()
        self.states: dict[str, str] = {}
        self.by_mmsi: dict[int, dict] = {}
        self.last_rx = 0.0
        self.stats = {"reconnects": 0}

    def devices(self, config: dict) -> list[str]:
        return [d["id"] for d in config["connection"]["devices"]]

    def device_of(self, address: dict) -> str:
        return address["device"]

    async def validate(self, config: dict) -> list[str]:
        errs, seen = [], {}
        c = config["connection"]
        mode = c.get("mode", "client")
        if mode == "client" and not (c.get("host") and c.get("port")):
            errs.append("connecting to the receiver needs host and port")
        if mode == "udp" and not (c.get("bind_port") and c.get("allowed_senders")):
            errs.append("listening for UDP needs bind_port and allowed_senders (the receiver's IP addresses)")
        if mode == "serial" and not (c.get("serial") or {}).get("device"):
            errs.append("a serial receiver needs its serial port")
        devs = {d["id"]: d for d in c["devices"]}
        for d in c["devices"]:
            if d.get("kind", "vessel") == "vessel":
                if d.get("mmsi") is None:
                    errs.append(f"{d['id']}: a vessel needs its MMSI")
                elif d["mmsi"] in seen:
                    errs.append(f"{d['id']}: MMSI {d['mmsi']} is also {seen[d['mmsi']]}")
                else:
                    seen[d["mmsi"]] = d["id"]
        for p in config["points"]:
            a, t = p["address"], p["tag_id"]
            d = devs.get(a["device"])
            if d is None:
                errs.append(f"{t}: unknown device '{a['device']}'")
                continue
            names = RECEIVER_FIELDS if d.get("kind") == "receiver" else A.FIELDS
            if a["field"] not in names:
                errs.append(f"{t}: '{a['field']}' is not a {'receiver' if d.get('kind') == 'receiver' else 'vessel'} field ({', '.join(names)})")
            elif d.get("kind") != "receiver" and a["field"] in ("name", "callsign", "ship_type", "destination", "eta", "nav_status", "class", "aid_type", "utc") \
                    and p["data_type"] not in ("string",):
                errs.append(f"{t}: '{a['field']}' is text; use data_type string")
        return errs

    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        self.by_mmsi = {d["mmsi"]: d for d in config["connection"]["devices"] if d.get("kind", "vessel") == "vessel"}
        self.tasks = [asyncio.create_task(self._run()), asyncio.create_task(self._watchdog())]

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        if config["connection"] != self.config.get("connection"):
            return False
        self.config, self.table = config, table
        return True

    async def stop(self) -> None:
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.tasks = []

    def _guard(self) -> ReadOnlyGuard:
        return ReadOnlyGuard("ais", ALLOW["ais"], on_block=lambda r: self.sink and self.sink.event("guard.blocked", "critical", f"Blocked AIS {r}", attrs={"request": r}))

    def _state(self, dev: str, state: str, exc=None) -> None:
        if self.states.get(dev) != state:
            self.states[dev] = state
            self.sink.device_state(dev, state, exc)

    async def _run(self) -> None:
        delay = 1.0
        while True:
            feed = None
            try:
                feed = self.feed = Feed(self.config["connection"], self._guard())
                await feed.open()
                delay = 1.0
                while True:
                    ln = await feed.line()
                    r = self.asm.feed(ln.decode("ascii", "replace"))
                    self.last_rx = time.monotonic()
                    for d in self.config["connection"]["devices"]:
                        if d.get("kind") == "receiver" and self.states.get(d["id"]) != "connected":
                            self._state(d["id"], "connected")
                    if r is not None:
                        self.handle(r)
            except ConnectorError as exc:
                self.stats["reconnects"] += 1
                for d in self.config["connection"]["devices"]:
                    if d.get("kind") == "receiver":
                        self._state(d["id"], "unreachable", exc)
            finally:
                if feed:
                    await feed.close()
                self.feed = None
            await asyncio.sleep(delay * random.uniform(0.8, 1.2))
            delay = min(delay * 2, 60.0)

    def handle(self, r: A.Report) -> None:
        self.vessels.add(r)
        d = self.by_mmsi.get(r.mmsi)
        if d is None:
            return
        dev = d["id"]
        if self.states.get(dev) != "connected":
            self._state(dev, "connected")
            self.sink.event("ais.vessel_heard", "info", f"{dev}: vessel {r.mmsi} {r.fields.get('name', '')} heard".strip(), device=dev,
                            attrs={"mmsi": r.mmsi, **{k: v for k, v in r.fields.items() if k in ("latitude", "longitude")}})
        self.sink.device_ok(dev)
        ts = now_iso()
        for p in self.table.by_device(dev):
            if p.enabled and p.address["field"] in r.fields:
                self._value(p, r.fields[p.address["field"]], ts)

    def _value(self, p, v, ts: str) -> None:
        try:
            self.sink.value(p.tag_id, to_type(v, p.data_type), Q.GOOD, ts=ts)
        except (TypeError, ValueError):
            self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, ts=ts, flags=["TYPE_MISMATCH"])

    def receiver_values(self) -> dict:
        now = time.time()
        return {"vessels": sum(1 for t in self.vessels.seen.values() if now - t < 600),
                "messages_per_min": sum(1 for t in self.vessels.times if now - t < 60), "bad_sentences": self.asm.stats["bad_checksum"]}

    async def _watchdog(self) -> None:
        started = time.monotonic()
        while True:
            await asyncio.sleep(1)
            now = time.monotonic()
            for d in self.config["connection"]["devices"]:
                if d.get("kind") == "receiver":
                    limit = d.get("silence_s", 60)
                    if self.feed and self.states.get(d["id"]) == "connected" and now - self.last_rx > limit:
                        self._state(d["id"], "unreachable", ConnectorError("TIMEOUT", f"no AIS sentence for {limit} s"))
                    if self.states.get(d["id"]) == "connected":
                        ts = now_iso()
                        vals = self.receiver_values()
                        for p in self.table.by_device(d["id"]):
                            if p.enabled:
                                self._value(p, vals.get(p.address["field"]), ts)
                    continue
                limit = d.get("silence_s", 600)
                seen = self.vessels.seen.get(d.get("mmsi"))
                age = time.time() - seen if seen else now - started
                if age > limit and self.states.get(d["id"]) != "unreachable":
                    self._state(d["id"], "unreachable", ConnectorError("TIMEOUT", f"vessel {d.get('mmsi')} not heard for {limit} s (out of range or AIS off)"))

    # ---------------------------------------------------------------- admin
    async def _listen(self, config: dict, seconds: float) -> tuple[Vessels, A.SentenceAssembler, Feed]:
        feed = Feed(config["connection"], self._guard())
        await feed.open()
        vessels, asm = Vessels(), A.SentenceAssembler()
        end = time.monotonic() + seconds
        try:
            while time.monotonic() < end:
                try:
                    ln = await asyncio.wait_for(feed.line(), max(0.05, end - time.monotonic()))
                except asyncio.TimeoutError:
                    break
                r = asm.feed(ln.decode("ascii", "replace"))
                if r:
                    vessels.add(r)
        finally:
            await feed.close()
        return vessels, asm, feed

    async def test_connection(self, config: dict) -> dict:
        t0 = time.monotonic()
        secs = config["connection"].get("test_listen_s", 10)
        try:
            vessels, asm, feed = await self._listen(config, secs)
        except ConnectorError as exc:
            return {"devices": [{"id": d["id"], "ok": False, "error": exc.as_dict(), "latency_ms": round((time.monotonic() - t0) * 1000, 1)}
                                for d in config["connection"]["devices"]]}
        out = []
        for d in config["connection"]["devices"]:
            e = {"id": d["id"], "latency_ms": round((time.monotonic() - t0) * 1000, 1)}
            if d.get("kind") == "receiver":
                if not asm.stats["sentences"]:
                    e.update(ok=False, error={"code": "TIMEOUT", "message": f"no AIS sentence in {secs} s"
                                              + (f" (datagrams refused from {', '.join(feed.rejected)})" if feed.rejected else "")})
                else:
                    e.update(ok=True, info={"sentences": asm.stats["sentences"], "messages": asm.stats["messages"], "vessels": len(vessels.data),
                                            "bad_checksum": asm.stats["bad_checksum"], **({"peer": feed.peer} if feed.peer else {})})
            elif d.get("mmsi") in vessels.data:
                e.update(ok=True, info={"mmsi": d["mmsi"], **vessels.summary(d["mmsi"])})
            else:
                e.update(ok=False, error={"code": "TIMEOUT", "message": f"vessel {d.get('mmsi')} not heard in {secs} s ({len(vessels.data)} other vessel(s) heard)"})
            out.append(e)
        return {"devices": out}

    async def browse(self, args: dict) -> dict:
        """"" -> configured devices and vessels heard (with a device_entry); "<device>" -> its fields with samples."""
        cfg = args.get("config") or self.config
        path = args.get("path") or ""
        devs = {d["id"]: d for d in cfg["connection"]["devices"]}
        live = self.tasks and cfg is self.config
        vessels = self.vessels if live else (await self._listen(cfg, args.get("listen_s", 10)))[0]
        if not path:
            items = []
            for d in devs.values():
                info = vessels.summary(d["mmsi"]) if d.get("kind", "vessel") == "vessel" else {}
                items.append({"path": d["id"], "name": d.get("name") or d["id"], "kind": "folder", "has_children": True,
                              "info": {"kind": d.get("kind", "vessel"), **({"mmsi": d["mmsi"]} if d.get("mmsi") else {}), **info,
                                       **({"heard": d["mmsi"] in vessels.data} if d.get("mmsi") else {})}})
            known = {d.get("mmsi") for d in devs.values()}
            for mmsi in sorted(vessels.data, key=lambda m: -vessels.seen[m]):
                if mmsi in known:
                    continue
                s = vessels.summary(mmsi)
                items.append({"path": f"heard:{mmsi}", "name": f"{s.get('name') or 'unnamed'} · MMSI {mmsi}", "kind": "folder", "has_children": False,
                              "info": {"found": True, **s},
                              "device_entry": {"id": f"mmsi-{mmsi}", "name": s.get("name") or f"MMSI {mmsi}", "kind": "vessel", "mmsi": mmsi}})
            return {"items": items[:500]}
        d = devs.get(path)
        if d is None:
            raise ConnectorError("ADDR_INVALID", f"unknown device '{path}'")
        if d.get("kind") == "receiver":
            vals = self.receiver_values() if live else {"vessels": len(vessels.data), "messages_per_min": None, "bad_sentences": None}
            return {"items": [{"path": f"{path}/{k}", "name": n, "kind": "variable", "has_children": False, "data_type": "int",
                               "address": {"device": path, "field": k}, "info": {**({"unit": u} if u else {}), **({"sample": vals[k]} if vals.get(k) is not None else {})}}
                              for k, (n, u) in RECEIVER_FIELDS.items()]}
        got = vessels.data.get(d.get("mmsi"), {})
        items = []
        for k, (n, u) in A.FIELDS.items():
            text = k in ("name", "callsign", "ship_type", "destination", "eta", "nav_status", "class", "aid_type", "utc")
            items.append({"path": f"{path}/{k}", "name": n, "kind": "variable", "has_children": False,
                          "data_type": "string" if text else "bool" if k == "off_position" else "int" if k in ("imo", "heading") else "float",
                          "address": {"device": path, "field": k}, "info": {**({"unit": u} if u else {}), **({"sample": got[k][0]} if k in got else {})}})
        return {"items": [i for i in items if "sample" in i["info"]] + [i for i in items if "sample" not in i["info"]]}

    async def read_now(self, args: dict) -> dict:
        wanted = [(t, self.table.points[t].address, self.table.points[t].data_type) for t in args.get("tag_ids") or [] if self.table and t in self.table.points]
        wanted += [(None, a["address"], a.get("data_type", "float")) for a in args.get("addresses") or []]
        out = []
        for t, a, dtp in wanted:
            d = next((x for x in self.config["connection"]["devices"] if x["id"] == a["device"]), {})
            if d.get("kind") == "receiver":
                v = self.receiver_values().get(a["field"])
            else:
                got = self.vessels.data.get(d.get("mmsi"), {}).get(a["field"])
                v = got[0] if got else None
            try:
                rec = {"v": to_type(v, dtp), "q": Q.GOOD} if v is not None else {"v": None, "q": Q.BAD_COMM_FAILURE, "f": ["NOT_HEARD"]}
            except (TypeError, ValueError):
                rec = {"v": None, "q": Q.BAD_CONFIG_ERROR, "f": ["TYPE_MISMATCH"]}
            out.append({**rec, "ts": now_iso(), **({"t": t} if t else {"address": a})})
        return {"values": out}

    async def diagnostics(self) -> dict:
        return {**self.stats, **self.asm.stats, "vessels": len(self.vessels.data),
                **({"rejected_senders": dict(self.feed.rejected)} if self.feed and self.feed.rejected else {})}
