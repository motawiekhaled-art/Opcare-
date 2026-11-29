"""LonWorks connector (spec OSS-DAQ-CON-001 section 15.19), built on opcare_connector_sdk and Opcare's own
LonTalk / CEA-852 code (lontalk.py, client.py, snvt.py): no third-party LonWorks library, no LNS or OpenLDV.

Reads LonWorks nodes — HVAC and room controllers, lighting, VAV boxes, meters, fire and access panels from
Honeywell, Siemens, Distech, Johnson Controls, Schneider, Trane and others — on an IP-852 channel, usually through
LonWorks / IP routers (Echelon / Dialog i.LON, SmartServer, Loytec L-IP, Netx). The edge node is one member of the
channel with its own subnet/node address in the site's domain; it reads network variables by index with the
network management command Network Variable Fetch, which works whether or not the variable is bound.

Read-only (spec 12 and 15.19): the only requests are NV Fetch and Query Status. Nothing updates a variable, binds,
commissions, changes a domain or address, sets a node mode or winks.
"""
from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass, field

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso

from . import lontalk as L
from . import snvt as S
from .client import LonClient


def target(d: dict) -> L.Target:
    if d.get("neuron_id"):
        return L.Target(d.get("subnet", 0), d.get("node", 0), bytes.fromhex(d["neuron_id"]))
    return L.Target(d["subnet"], d["node"])


def to_type(v, data_type: str):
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
    target: L.Target
    name: str = ""
    state: str = "connecting"
    task: asyncio.Task | None = None
    wake: asyncio.Event = field(default_factory=asyncio.Event)


class LonConnector(Connector):
    type = "lon"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.client: LonClient | None = None
        self.devs: dict[str, Dev] = {}
        self.stats = {"scans": 0, "values": 0, "fetch_refused": 0, "type_errors": 0}

    # ---------------------------------------------------------------- configuration
    def device_of(self, address: dict) -> str:
        return address["device"]

    def devices(self, config: dict) -> list[str]:
        return [d["id"] for d in config["connection"]["devices"]]

    async def validate(self, config: dict) -> list[str]:
        errs, ids, seen, addrs = [], set(), {}, {}
        conn = config["connection"]
        me = conn["domain"]
        for d in conn["devices"]:
            if d["id"] in ids:
                errs.append(f"connection/devices: device id '{d['id']}' is used twice")
            ids.add(d["id"])
            if not d.get("neuron_id"):
                key = (d["subnet"], d["node"])
                if key == (me["subnet"], me["node"]):
                    errs.append(f"connection/devices: {d['id']} has the edge node's own address (subnet {key[0]} node {key[1]})")
                if key in addrs:
                    errs.append(f"connection/devices: {d['id']} and {addrs[key]} have the same subnet/node")
                addrs[key] = d["id"]
        for p in config["points"]:
            a = p["address"]
            if a["device"] not in ids:
                errs.append(f"{p['tag_id']}: unknown device '{a['device']}'")
            t = S.TYPES.get(a["type"])
            if t is None:
                errs.append(f"{p['tag_id']}: type {a['type']} is not supported (use a SNVT listed in the documentation or raw:...)")
                continue
            if a.get("field") and a["field"] not in S.FIELDS.get(a["type"], ()):
                errs.append(f"{p['tag_id']}: {a['type']} has no field '{a['field']}'"
                            + (f" (fields: {', '.join(S.FIELDS[a['type']])})" if a["type"] in S.FIELDS else ""))
            if t[2] == "string" and p["data_type"] != "string":
                errs.append(f"{p['tag_id']}: {a['type']} is text: use data type 'string'")
            key = (a["device"], a["index"], a.get("field"), p["data_type"])
            if key in seen:
                errs.append(f"{p['tag_id']}: the same variable, field and data type is already tag {seen[key]}")
            seen[key] = p["tag_id"]
        return errs

    def _blocked(self, request: str) -> None:
        if self.sink:
            self.sink.event("guard.blocked", "critical", f"Blocked LonTalk {request}", attrs={"request": request})

    def _make_client(self, config: dict) -> LonClient:
        conn = config["connection"]
        d = conn["domain"]
        me = L.Domain(bytes.fromhex(d.get("id", "")), d["subnet"], d["node"])
        return LonClient(ReadOnlyGuard("lon", ALLOW["lon"], on_block=self._blocked), me,
                         [(r["host"], r.get("port", L.PORT)) for r in conn["routers"]], conn.get("bind_port", L.PORT),
                         conn.get("response_timeout_ms", 2000) / 1000, conn.get("retries", 2))

    async def _with_client(self, config: dict, fn):
        if self.client and config.get("connection") == self.config.get("connection"):
            return await fn(self.client)                 # the running source's socket (one UDP port per member)
        c = self._make_client(config)
        await c.open()
        try:
            return await fn(c)
        finally:
            c.close()

    # ---------------------------------------------------------------- lifecycle
    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        self.client = self._make_client(config)
        await self.client.open()
        for d in config["connection"]["devices"]:
            dev = Dev(d["id"], target(d), d.get("name", ""))
            self.devs[dev.id] = dev
            dev.task = asyncio.create_task(self._run_device(dev))

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        if config.get("connection") != self.config.get("connection") or (config.get("acquisition") or {}) != (self.config.get("acquisition") or {}):
            return False
        self.config, self.table = config, table
        for dev in self.devs.values():
            dev.wake.set()
        return True

    async def stop(self) -> None:
        tasks = [d.task for d in self.devs.values() if d.task]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self.client:
            self.client.close()
            self.client = None

    def _set_state(self, dev: Dev, state: str, exc: ConnectorError | None = None) -> None:
        if state != dev.state:
            dev.state = state
            self.sink.device_state(dev.id, state, exc)

    async def _run_device(self, dev: Dev) -> None:
        delay = 1.0
        scan = (self.config.get("acquisition") or {}).get("default_scan_ms", 10000) / 1000
        while True:
            try:
                await self._scan(dev)
                self._set_state(dev, "connected")
                delay = 1.0
                dev.wake.clear()
                try:
                    await asyncio.wait_for(dev.wake.wait(), scan)
                except asyncio.TimeoutError:
                    pass
                continue
            except ConnectorError as exc:
                self._set_state(dev, "unreachable", exc)
            await asyncio.sleep(delay * random.uniform(0.8, 1.2))
            delay = min(delay * 2, 60.0)

    async def _scan(self, dev: Dev) -> None:
        """One NV fetch per variable (points on the same variable share it). A device that times out on its first
        variable is unreachable; a refused fetch is that point's configuration error."""
        points = [p for p in self.table.points.values() if p.address["device"] == dev.id]
        by_index: dict[int, list] = {}
        for p in points:
            by_index.setdefault(p.address["index"], []).append(p)
        self.stats["scans"] += 1
        if not by_index:
            await self.client.query_status(dev.target)          # nothing to read: still check the node answers
            return
        for index, pts in sorted(by_index.items()):
            ts = now_iso()
            try:
                data = await self.client.nv_fetch(dev.target, index)
            except L.LonError as exc:
                self.stats["fetch_refused"] += 1
                for p in pts:
                    self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, ts=ts, flags=["NV_NOT_FOUND" if "no network variable" in str(exc) else "BAD_RESPONSE"])
                continue
            for p in pts:
                v, q, flags = self._value(p.address, p.data_type, data)
                self.stats["values"] += 1
                self.sink.value(p.tag_id, v, q, ts=ts, flags=flags)

    def _value(self, a: dict, data_type: str, data: bytes):
        try:
            return to_type(S.decode(a["type"], data, a.get("field")), data_type), Q.GOOD, []
        except ValueError as exc:
            self.stats["type_errors"] += 1
            if "byte(s)" in str(exc):
                return None, Q.BAD_CONFIG_ERROR, ["TYPE_SIZE"]
            return None, Q.BAD, ["INVALID"]
        except TypeError:
            self.stats["type_errors"] += 1
            return None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"]

    # ---------------------------------------------------------------- admin operations
    async def test_connection(self, config: dict) -> dict:
        async def fn(c: LonClient):
            out = []
            for d in config["connection"]["devices"]:
                t0 = time.monotonic()
                entry: dict = {"id": d["id"]}
                try:
                    info = await c.query_status(target(d))
                    try:
                        info["nv0_bytes"] = len(await c.nv_fetch(target(d), 0))
                    except L.LonError as exc:
                        info["nv0"] = str(exc)
                    entry.update(ok=True, info=info)
                except ConnectorError as exc:
                    entry.update(ok=False, error=exc.as_dict())
                except L.LonError as exc:
                    entry.update(ok=False, error={"code": "PROTOCOL_ERROR", "message": f"{d['id']}: {exc}"})
                entry["latency_ms"] = round((time.monotonic() - t0) * 1000, 1)
                out.append(entry)
            return {"devices": out}
        return await self._with_client(config, fn)

    async def browse(self, args: dict) -> dict:
        """'' -> the configured devices with their status; a device -> its network variables by index (NV fetch
        0, 1, 2 ... until the node refuses), each with its size, raw bytes and the SNVTs that fit."""
        cfg = args.get("config") or self.config
        if not cfg:
            raise ConnectorError("CFG_INVALID", "no configuration to browse")
        devices = {d["id"]: d for d in cfg["connection"]["devices"]}
        path = str(args.get("path") or "")
        limit = min(int(args.get("max_items", 64)), 255)

        async def fn(c: LonClient):
            if not path:
                items = []
                for d in devices.values():
                    try:
                        st = await c.query_status(target(d))
                        items.append({"path": d["id"], "name": d.get("name") or d["id"], "kind": "folder", "has_children": True,
                                      "info": {"address": target(d).label(), "node_state": st["node_state"], "model_number": st["model_number"]}})
                    except (ConnectorError, L.LonError) as exc:
                        items.append({"path": d["id"], "name": d.get("name") or d["id"], "kind": "folder", "has_children": False,
                                      "info": {"address": target(d).label(), "error": getattr(exc, "message", None) or str(exc)}})
                return {"items": items}
            dev_id, _, start = path.partition(">")
            if dev_id not in devices:
                raise ConnectorError("ADDR_INVALID", f"unknown device '{dev_id}'")
            d, items, i = devices[dev_id], [], int(start or 0)
            while i < int(start or 0) + limit:
                try:
                    data = await c.nv_fetch(target(d), i)
                except L.LonError:
                    break
                fits = S.candidates(data)                    # a size fits several SNVTs: offer them, pick none
                typ = {1: "raw:u8", 2: "raw:s16", 4: "raw:s32"}.get(len(data), "raw:hex")
                sample = S.decode(typ, data)
                info = S.TYPES[typ]
                items.append({"path": f"{dev_id}/{i}", "name": f"NV {i}", "kind": "variable", "has_children": False,
                              "address": {"device": dev_id, "index": i, "type": typ}, "data_type": info[2],
                              "info": {"bytes": len(data), "raw": data.hex(), "sample": str(sample), "type": f"{len(data)} byte(s)",
                                       "description": " · ".join(f"{n} = {v}" for n, v in fits[:4]) or "no SNVT of this size in the list: use raw",
                                       "candidates": [f"{n} = {v}" for n, v in fits][:6], **({"unit": info[3]} if info[3] else {})}})
                i += 1
            out = {"items": items}
            if i == int(start or 0) + limit:
                out["next_path"] = f"{dev_id}>{i}"
            return out
        return await self._with_client(cfg, fn)

    async def read_now(self, args: dict) -> dict:
        wanted = []
        for t in args.get("tag_ids") or []:
            p = self.table.points.get(t) if self.table else None
            if p is None:
                raise ConnectorError("POINT_NOT_FOUND", f"no point {t}")
            wanted.append((t, p.address, p.data_type))
        for a in args.get("addresses") or []:
            wanted.append((None, a["address"], a.get("data_type", "float")))
        if len(wanted) > 100:
            raise ConnectorError("CFG_INVALID", "read_now takes at most 100 points")
        out = []
        for tag, a, dt in wanted:
            dev = self.devs.get(a["device"])
            entry: dict = {}
            if dev is None or not self.client:
                entry.update(v=None, q=Q.BAD_CONFIG_ERROR if self.client else Q.BAD_COMM_FAILURE)
            else:
                try:
                    v, q, _ = self._value(a, dt, await self.client.nv_fetch(dev.target, a["index"]))
                    entry.update(v=v, q=q)
                except L.LonError:
                    entry.update(v=None, q=Q.BAD_CONFIG_ERROR)
                except ConnectorError:
                    entry.update(v=None, q=Q.BAD_COMM_FAILURE)
            entry["ts"] = now_iso()
            entry.update({"t": tag} if tag else {"address": a})
            out.append(entry)
        return {"values": out}

    async def diagnostics(self) -> dict:
        return {**self.stats, "udp_port": self.client.port if self.client else None, "link": self.client.stats if self.client else {},
                "devices": {d.id: {"state": d.state, "address": d.target.label()} for d in self.devs.values()}}
