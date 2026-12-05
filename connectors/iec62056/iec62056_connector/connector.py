"""IEC 62056-21 readout connector (spec OSS-DAQ-CON-001 section 15.29), built on opcare_connector_sdk and Opcare's
own protocol code (readout.py).

Reads meters with an optical port or a serial interface that answer the IEC 62056-21 (IEC 61107) data readout,
modes A and C: electricity meters of many generations, heat and gas volume correctors. Each scan signs on, takes the
whole readout ("C.D.E(value*unit)" lines) and publishes the configured codes. Meters on one serial line or gateway
are read in turn (device address in the sign-on).

Read-only (spec 12 and 15.29): sign-on and the data readout option only; programming mode, passwords, writes and
command messages are never sent.
"""
from __future__ import annotations

import asyncio
import random
import time
from datetime import datetime, timezone

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso
from opcare_connector_sdk.lines import bus_lock, line_key, open_stream

from .readout import Readout, Session, number, parse_identification  # noqa: F401


def convert(groups, a: dict, data_type: str):
    """-> (value, quality, flags) for one point from the value groups of its line."""
    if groups is None:
        return None, Q.BAD_CONFIG_ERROR, ["NOT_FOUND"]
    k = a.get("value_index", 0)
    if k >= len(groups):
        return None, Q.BAD_CONFIG_ERROR, ["NOT_FOUND"]
    text = groups[k][0]
    if data_type == "string":
        return text, Q.GOOD, []
    v = number(text)
    if v is None:
        return None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"]
    if data_type == "bool":
        return (bool(v), Q.GOOD, []) if v in (0, 1) else (None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"])
    if data_type in ("int", "enum"):
        return (int(v), Q.GOOD, []) if float(v).is_integer() else (None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"])
    return float(v), Q.GOOD, []


class Iec62056Connector(Connector):
    type = "iec62056"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.tasks: list[asyncio.Task] = []
        self.states: dict[str, str] = {}
        self.last: dict[str, Readout] = {}
        self.stats: dict[str, dict] = {}

    def devices(self, config: dict) -> list[str]:
        return [d["id"] for d in config["connection"]["devices"]]

    def device_of(self, address: dict) -> str:
        return address["device"]

    async def validate(self, config: dict) -> list[str]:
        errs = []
        devs = {d["id"] for d in config["connection"]["devices"]}
        keys: dict[str, list] = {}
        for d in config["connection"]["devices"]:
            keys.setdefault(_key(d), []).append(d)
        for k, ds in keys.items():
            if len(ds) > 1 and any(not d.get("address") for d in ds):
                errs.append(f"{k}: several meters on one line need a device address each")
        for p in config["points"]:
            if p["address"]["device"] not in devs:
                errs.append(f"{p['tag_id']}: unknown device '{p['address']['device']}'")
        return errs

    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        for d in config["connection"]["devices"]:
            self.stats[d["id"]] = {"readouts": 0, "errors": 0, "lines": 0, "bytes": 0}
            self.tasks.append(asyncio.create_task(self._loop(d)))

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

    def _blocked(self, request: str) -> None:
        if self.sink:
            self.sink.event("guard.blocked", "critical", f"Blocked IEC 62056-21 {request}", attrs={"request": request})

    async def readout(self, d: dict, config: dict | None = None) -> Readout:
        cfg = config or self.config
        tcp = d.get("transport", "tcp") == "tcp"
        line = {"transport": d.get("transport", "tcp"), "host": d.get("host"), "port": d.get("port"),
                "serial": {"baud": 300, "data_bits": 7, "parity": "E", **(d.get("serial") or {})} if not tcp else None}
        timeout = (cfg.get("acquisition") or {}).get("request_timeout_ms", 10000) / 1000
        async with bus_lock(line_key(line)):
            stream = await open_stream(line, timeout)
            try:
                s = Session(stream, ReadOnlyGuard("iec62056", ALLOW["iec62056"], on_block=self._blocked), address=d.get("address", ""),
                            mode=d.get("mode", "C"), max_baud=d.get("max_baud", 19200), switch_baud=d.get("switch_baud", not tcp),
                            timeout_s=timeout, readout_timeout_s=d.get("readout_timeout_s", 120))
                r = await s.read()
                st = self.stats.setdefault(d["id"], {"readouts": 0, "errors": 0, "lines": 0, "bytes": 0})
                st["readouts"] += 1
                st["lines"] = len(r.lines)
                st["bytes"] += s.stats["bytes"]
                return r
            finally:
                await stream.close()

    async def _loop(self, d: dict) -> None:
        delay = 1.0
        await asyncio.sleep(random.uniform(0, 0.5))
        while True:
            scan = (self.config.get("acquisition") or {}).get("default_scan_ms", 300000) / 1000
            t0 = time.monotonic()
            try:
                r = await self.readout(d)
                self.last[d["id"]] = r
                if self.states.get(d["id"]) != "connected":
                    self.states[d["id"]] = "connected"
                    self.sink.device_state(d["id"], "connected")
                self.sink.device_ok(d["id"])
                ts = now_iso()
                for p in self.table.by_device(d["id"]):
                    if p.enabled:
                        v, q, f = convert(r.find(p.address["code"]), p.address, p.data_type)
                        self.sink.value(p.tag_id, v, q, ts=ts, flags=f)
                delay = 1.0
                wait = max(1.0, scan - (time.monotonic() - t0))
            except ConnectorError as exc:
                self.stats.setdefault(d["id"], {}).setdefault("errors", 0)
                self.stats[d["id"]]["errors"] += 1
                if self.states.get(d["id"]) != "unreachable":
                    self.states[d["id"]] = "unreachable"
                    self.sink.device_state(d["id"], "unreachable", exc)
                wait = min(delay, scan) * random.uniform(0.8, 1.2)
                delay = min(delay * 2, 600.0)
            await asyncio.sleep(wait)

    def _device(self, cfg: dict, dev: str) -> dict:
        for d in cfg["connection"]["devices"]:
            if d["id"] == dev:
                return d
        raise ConnectorError("ADDR_INVALID", f"unknown device '{dev}'")

    async def test_connection(self, config: dict) -> dict:
        out = []
        for d in config["connection"]["devices"]:
            t0 = time.monotonic()
            e = {"id": d["id"]}
            try:
                r = await self.readout(d, config)
                i = r.identification
                e.update(ok=True, info={"manufacturer": i.manufacturer, "identification": i.ident, "mode": i.mode,
                                        "max_baud": i.max_baud, "lines": len(r.lines)})
                serial = r.find("C.1.0") or r.find("0.0.0") or r.find("96.1.0")
                if serial:
                    e["info"]["meter_number"] = serial[0][0]
            except ConnectorError as exc:
                e.update(ok=False, error=exc.as_dict())
            e["latency_ms"] = round((time.monotonic() - t0) * 1000, 1)
            out.append(e)
        return {"devices": out}

    async def browse(self, args: dict) -> dict:
        cfg = args.get("config") or self.config
        path = args.get("path") or ""
        if not path:
            return {"items": [{"path": d["id"], "name": d.get("name") or d["id"], "kind": "folder", "has_children": True,
                               "info": {"address": d.get("address", ""), "transport": d.get("transport", "tcp")}}
                              for d in cfg["connection"]["devices"]]}
        d = self._device(cfg, path)
        r = await self.readout(d, cfg)
        items = []
        for code, groups in r.lines:
            for k, (value, unit) in enumerate(groups):
                n = number(value)
                items.append({"path": f"{path}/{code}/{k}", "name": code if len(groups) == 1 else f"{code} ({k + 1} of {len(groups)})",
                              "kind": "variable", "has_children": False,
                              "data_type": "float" if isinstance(n, float) or (unit and n is not None) else "int" if isinstance(n, int) else "string",
                              "address": {"device": path, "code": code, **({"value_index": k} if k else {})},
                              "info": {"sample": value[:80], **({"unit": unit} if unit else {})}})
        return {"items": items}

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
        out, cache = [], {}
        for t, a, dt in wanted:
            try:
                if a["device"] not in cache:
                    cache[a["device"]] = await self.readout(self._device(cfg, a["device"]), cfg)
                v, q, f = convert(cache[a["device"]].find(a["code"]), a, dt)
            except ConnectorError:
                v, q, f = None, Q.BAD_COMM_FAILURE, []
            out.append({"v": v, "q": q, "ts": now_iso(), **({"f": f} if f else {}), **({"t": t} if t else {"address": a})})
        return {"values": out}

    async def diagnostics(self) -> dict:
        return {"devices": {k: {"state": self.states.get(k), **v} for k, v in self.stats.items()},
                "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}


def _key(d: dict) -> str:
    return (d.get("serial") or {}).get("device", "") if d.get("transport", "tcp") == "serial" else f"{d.get('host')}:{d.get('port')}"
