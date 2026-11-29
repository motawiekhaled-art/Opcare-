"""KNX IP connector (spec OSS-DAQ-CON-001 section 15.18), built on opcare_connector_sdk and Opcare's own KNXnet/IP
code (knxip.py, link.py): no third-party KNX library.

Reads KNX building installations — lighting, blinds, HVAC, room controllers, weather stations, energy meters and
presence detectors from ABB, Siemens, Schneider Electric, Gira, Jung, MDT, Theben, Hager and others — through a KNX
IP interface (tunnelling) or a KNX IP router (routing). Values arrive as group telegrams the devices send on their
own; group values that are needed at once are asked for with A_GroupValue_Read.

Read-only (spec 12 and 15.18): the only telegram built is A_GroupValue_Read. Nothing writes a group value, a
property, memory or an individual address; the bus is never configured.
"""
from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass, field

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso

from . import knxip as K
from .link import RoutingLink, TunnelLink

DEVICE = "bus"
NUMERIC = ("float", "int", "enum")


def to_type(v, data_type: str):
    """Decoded DPT value -> configured data type; TypeError when it cannot be represented."""
    if data_type == "string":
        if isinstance(v, bool):
            return "on" if v else "off"
        return str(v)
    if data_type == "bool":
        if isinstance(v, bool):
            return v
        if isinstance(v, int) and v in (0, 1):
            return bool(v)
        raise TypeError("not an on/off value")
    if isinstance(v, str):
        raise TypeError("a text value")
    if data_type in ("int", "enum"):
        if isinstance(v, float) and not v.is_integer():
            raise TypeError("not a whole number")
        return int(v)
    return float(v)


@dataclass
class Seen:
    payload: bytes
    small: bool
    source: int
    kind: str
    ts: str
    count: int = 1


@dataclass
class GroupPoints:
    ga: int
    points: list = field(default_factory=list)


class KnxConnector(Connector):
    type = "knx"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.link = None
        self.task: asyncio.Task | None = None
        self.groups: dict[int, list] = {}
        self.seen: dict[int, Seen] = {}
        self.waiters: dict[int, list[asyncio.Future]] = {}
        self.answered: set[int] = set()
        self.state = "connecting"
        self.lost = asyncio.Event()
        self.lost_reason = ""
        self.have: set[str] = set()                       # tags that received a value since start
        self.stats = {"values": 0, "type_errors": 0, "reads_unanswered": 0, "reconnects": 0}

    # ---------------------------------------------------------------- configuration
    def device_of(self, address: dict) -> str:
        return DEVICE

    def devices(self, config: dict) -> list[str]:
        return [DEVICE]

    async def validate(self, config: dict) -> list[str]:
        errs, seen = [], {}
        conn = config["connection"]
        if conn.get("mode", "tunnel") == "tunnel" and not conn.get("host"):
            errs.append("connection: 'host' is required for tunnelling (the KNX IP interface)")
        try:
            K.parse_individual(conn.get("individual_address", "15.15.250"))
        except K.KnxIpError as exc:
            errs.append(f"connection/individual_address: {exc}")
        for p in config["points"]:
            a = p["address"]
            try:
                ga = K.parse_group(a["group_address"])
                main, sub = K.dpt_parse(a["dpt"])
            except K.KnxIpError as exc:
                errs.append(f"{p['tag_id']}: {exc}")
                continue
            info = K.DPT_INFO.get(main)
            if info is None:
                errs.append(f"{p['tag_id']}: datapoint type {a['dpt']} is not supported")
                continue
            dt = p["data_type"]
            if info[1] == "string" and dt not in ("string",):
                errs.append(f"{p['tag_id']}: DPT {a['dpt']} ({info[2]}) is text: use data type 'string'")
            if main == 1 and dt not in ("bool", "int", "string"):
                errs.append(f"{p['tag_id']}: DPT {a['dpt']} is on/off: use 'bool', 'int' or 'string'")
            if a.get("source"):
                try:
                    K.parse_individual(a["source"])
                except K.KnxIpError as exc:
                    errs.append(f"{p['tag_id']}: {exc}")
            key = (ga, a["dpt"], dt, a.get("source"))
            if key in seen:
                errs.append(f"{p['tag_id']}: group address {a['group_address']} with the same DPT and type is already tag {seen[key]}")
            seen[key] = p["tag_id"]
        return errs

    def _blocked(self, request: str) -> None:
        if self.sink:
            self.sink.event("guard.blocked", "critical", f"Blocked KNX {request}", attrs={"request": request})

    def _make_link(self, config: dict, on_telegram, on_lost=None):
        conn = config["connection"]
        guard = ReadOnlyGuard("knx", ALLOW["knx"], on_block=self._blocked)
        rate = conn.get("reads_per_s", 5)
        if conn.get("mode", "tunnel") == "routing":
            return RoutingLink(guard, on_telegram, conn.get("multicast_group", K.MULTICAST), conn.get("port", K.PORT),
                               conn.get("interface", "0.0.0.0"), K.parse_individual(conn.get("individual_address", "15.15.250")),
                               on_lost, rate)
        return TunnelLink(guard, on_telegram, conn["host"], conn.get("port", K.PORT), conn.get("nat", True), on_lost, rate,
                          conn.get("heartbeat_s", 60), (config.get("acquisition") or {}).get("request_timeout_ms", 3000) / 1000)

    def _index(self) -> None:
        self.groups = {}
        for p in self.table.points.values():
            self.groups.setdefault(K.parse_group(p.address["group_address"]), []).append(p)

    # ---------------------------------------------------------------- lifecycle
    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        self._index()
        self.task = asyncio.create_task(self._run())

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        if config.get("connection") != self.config.get("connection"):
            return False
        old = set(self.groups)
        self.config, self.table = config, table
        self._index()
        if self.link and self.link.up:
            asyncio.create_task(self._read_groups([g for g in self.groups if g not in old and self._wants_read(g, "start")]))
        return True

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        if self.link:
            await self.link.close()
            self.link = None

    def _set_state(self, state: str, exc: ConnectorError | None = None) -> None:
        if state != self.state:
            self.state = state
            self.sink.device_state(DEVICE, state, exc)

    async def _run(self) -> None:
        delay = 1.0
        while True:
            self.lost.clear()
            link = self._make_link(self.config, self._on_telegram, self._on_lost)
            try:
                await link.open()
                self.link = link
                self._set_state("connected")
                delay = 1.0
                poll = asyncio.create_task(self._poll_loop())
                try:
                    await self._read_groups([g for g in self.groups if self._wants_read(g, "start")])
                    await self.lost.wait()
                finally:
                    poll.cancel()
                raise ConnectorError("CONN_CLOSED", self.lost_reason)
            except ConnectorError as exc:
                self._set_state("unreachable", exc)
                self.stats["reconnects"] += 1
            finally:
                await link.close()
                if self.link is link:
                    self.link = None
            await asyncio.sleep(delay * random.uniform(0.8, 1.2))
            delay = min(delay * 2, 60.0)

    def _on_lost(self, why: str) -> None:
        self.lost_reason = why
        self.lost.set()

    def _wants_read(self, ga: int, when: str) -> bool:
        modes = {p.address.get("read", "start") for p in self.groups.get(ga, [])}
        return "poll" in modes or (when == "start" and "start" in modes)

    async def _read_groups(self, gas: list[int]) -> None:
        """A_GroupValue_Read for each group; a group whose devices do not answer gets Uncertain / NO_RESPONSE."""
        timeout = (self.config.get("acquisition") or {}).get("request_timeout_ms", 3000) / 1000
        for ga in gas:
            self.answered.discard(ga)
            try:
                await self.link.group_read(ga)
            except ConnectorError:
                return
            asyncio.get_running_loop().call_later(timeout, self._check_answer, ga)

    def _check_answer(self, ga: int) -> None:
        if ga in self.answered or not self.link or not self.link.up:
            return
        self.stats["reads_unanswered"] += 1
        for p in self.groups.get(ga, []):
            if p.tag_id not in self.have:
                self.sink.value(p.tag_id, None, Q.BAD, flags=["NO_RESPONSE"])    # nothing answers reads of this group

    async def _poll_loop(self) -> None:
        scan = (self.config.get("acquisition") or {}).get("default_scan_ms", 60000) / 1000
        while True:
            await asyncio.sleep(scan)
            await self._read_groups([g for g in self.groups if self._wants_read(g, "poll")])

    # ---------------------------------------------------------------- telegrams
    def _on_telegram(self, t: K.Telegram) -> None:
        if t.apci not in (K.GROUP_WRITE, K.GROUP_RESPONSE):
            return
        ts = now_iso()
        s = self.seen.get(t.dest)
        if s:
            s.payload, s.small, s.source, s.kind, s.ts, s.count = t.payload, t.small, t.source, t.kind, ts, s.count + 1
        else:
            if len(self.seen) >= 10000:
                self.seen.pop(next(iter(self.seen)))
            self.seen[t.dest] = Seen(t.payload, t.small, t.source, t.kind, ts)
        for f in self.waiters.pop(t.dest, []):
            if not f.done():
                f.set_result(t)
        self.answered.add(t.dest)
        if not self.sink:
            return
        for p in self.groups.get(t.dest, []):
            a = p.address
            if a.get("source") and K.parse_individual(a["source"]) != t.source:
                continue
            v, q, flags = self._value(p, t)
            self.have.add(p.tag_id)
            self.stats["values"] += 1
            self.sink.value(p.tag_id, v, q, ts=ts, flags=flags)

    def _value(self, p, t: K.Telegram):
        try:
            v = to_type(K.decode(p.address["dpt"], t.payload, t.small), p.data_type)
            return v, Q.GOOD, []
        except K.KnxIpError as exc:
            self.stats["type_errors"] += 1
            flag = "INVALID" if "invalid" in str(exc) else "DPT_MISMATCH"
            return None, Q.BAD_CONFIG_ERROR if flag == "DPT_MISMATCH" else Q.BAD, [flag]
        except (TypeError, ValueError):
            self.stats["type_errors"] += 1
            return None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"]

    # ---------------------------------------------------------------- admin operations
    async def test_connection(self, config: dict) -> dict:
        conn = config["connection"]
        t0 = time.monotonic()
        heard: dict[int, int] = {}
        link = self._make_link(config, lambda t: heard.__setitem__(t.dest, heard.get(t.dest, 0) + 1))
        try:
            if conn.get("mode", "tunnel") == "routing":
                await link.open()
                await asyncio.sleep(min(10, (config.get("acquisition") or {}).get("request_timeout_ms", 3000) / 1000))
                info = {"mode": "routing", "multicast": f"{link.group}:{link.port}", "telegrams": sum(heard.values()),
                        "group_addresses": len(heard), "secure_frames": link.stats["secure_frames"]}
            else:
                try:
                    desc = await link.describe()
                except ConnectorError as exc:                # optional for us: CONNECT tells whether tunnelling works
                    desc = {"description": f"no answer ({exc.message})"}
                await link.open()
                info = {"mode": "tunnelling", **desc, "tunnel_address": K.individual_str(link.individual_address)
                        if link.individual_address is not None else None}
                if self.link and self.link.up and self.link is not link:
                    info["note"] = "the source's own tunnel is also connected"
            return {"devices": [{"id": DEVICE, "ok": True, "latency_ms": round((time.monotonic() - t0) * 1000, 1), "info": info}]}
        except ConnectorError as exc:
            return {"devices": [{"id": DEVICE, "ok": False, "latency_ms": round((time.monotonic() - t0) * 1000, 1), "error": exc.as_dict()}]}
        finally:
            await link.close()

    async def browse(self, args: dict) -> dict:
        """Group addresses heard on the bus with their last value and likely datapoint types. Uses the running
        source's tunnel when there is one; otherwise listens for listen_s (default 10) on a short tunnel."""
        cfg = args.get("config") or self.config
        if not cfg:
            raise ConnectorError("CFG_INVALID", "no configuration to browse")
        listen = min(int(args.get("listen_s", 10)), 60)
        seen = self.seen
        if not (self.link and self.link.up and cfg.get("connection") == self.config.get("connection")):
            seen = {}

            def note(t: K.Telegram):
                if t.apci in (K.GROUP_WRITE, K.GROUP_RESPONSE):
                    s = seen.get(t.dest)
                    seen[t.dest] = Seen(t.payload, t.small, t.source, t.kind, now_iso(), (s.count + 1) if s else 1)
            link = self._make_link(cfg, note)
            try:
                await link.open()
                t_end = time.monotonic() + listen
                while time.monotonic() < t_end:
                    await asyncio.sleep(0.2)
            finally:
                await link.close()
        elif not seen:
            t_end = time.monotonic() + listen
            while not self.seen and time.monotonic() < t_end:
                await asyncio.sleep(0.2)
        items = []
        for ga, s in sorted(seen.items()):
            guesses = K.guess(s.payload, s.small)
            dpt, sample = guesses[0] if guesses else ("", s.payload.hex())
            info = K.DPT_INFO.get(K.dpt_parse(dpt)[0]) if dpt else None
            items.append({"path": K.group_str(ga), "name": K.group_str(ga), "kind": "variable", "has_children": False,
                          "address": {"group_address": K.group_str(ga), "dpt": dpt or "5.010"},
                          "data_type": (info[1] if info else "int"),
                          "info": {"sample": str(sample), "raw": "6-bit " + str(s.payload[0]) if s.small else s.payload.hex(),
                                   "dpt_guesses": [f"{d} = {v}" for d, v in guesses], "source": K.individual_str(s.source),
                                   "description": f"from {K.individual_str(s.source)} · " + (" · ".join(f"{d} = {v}" for d, v in guesses[:3]) or "unknown length"),
                                   "telegram": s.kind, "count": s.count, "ts": s.ts,
                                   **({"unit": K.UNITS[dpt]} if dpt in K.UNITS else {})}})
        return {"items": items[: min(int(args.get("max_items", 2000)), 5000)]}

    async def read_now(self, args: dict) -> dict:
        wanted = []
        for t in args.get("tag_ids") or []:
            p = self.table.points.get(t) if self.table else None
            if p is None:
                raise ConnectorError("POINT_NOT_FOUND", f"no point {t}")
            wanted.append((t, p.address, p.data_type))
        for a in args.get("addresses") or []:
            wanted.append((None, a["address"], a.get("data_type", "float")))
        if len(wanted) > 50:
            raise ConnectorError("CFG_INVALID", "read_now takes at most 50 points")
        timeout = (self.config.get("acquisition") or {}).get("request_timeout_ms", 3000) / 1000
        out = []
        for tag, a, dt in wanted:
            entry: dict = {}
            if not (self.link and self.link.up):
                entry.update(v=None, q=Q.BAD_COMM_FAILURE)
            else:
                ga = K.parse_group(a["group_address"])
                fut = asyncio.get_running_loop().create_future()
                self.waiters.setdefault(ga, []).append(fut)
                try:
                    await self.link.group_read(ga)
                    t = await asyncio.wait_for(fut, timeout)
                    p = type("P", (), {"address": a, "data_type": dt})
                    v, q, flags = self._value(p, t)
                    entry.update(v=v, q=q)
                except asyncio.TimeoutError:
                    entry.update(v=None, q=Q.UNCERTAIN)                 # no device answers reads of this group
                except ConnectorError:
                    entry.update(v=None, q=Q.BAD_COMM_FAILURE)
            entry["ts"] = now_iso()
            entry.update({"t": tag} if tag else {"address": a})
            out.append(entry)
        return {"values": out}

    async def diagnostics(self) -> dict:
        link = self.link
        return {**self.stats, "mode": link.kind if link else None, "connected": bool(link and link.up),
                "individual_address": K.individual_str(link.individual_address) if link and link.individual_address is not None else None,
                "link": link.stats if link else {}, "group_addresses_heard": len(self.seen), "group_addresses_configured": len(self.groups)}
