"""Shared base for connectors that read PLC memory areas by address (S7 data blocks and M/I/Q, MELSEC devices,
Omron FINS areas): read planning, the per-device scan loop, quality and the admin operations.

A protocol connector supplies:
  parse_address(address, data_type) -> Item   what to read (area, first unit, number of units), or AreaError
  make_client(device_conf, config)            an object with open(), close(), is_open, read(ranges), identity(),
                                              stats (dict) and last_ms; read() returns, per range, bytes or AreaError
  extract(item, data, offset)                 the value of one item from a range's bytes (offset in area units)
  max_units(area)                             the most units one range may cover (a client's own max_units(area),
                                              e.g. from the negotiated PDU, is used instead when it has one)

Planning merges items of one area into ranges when the gap between them is at most `gap_units` and the range stays
within max_units; a range the device refuses is read again item by item, so one bad address cannot hide the good
values next to it. Items with `special` set (e.g. the CPU's run mode) go to read_special() instead.
"""
from __future__ import annotations

import abc
import asyncio
import random
import time
from dataclasses import dataclass, field
from typing import Any, Hashable

from .connector import Connector
from .core import ConnectorError, PointTable, Q, now_iso


class AreaError(Exception):
    """A read the device refused for this address (quality 4 with `flag`) — not a lost connection."""

    def __init__(self, flag: str, message: str):
        super().__init__(message)
        self.flag = flag


@dataclass(frozen=True)
class Item:
    area: Hashable                  # what one request can address, e.g. ("DB", 1) or "D"
    start: int                      # first unit (byte, word or bit, as the protocol counts)
    count: int                      # units
    kind: str = ""                  # protocol's own decoding hint (type name)
    bit: int | None = None          # a bit inside the value
    extra: tuple = ()               # anything else the protocol needs to decode (e.g. string length)
    special: str | None = None      # not memory: read_special() reads it (CPU state …)


@dataclass
class Range:
    area: Hashable
    start: int
    count: int
    members: list = field(default_factory=list)       # indexes of the items it covers


def plan(items: list[Item], max_units, gap: int) -> list[Range]:
    """Merge items of the same area into as few ranges as the limits allow."""
    by_area: dict = {}
    for k, it in enumerate(items):
        if it.special is None:
            by_area.setdefault(it.area, []).append(k)
    out: list[Range] = []
    for area, ks in by_area.items():
        limit = max_units(area)
        ks.sort(key=lambda k: (items[k].start, -items[k].count))
        cur: Range | None = None
        for k in ks:
            it = items[k]
            end = it.start + it.count
            if cur and it.start <= cur.start + cur.count + gap and max(end, cur.start + cur.count) - cur.start <= limit:
                cur.count = max(end, cur.start + cur.count) - cur.start
                cur.members.append(k)
            else:
                cur = Range(area, it.start, it.count, [k])
                out.append(cur)
    return out


def to_type(v, data_type: str):
    """Protocol value -> the point's data type (TypeError when it does not fit)."""
    if data_type == "string":
        return v if isinstance(v, str) else str(v)
    if data_type == "bool":
        if isinstance(v, bool):
            return v
        if isinstance(v, (int, float)) and v in (0, 1):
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
class Dev:
    id: str
    conf: dict
    client: Any
    state: str = "connecting"
    tasks: list = field(default_factory=list)
    wake: asyncio.Event = field(default_factory=asyncio.Event)


class AreaConnector(Connector, abc.ABC):
    capabilities = {"browse": True, "read_now": True}
    gap_units = 16                  # merge across gaps up to this many units
    label = "PLC"                   # used in messages

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.devs: dict[str, Dev] = {}
        self.stats = {"scans": 0, "values": 0, "requests_split": 0, "refused": 0, "type_errors": 0}

    # ---------------------------------------------------------------- protocol hooks
    @abc.abstractmethod
    def parse_address(self, address: dict, data_type: str) -> Item: ...

    @abc.abstractmethod
    def make_client(self, device_conf: dict, config: dict): ...

    @abc.abstractmethod
    def extract(self, item: Item, data: bytes, offset: int) -> Any: ...

    @abc.abstractmethod
    def max_units(self, area) -> int: ...

    async def read_special(self, client, item: Item) -> Any:
        raise AreaError("NOT_SUPPORTED", f"{item.special} is not available")

    def check_point(self, p: dict, item: Item) -> str | None:
        """Extra per-point check (e.g. a text area needs data type 'string'); return an error text or None."""
        return None

    # ---------------------------------------------------------------- configuration
    def device_of(self, address: dict) -> str:
        return address["device"]

    def devices(self, config: dict) -> list[str]:
        return [d["id"] for d in config["connection"]["devices"]]

    async def validate(self, config: dict) -> list[str]:
        errs, ids, seen = [], set(), {}
        for d in config["connection"]["devices"]:
            if d["id"] in ids:
                errs.append(f"connection/devices: device id '{d['id']}' is used twice")
            ids.add(d["id"])
        for p in config["points"]:
            a, tag = p["address"], p["tag_id"]
            if a["device"] not in ids:
                errs.append(f"{tag}: unknown device '{a['device']}'")
                continue
            try:
                item = self.parse_address(a, p["data_type"])
            except AreaError as exc:
                errs.append(f"{tag}: {exc}")
                continue
            more = self.check_point(p, item)
            if more:
                errs.append(f"{tag}: {more}")
            key = (a["device"], item, p["data_type"])
            if key in seen:
                errs.append(f"{tag}: the same address and data type is already tag {seen[key]}")
            seen[key] = tag
        return errs

    # ---------------------------------------------------------------- reading
    async def read_items(self, client, items: list[tuple[dict, str]]) -> list[tuple]:
        """(address, data_type) pairs -> (value, quality, flags) each. ConnectorError when the device is lost."""
        out: list = [None] * len(items)
        parsed: list[Item | None] = []
        for k, (a, dt) in enumerate(items):
            try:
                parsed.append(self.parse_address(a, dt))
            except AreaError as exc:
                parsed.append(None)
                out[k] = (None, Q.BAD_CONFIG_ERROR, [exc.flag])
        live = [k for k, it in enumerate(parsed) if it is not None]
        for k in live:
            if parsed[k].special:
                try:
                    out[k] = self._typed(await self.read_special(client, parsed[k]), items[k][1])
                except AreaError as exc:
                    out[k] = (None, Q.BAD_CONFIG_ERROR, [exc.flag])
        mem = [k for k in live if not parsed[k].special]
        sub = [parsed[k] for k in mem]
        limit = getattr(client, "max_units", None) or self.max_units      # a client that knows its negotiated frame size wins
        ranges = plan(sub, limit, self.gap_units)
        todo = ranges
        while todo:
            results = await client.read(todo)
            again: list[Range] = []
            for rng, res in zip(todo, results):
                if isinstance(res, AreaError):
                    if len(rng.members) > 1:                      # one bad address in a merged range: ask one by one
                        self.stats["requests_split"] += 1
                        again += [Range(rng.area, sub[m].start, sub[m].count, [m]) for m in rng.members]
                        continue
                    self.stats["refused"] += 1
                    for m in rng.members:
                        out[mem[m]] = (None, Q.BAD_CONFIG_ERROR, [res.flag])
                    continue
                for m in rng.members:
                    it = sub[m]
                    try:
                        out[mem[m]] = self._typed(self.extract(it, res, it.start - rng.start), items[mem[m]][1])
                    except AreaError as exc:
                        out[mem[m]] = (None, Q.BAD_CONFIG_ERROR, [exc.flag])
            todo = again
        return out

    def _typed(self, v, data_type: str) -> tuple:
        if v is None:
            return None, Q.BAD, ["INVALID"]
        try:
            return to_type(v, data_type), Q.GOOD, []
        except (TypeError, ValueError):
            self.stats["type_errors"] += 1
            return None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"]

    # ---------------------------------------------------------------- lifecycle
    async def _with_client(self, dev_conf: dict, config: dict, fn):
        dev = self.devs.get(dev_conf["id"])
        if dev and dev.conf == dev_conf and dev.client.is_open:
            return await fn(dev.client)
        c = self.make_client(dev_conf, config)
        try:
            await c.open()
            return await fn(c)
        finally:
            await c.close()

    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        for d in config["connection"]["devices"]:
            dev = Dev(d["id"], d, self.make_client(d, config))
            self.devs[dev.id] = dev
            dev.tasks.append(asyncio.create_task(self._run_device(dev)))

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        if config.get("connection") != self.config.get("connection") or (config.get("acquisition") or {}) != (self.config.get("acquisition") or {}):
            return False
        self.config, self.table = config, table
        for dev in self.devs.values():
            dev.wake.set()
        return True

    async def stop(self) -> None:
        tasks = [t for d in self.devs.values() for t in d.tasks]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for d in self.devs.values():
            await d.client.close()

    def _set_state(self, dev: Dev, state: str, exc: ConnectorError | None = None) -> None:
        if state != dev.state:
            dev.state = state
            self.sink.device_state(dev.id, state, exc)

    async def _run_device(self, dev: Dev) -> None:
        delay = 1.0
        default = (self.config.get("acquisition") or {}).get("default_scan_ms", 1000)
        due: dict[int, float] = {}
        while True:
            points = [p for p in self.table.points.values() if p.address["device"] == dev.id]
            groups: dict[int, list] = {}
            for p in points:
                groups.setdefault(p.scan_ms or default, []).append(p)
            now = time.monotonic()
            todo = [p for ms, ps in groups.items() if now >= due.get(ms, 0) for p in ps]
            try:
                if not dev.client.is_open:
                    await dev.client.open()
                if todo:
                    started = time.monotonic()
                    self.stats["scans"] += 1
                    ts = now_iso()
                    for p, (v, q, flags) in zip(todo, await self.read_items(dev.client, [(p.address, p.data_type) for p in todo])):
                        self.stats["values"] += 1
                        self.sink.value(p.tag_id, v, q, ts=ts, flags=flags)
                    shortest = min(groups)
                    if (time.monotonic() - started) * 1000 > shortest:
                        self.sink.scan_overrun(shortest)
                elif not points:
                    await dev.client.identity()               # nothing configured: still check the device answers
                self._set_state(dev, "connected")
                delay = 1.0
                for ms in groups:
                    if now >= due.get(ms, 0):
                        due[ms] = now + ms / 1000
                wait = max(0.01, min((due.get(ms, now) for ms in groups), default=now + default / 1000) - time.monotonic())
                dev.wake.clear()
                try:
                    await asyncio.wait_for(dev.wake.wait(), wait)
                    due.clear()
                except asyncio.TimeoutError:
                    pass
                continue
            except ConnectorError as exc:
                self._set_state(dev, "unreachable", exc)
                await dev.client.close()
            await asyncio.sleep(delay * random.uniform(0.8, 1.2))
            delay = min(delay * 2, 60.0)

    # ---------------------------------------------------------------- admin
    async def test_connection(self, config: dict) -> dict:
        out = []
        for d in config["connection"]["devices"]:
            t0 = time.monotonic()
            entry: dict = {"id": d["id"]}
            try:
                entry.update(ok=True, info=await self._with_client(d, config, lambda c: c.identity()))
            except ConnectorError as exc:
                entry.update(ok=False, error=exc.as_dict())
            entry["latency_ms"] = round((time.monotonic() - t0) * 1000, 1)
            out.append(entry)
        return {"devices": out}

    async def read_now(self, args: dict) -> dict:
        wanted = []
        for t in args.get("tag_ids") or []:
            p = self.table.points.get(t) if self.table else None
            if p is None:
                raise ConnectorError("POINT_NOT_FOUND", f"no point {t}")
            wanted.append((t, p.address, p.data_type))
        for a in args.get("addresses") or []:
            wanted.append((None, a["address"], a.get("data_type", "float")))
        if len(wanted) > 200:
            raise ConnectorError("CFG_INVALID", "read_now takes at most 200 points")
        by_dev: dict[str, list] = {}
        for k, (_t, a, _dt) in enumerate(wanted):
            by_dev.setdefault(a.get("device"), []).append(k)
        out: list = [None] * len(wanted)
        for dev_id, ks in by_dev.items():
            dev = self.devs.get(dev_id)
            if dev is None:
                for k in ks:
                    out[k] = (None, Q.BAD_CONFIG_ERROR, ["NO_DEVICE"])
                continue
            try:
                res = await self.read_items(dev.client, [(wanted[k][1], wanted[k][2]) for k in ks])
            except ConnectorError:
                res = [(None, Q.BAD_COMM_FAILURE, [])] * len(ks)
            for k, r in zip(ks, res):
                out[k] = r
        return {"values": [{"v": v, "q": q, "ts": now_iso(), **({"f": f} if f else {}), **({"t": t} if t else {"address": a})}
                           for (t, a, _), (v, q, f) in zip(wanted, out)]}

    async def probe(self, client, dev_id: str, candidates: list[tuple[str, dict, str, str]]) -> list[dict]:
        """Browse helper: (name, address, data_type, description) -> variable items with a sample, for the ones the
        device answers."""
        res = await self.read_items(client, [(a, dt) for _, a, dt, _ in candidates])
        items = []
        for (name, a, dt, desc), (v, q, _f) in zip(candidates, res):
            if q != Q.GOOD:
                continue
            items.append({"path": f"{dev_id}/{name}", "name": name, "kind": "variable", "has_children": False, "address": a,
                          "data_type": dt, "info": {"sample": str(v), **({"description": desc} if desc else {})}})
        return items

    async def diagnostics(self) -> dict:
        return {**self.stats, "devices": {d.id: {"state": d.state, "host": d.conf.get("host"), "last_ms": d.client.last_ms, **d.client.stats}
                                          for d in self.devs.values()}}
