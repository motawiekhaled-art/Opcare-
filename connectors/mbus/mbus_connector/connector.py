"""Wired M-Bus connector (spec OSS-DAQ-CON-001 section 15.30), built on opcare_connector_sdk and Opcare's own M-Bus
code (link.py, opcare_connector_sdk/mbus.py).

Reads heat, water, gas and electricity meters on a wired M-Bus segment through a level converter on a serial port
or a transparent M-Bus-to-Ethernet gateway: by primary address (1..250) or secondary address (meter number),
several telegrams per meter, records chosen by meaning (quantity, storage, tariff) and scaled to kWh, m³, °C.

Read-only (spec 12 and 15.30): SND_NKE, REQ_UD2 and secondary selection only; no application reset, data write,
baud rate or address change.
"""
from __future__ import annotations

import asyncio
import random
import time

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso
from opcare_connector_sdk import mbus as M
from opcare_connector_sdk.lines import bus_lock, line_key, open_stream

from .link import SELECTED, Collision, Master, selection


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


def convert(records: list[M.Record], a: dict, data_type: str):
    r = M.find_record(records, a)
    if r is None:
        return None, Q.BAD_CONFIG_ERROR, ["NOT_FOUND"]
    try:
        return to_type(r.value, data_type), Q.GOOD, []
    except (TypeError, ValueError):
        return None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"]


def all_records(telegrams: list[M.Telegram]) -> list[M.Record]:
    out = []
    for t in telegrams:
        for r in t.records:
            r.index = len(out)
            out.append(r)
    return out


class MbusConnector(Connector):
    type = "mbus"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.task: asyncio.Task | None = None
        self.states: dict[str, str] = {}
        self.info: dict[str, dict] = {}
        self.stats = {"cycles": 0, "requests": 0, "telegrams": 0, "timeouts": 0, "collisions": 0}

    def devices(self, config: dict) -> list[str]:
        return [d["id"] for d in config["connection"]["devices"]]

    def device_of(self, address: dict) -> str:
        return address["device"]

    async def validate(self, config: dict) -> list[str]:
        errs, seen = [], {}
        if config["connection"].get("transport", "tcp") == "tcp" and not config["connection"].get("port"):
            errs.append("a TCP gateway needs its port")
        for d in config["connection"]["devices"]:
            if (d.get("primary_address") is None) == (d.get("secondary_address") is None):
                errs.append(f"{d['id']}: give either primary_address or secondary_address")
            key = d.get("primary_address", d.get("secondary_address"))
            if key in seen:
                errs.append(f"{d['id']}: the same address as {seen[key]}")
            seen[key] = d["id"]
        ids = {d["id"] for d in config["connection"]["devices"]}
        for p in config["points"]:
            a = p["address"]
            if a["device"] not in ids:
                errs.append(f"{p['tag_id']}: unknown device '{a['device']}'")
            if (a.get("record") is None) == (a.get("quantity") is None):
                errs.append(f"{p['tag_id']}: give either record (position) or quantity")
        return errs

    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        self.task = asyncio.create_task(self._loop())

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        if config["connection"] != self.config.get("connection"):
            return False
        self.config, self.table = config, table
        return True

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    def _blocked(self, request: str) -> None:
        if self.sink:
            self.sink.event("guard.blocked", "critical", f"Blocked M-Bus {request}", attrs={"request": request})

    async def _with_master(self, config: dict, fn):
        conn = config["connection"]
        line = {"transport": conn.get("transport", "tcp"), "host": conn.get("host"), "port": conn.get("port"),
                "serial": {"baud": 2400, "parity": "E", "data_bits": 8, **(conn.get("serial") or {})} if conn.get("transport") == "serial" else None}
        timeout = conn.get("answer_timeout_ms", 1000) / 1000
        async with bus_lock(line_key(line)):
            stream = await open_stream(line, (config.get("acquisition") or {}).get("request_timeout_ms", 10000) / 1000)
            master = Master(stream, ReadOnlyGuard("mbus", ALLOW["mbus"], on_block=self._blocked), timeout, conn.get("retries", 2))
            try:
                return await fn(master)
            finally:
                for k in ("requests", "telegrams", "timeouts", "collisions"):
                    self.stats[k] += master.stats[k]
                await stream.close()

    async def read_meter(self, master: Master, d: dict) -> list[M.Telegram]:
        if d.get("secondary_address") is not None:
            try:
                ok = await master.select(selection(d["secondary_address"], d.get("manufacturer")))
            except Collision:
                raise ConnectorError("PROTOCOL_ERROR", f"several meters answered to secondary address {d['secondary_address']}") from None
            if not ok:
                raise ConnectorError("TIMEOUT", f"no meter with secondary address {d['secondary_address']} answered")
            address = SELECTED
        else:
            address = d["primary_address"]
        await master.nke(address)
        tel = await master.read(address, d.get("max_telegrams", 8))
        if d.get("secondary_address") and tel and tel[0].id != d["secondary_address"]:
            raise ConnectorError("PROTOCOL_ERROR", f"meter {tel[0].id} answered instead of {d['secondary_address']}")
        return tel

    async def _loop(self) -> None:
        delay = 1.0
        while True:
            scan = (self.config.get("acquisition") or {}).get("default_scan_ms", 60000) / 1000
            t0 = time.monotonic()
            try:
                await self._with_master(self.config, self._cycle)
                delay = 1.0
                self.stats["cycles"] += 1
                wait = max(1.0, scan - (time.monotonic() - t0))
            except ConnectorError as exc:                       # the gateway or the serial port itself
                for d in self.config["connection"]["devices"]:
                    self._state(d["id"], "unreachable", exc)
                wait = min(delay, scan) * random.uniform(0.8, 1.2)
                delay = min(delay * 2, 300.0)
            await asyncio.sleep(wait)

    def _state(self, dev: str, state: str, exc=None) -> None:
        if self.states.get(dev) != state:
            self.states[dev] = state
            self.sink.device_state(dev, state, exc)

    async def _cycle(self, master: Master) -> None:
        for d in self.config["connection"]["devices"]:
            try:
                tel = await self.read_meter(master, d)
            except ConnectorError as exc:
                if exc.code == "CONN_CLOSED":
                    raise
                self._state(d["id"], "unreachable", exc)
                continue
            self._state(d["id"], "connected")
            self.sink.device_ok(d["id"])
            t = tel[0]
            self.info[d["id"]] = {"id": t.id, "manufacturer": t.manufacturer, "medium": t.medium, "version": t.version,
                                  "status": t.status, "telegrams": len(tel), "at": now_iso()}
            recs = all_records(tel)
            ts = now_iso()
            for p in self.table.by_device(d["id"]):
                if p.enabled:
                    v, q, f = convert(recs, p.address, p.data_type)
                    self.sink.value(p.tag_id, v, q, ts=ts, flags=f)

    # ---------------------------------------------------------------- admin operations
    async def test_connection(self, config: dict) -> dict:
        async def run(master: Master):
            out = []
            for d in config["connection"]["devices"]:
                t0 = time.monotonic()
                e = {"id": d["id"]}
                try:
                    tel = await self.read_meter(master, d)
                    t = tel[0]
                    e.update(ok=True, info={"meter_id": t.id, "manufacturer": t.manufacturer, "medium": t.medium, "version": t.version,
                                            "telegrams": len(tel), "records": sum(len(x.records) for x in tel)})
                except ConnectorError as exc:
                    e.update(ok=False, error=exc.as_dict())
                e["latency_ms"] = round((time.monotonic() - t0) * 1000, 1)
                out.append(e)
            return out
        try:
            return {"devices": await self._with_master(config, run)}
        except ConnectorError as exc:
            return {"devices": [{"id": d["id"], "ok": False, "error": exc.as_dict(), "latency_ms": 0} for d in config["connection"]["devices"]]}

    async def browse(self, args: dict) -> dict:
        """"" -> configured meters and two bus searches; "scan:primary" / "scan:secondary" -> meters found (to add);
        "<device>" -> its records."""
        cfg = args.get("config") or self.config
        path = args.get("path") or ""
        devs = cfg["connection"]["devices"]
        if not path:
            items = [{"path": d["id"], "name": d.get("name") or d["id"], "kind": "folder", "has_children": True,
                      "info": {"primary_address": d.get("primary_address"), "secondary_address": d.get("secondary_address")}} for d in devs]
            items += [{"path": "scan:primary", "name": "Search the bus by primary address (1-250, about a minute)", "kind": "folder", "has_children": True},
                      {"path": "scan:secondary", "name": "Search the bus by secondary address (meter number)", "kind": "folder", "has_children": True}]
            return {"items": items}
        if path.startswith("scan:"):
            async def scan(master: Master):
                found = []
                if path == "scan:primary":
                    for a in await master.scan_primary(args.get("first", 1), args.get("last", 250)):
                        try:
                            t = (await master.read(a, 1))[0]
                            found.append(({"id": f"m-{t.id}", "primary_address": a, "name": f"{t.manufacturer} {t.medium} {t.id}"}, t))
                        except ConnectorError:
                            found.append(({"id": f"addr-{a}", "primary_address": a}, None))
                else:
                    for sid in await master.scan_secondary(args.get("limit", 2000)):
                        await master.select(selection(sid))
                        t = (await master.read(SELECTED, 1))[0]
                        found.append(({"id": f"m-{sid}", "secondary_address": sid, "name": f"{t.manufacturer} {t.medium} {sid}"}, t))
                return found
            found = await self._with_master(cfg, scan)
            known = {(d.get("primary_address"), d.get("secondary_address")) for d in devs}
            return {"items": [{"path": f"{path}/{e['id']}", "name": e.get("name") or e["id"], "kind": "folder", "has_children": False,
                               "info": {"found": True, "known": (e.get("primary_address"), e.get("secondary_address")) in known,
                                        **({"meter_id": t.id, "manufacturer": t.manufacturer, "medium": t.medium} if t else {}),
                                        **{k: e[k] for k in ("primary_address", "secondary_address") if k in e}},
                               "device_entry": e} for e, t in found]}
        d = next((x for x in devs if x["id"] == path), None)
        if d is None:
            raise ConnectorError("ADDR_INVALID", f"unknown device '{path}'")
        tel = await self._with_master(cfg, lambda m: self.read_meter(m, d))
        return {"items": M.record_items(path, all_records(tel))}

    async def read_now(self, args: dict) -> dict:
        cfg = args.get("config") or self.config
        wanted = []
        for t in args.get("tag_ids") or []:
            p = self.table.points.get(t) if self.table else None
            if p is None:
                raise ConnectorError("POINT_NOT_FOUND", f"no point {t}")
            wanted.append((t, p.address, p.data_type))
        for a in args.get("addresses") or []:
            wanted.append((None, a["address"], a.get("data_type", "float")))

        async def run(master):
            cache, out = {}, []
            for t, a, dt in wanted:
                try:
                    if a["device"] not in cache:
                        d = next(x for x in cfg["connection"]["devices"] if x["id"] == a["device"])
                        cache[a["device"]] = all_records(await self.read_meter(master, d))
                    v, q, f = convert(cache[a["device"]], a, dt)
                except (ConnectorError, StopIteration):
                    v, q, f = None, Q.BAD_COMM_FAILURE, []
                out.append({"v": v, "q": q, "ts": now_iso(), **({"f": f} if f else {}), **({"t": t} if t else {"address": a})})
            return out
        return {"values": await self._with_master(cfg, run)}

    async def diagnostics(self) -> dict:
        return {**self.stats, "meters": {k: {"state": self.states.get(k), **v} for k, v in self.info.items()}}

