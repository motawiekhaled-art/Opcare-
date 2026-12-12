"""SunSpec connector (spec OSS-DAQ-CON-001 section 15.42): solar inverters, batteries, meters, trackers and other DER
that publish SunSpec information models over Modbus TCP or RTU, built on opcare_connector_sdk, the Modbus connector's
read-only link (function code 3 only) and Opcare's own SunSpec decoder (sunspec.py).

Each device's map is discovered — the 'SunS' marker at 40000, 0 or 50000 (or a configured base address), then the
chain of models to the end marker — so points name a model and a point ("model 103, W"; "model 160, module[2].DCW";
a second instance of the same model with "instance": 2) instead of register addresses. Every scan reads the whole
models the points use, so scale factors always come from the same reading as their values. If the map changes (a
firmware update), the device is discovered again. Controls (models 123, 704 …) are only ever read.
"""
from __future__ import annotations

import asyncio
import random
import time

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso

from modbus_connector.protocol import DeviceTimeout, ModbusException, RtuLink, TcpLink

from . import sunspec as S


class Device:
    def __init__(self, d: dict):
        self.d = d
        self.id, self.unit = d["id"], d["unit_id"]
        self.base: int | None = None
        self.models: list[tuple[int, int, int]] = []        # (model id, instance, address of its ID register)
        self.length: dict[tuple[int, int], int] = {}

    def find(self, mid: int, inst: int) -> int | None:
        return next((a for m, i, a in self.models if m == mid and i == inst), None)


class SunSpecConnector(Connector):
    type = "sunspec"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.link = None
        self.guard: ReadOnlyGuard | None = None
        self.devs: dict[str, Device] = {}
        self.states: dict[str, str] = {}
        self.tasks: list[asyncio.Task] = []
        self.main_task: asyncio.Task | None = None
        self.last: dict[tuple, dict] = {}                   # (device, model, instance) -> decoded values
        self.stats = {"requests": 0, "timeouts": 0, "exceptions": 0, "discoveries": 0, "model_reads": 0}
        self._lost: asyncio.Event | None = None
        self._lost_error: ConnectorError | None = None

    def devices(self, config: dict) -> list[str]:
        return [d["id"] for d in config["connection"]["devices"]]

    def device_of(self, address: dict) -> str:
        return address["device"]

    async def validate(self, config: dict) -> list[str]:
        errs = []
        c = config["connection"]
        ids = [d["id"] for d in c["devices"]]
        units = [d["unit_id"] for d in c["devices"]]
        if len(set(ids)) != len(ids):
            errs.append("duplicate device id")
        if len(set(units)) != len(units):
            errs.append("two devices share a unit_id")
        for p in config["points"]:
            a, t = p["address"], p["tag_id"]
            if a["device"] not in ids:
                errs.append(f"{t}: unknown device '{a['device']}'")
            pd = S.point_def(a["model"], a["point"])
            if str(a["model"]) not in S.MODELS:
                errs.append(f"{t}: model {a['model']} is not a SunSpec model this connector knows")
            elif pd is None:
                errs.append(f"{t}: model {a['model']} ({S.model_name(a['model'])}) has no point '{a['point']}'")
            else:
                typ = pd[0]
                if typ == "string" and p["data_type"] != "string":
                    errs.append(f"{t}: {a['point']} is text: use data_type string")
                if typ.startswith("bitfield") and p["data_type"] not in ("int", "string"):
                    errs.append(f"{t}: {a['point']} is a bit field: use int (the bits) or string (the names of the set bits)")
                if typ.startswith("enum") and p["data_type"] not in ("int", "enum", "string"):
                    errs.append(f"{t}: {a['point']} is an enumeration: use int, enum or string")
        return errs

    # ---------------------------------------------------------------- lifecycle
    def _make_link(self, conn: dict, guard: ReadOnlyGuard):
        if conn.get("transport", "tcp") == "tcp":
            return TcpLink(conn["host"], conn.get("port", 502), guard, conn.get("inter_request_delay_ms", 0))
        return RtuLink(conn["serial"], guard, conn.get("inter_request_delay_ms", 20))

    @property
    def timeout_s(self) -> float:
        return (self.config.get("acquisition") or {}).get("request_timeout_ms", 3000) / 1000

    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        self.guard = ReadOnlyGuard("sunspec", ALLOW["sunspec"], on_block=lambda r: sink.event(
            "guard.blocked", "critical", f"Blocked SunSpec request {r}", attrs={"request": r}))
        self.link = self._make_link(config["connection"], self.guard)
        self.devs = {d["id"]: Device(d) for d in config["connection"]["devices"]}
        self.main_task = asyncio.create_task(self._run())

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        if config["connection"] != self.config.get("connection"):
            return False
        self.config, self.table = config, table
        if self.link and self.link.connected:
            self._sync_scans()
        return True

    async def stop(self) -> None:
        tasks = [*self.tasks, *([self.main_task] if self.main_task else [])]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.tasks, self.main_task = [], None
        if self.link:
            await self.link.close()

    async def _run(self) -> None:
        delay = 1.0
        while True:
            connected_at = None
            try:
                await self.link.connect(self.timeout_s)
                connected_at = time.monotonic()
                self._lost, self._lost_error = asyncio.Event(), None
                self._sync_scans()
                await self._lost.wait()
                raise self._lost_error or ConnectorError("CONN_CLOSED", "link closed")
            except ConnectorError as exc:
                for d in self.devs:
                    self._state(d, "unreachable", exc)
            finally:
                for t in self.tasks:
                    t.cancel()
                await asyncio.gather(*self.tasks, return_exceptions=True)
                self.tasks = []
                await self.link.close()
            if connected_at is not None and time.monotonic() - connected_at > 60:
                delay = 1.0
            await asyncio.sleep(delay * random.uniform(0.8, 1.2))
            delay = min(delay * 2, 60.0)

    def _sync_scans(self) -> None:
        for t in self.tasks:
            t.cancel()
        self.tasks = [asyncio.create_task(self._scan(ms)) for ms in (self.table.scan_classes() if self.table else {})]
        if not self.tasks:                                   # no points yet: still discover, so browse is quick
            self.tasks = [asyncio.create_task(self._discover_all())]

    async def _discover_all(self) -> None:
        for d in self.devs.values():
            try:
                await self._discover(self.link, d)
                self._state(d.id, "connected")
            except DeviceTimeout as exc:
                self._state(d.id, "unreachable", ConnectorError("CONN_TIMEOUT", str(exc)))
            except ConnectorError as exc:
                if exc.code in ("CONN_CLOSED", "PROTOCOL_ERROR"):
                    self._link_lost(exc)
                    return
                self._state(d.id, "unreachable", exc)

    def _link_lost(self, exc: ConnectorError) -> None:
        if self._lost and not self._lost.is_set():
            self._lost_error = exc
            self._lost.set()

    def _state(self, dev: str, state: str, exc=None) -> None:
        if self.states.get(dev) != state:
            self.states[dev] = state
            self.sink.device_state(dev, state, exc)
        elif state == "connected":
            self.sink.device_ok(dev)

    # ---------------------------------------------------------------- SunSpec reads
    async def _read(self, link, unit: int, start: int, count: int) -> list[int]:
        out = []
        step = (self.config.get("connection") or {}).get("max_registers_per_read", 125)
        while count > 0:
            n = min(count, step)
            self.stats["requests"] += 1
            out += await link.read(unit, "holding_register", start, n, self.timeout_s)
            start, count = start + n, count - n
        return out

    async def _discover(self, link, d: Device) -> None:
        """Find 'SunS' and walk the model chain (spec 15.42 rule 2)."""
        self.stats["discoveries"] += 1
        bases = [d.d["base_address"]] if d.d.get("base_address") is not None else list(S.BASE_ADDRESSES)
        found = None
        for b in bases:
            try:
                regs = await self._read(link, d.unit, b, 2)
            except ModbusException:
                continue
            if tuple(regs) == S.SUNS:
                found = b
                break
        if found is None:
            raise ConnectorError("POINT_NOT_FOUND", f"unit {d.unit}: no SunSpec map ('SunS' not found at {', '.join(map(str, bases))})")
        models, seen, a = [], {}, found + 2
        for _ in range(200):
            mid, length = await self._read(link, d.unit, a, 2)
            if mid == S.END or mid == 0:
                break
            seen[mid] = seen.get(mid, 0) + 1
            models.append((mid, seen[mid], a))
            d.length[(mid, seen[mid])] = length
            a += 2 + length
        d.base, d.models = found, models

    async def _model(self, link, d: Device, mid: int, inst: int) -> dict[str, S.Value]:
        a = d.find(mid, inst)
        if a is None:
            raise ConnectorError("POINT_NOT_FOUND", f"{d.id}: no model {mid} ({S.model_name(mid)}){' #' + str(inst) if inst > 1 else ''} in this device")
        regs = await self._read(link, d.unit, a, 2 + d.length[(mid, inst)])
        if regs[0] != mid or regs[1] != d.length[(mid, inst)]:
            raise _MapChanged(f"{d.id}: the SunSpec map changed (model {regs[0]} at {a}, expected {mid})")
        self.stats["model_reads"] += 1
        vals = S.decode_model(mid, regs)
        self.last[(d.id, mid, inst)] = vals
        return vals

    async def _scan(self, scan_ms: int) -> None:
        period = scan_ms / 1000
        next_run = time.time()
        while True:
            await asyncio.sleep(max(0.0, next_run - time.time()))
            pts = self.table.scan_classes().get(scan_ms, []) if self.table else []
            for dev, d in self.devs.items():
                mine = [p for p in pts if p.address["device"] == dev and p.enabled]
                if not mine:
                    continue
                try:
                    await self._scan_device(d, mine)
                except DeviceTimeout as exc:
                    self.stats["timeouts"] += 1
                    self._state(dev, "unreachable", ConnectorError("CONN_TIMEOUT", str(exc)))
                except ConnectorError as exc:
                    if exc.code in ("CONN_CLOSED", "PROTOCOL_ERROR"):
                        self._link_lost(exc)
                        return
                    self._state(dev, "unreachable", exc)
            next_run += period
            if time.time() > next_run:
                self.sink.scan_overrun(scan_ms)
                next_run = time.time()

    async def _scan_device(self, d: Device, pts: list) -> None:
        if d.base is None:
            await self._discover(self.link, d)
        wanted = sorted({(p.address["model"], p.address.get("instance", 1)) for p in pts})
        got: dict[tuple, dict] = {}
        for mid, inst in wanted:
            try:
                got[(mid, inst)] = await self._model(self.link, d, mid, inst)
            except _MapChanged as exc:
                self.sink.event("sunspec.map_changed", "medium", str(exc), device=d.id)
                d.base = None
                return
            except ModbusException as exc:
                self.stats["exceptions"] += 1
                got[(mid, inst)] = exc
            except ConnectorError as exc:
                if exc.code != "POINT_NOT_FOUND":
                    raise
                got[(mid, inst)] = exc
        self._state(d.id, "connected")
        for p in pts:
            r = got.get((p.address["model"], p.address.get("instance", 1)))
            self._emit(p.tag_id, p.address, p.data_type, r)

    def _emit(self, tag: str, a: dict, dtp: str, r) -> None:
        v, q, flags = self._value(a, dtp, r)
        self.sink.value(tag, v, q, flags=flags)

    @staticmethod
    def _value(a: dict, dtp: str, r):
        if isinstance(r, ModbusException):
            return None, Q.BAD_DEVICE_FAILURE if r.code == 4 else Q.BAD_CONFIG_ERROR, [f"EXC{r.code}"]
        if isinstance(r, ConnectorError):
            return None, Q.BAD_CONFIG_ERROR, ["MODEL_NOT_FOUND"]
        x = r.get(a["point"]) if r else None
        if x is None:
            return None, Q.BAD_CONFIG_ERROR, ["POINT_NOT_FOUND"]
        if x.raw is None or x.value is None:
            return None, Q.BAD_CONFIG_ERROR, ["NOT_IMPLEMENTED"]
        if dtp == "string":
            return (S.bits_text(x) if x.type.startswith("bitfield") else str(x.value)), Q.GOOD, []
        if x.type.startswith(("enum", "bitfield")):
            return x.raw, Q.GOOD, []
        if isinstance(x.value, str):
            return None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"]
        return x.value, Q.GOOD, []

    # ---------------------------------------------------------------- admin
    async def _with_link(self, config: dict, fn):
        conn = config["connection"]
        reuse = self.link is not None and self.link.connected and self.config.get("connection") == conn
        link = self.link if reuse else self._make_link(conn, ReadOnlyGuard("sunspec", ALLOW["sunspec"]))
        if not reuse:
            await link.connect((config.get("acquisition") or {}).get("request_timeout_ms", 3000) / 1000)
        try:
            return await fn(link)
        finally:
            if not reuse:
                await link.close()

    def _dev(self, config: dict, dev_id: str) -> Device:
        if self.config.get("connection") == config["connection"] and dev_id in self.devs:
            return self.devs[dev_id]
        d = next((x for x in config["connection"]["devices"] if x["id"] == dev_id), None)
        if d is None:
            raise ConnectorError("ADDR_INVALID", f"unknown device '{dev_id}'")
        return Device(d)

    async def test_connection(self, config: dict) -> dict:
        conn = config["connection"]
        try:
            async def run(link):
                out = []
                for dd in conn["devices"]:
                    t0 = time.monotonic()
                    d = self._dev(config, dd["id"])
                    e = {"id": d.id}
                    try:
                        await self._discover(link, d)
                        common = await self._model(link, d, 1, 1) if d.find(1, 1) else {}
                        info = {k: common[k].value for k in ("Mn", "Md", "SN", "Vr") if k in common and common[k].value is not None}
                        e.update(ok=True, info={"base_address": d.base, "models": ", ".join(f"{m}{'#' + str(i) if i > 1 else ''} {S.model_name(m)}" for m, i, _ in d.models),
                                                **{{"Mn": "manufacturer", "Md": "model", "SN": "serial", "Vr": "version"}[k]: v for k, v in info.items()}})
                        missing = sorted({(p["address"]["model"], p["address"].get("instance", 1)) for p in config["points"]
                                          if p["address"]["device"] == d.id and d.find(p["address"]["model"], p["address"].get("instance", 1)) is None})
                        if missing:
                            e["info"]["missing_models"] = ", ".join(f"{m}" + (f"#{i}" if i > 1 else "") for m, i in missing)
                    except DeviceTimeout as exc:
                        e.update(ok=False, error={"code": "CONN_TIMEOUT", "message": str(exc)})
                    except ModbusException as exc:
                        e.update(ok=False, error={"code": "PROTOCOL_ERROR", "message": f"unit {d.unit}: {exc}"})
                    except ConnectorError as exc:
                        e.update(ok=False, error=exc.as_dict())
                    e["latency_ms"] = round((time.monotonic() - t0) * 1000, 1)
                    out.append(e)
                return out
            return {"devices": await self._with_link(config, run)}
        except ConnectorError as exc:
            return {"devices": [{"id": d["id"], "ok": False, "error": exc.as_dict(), "latency_ms": 0} for d in conn["devices"]]}

    async def browse(self, args: dict) -> dict:
        cfg = args.get("config") or self.config
        path = args.get("path") or ""
        if not path:
            return {"items": [{"path": d["id"], "name": d.get("name") or d["id"], "kind": "folder", "has_children": True,
                               "info": {"unit_id": d["unit_id"]}} for d in cfg["connection"]["devices"]]}
        dev_id, _, rest = path.partition("/")
        d = self._dev(cfg, dev_id)

        async def run(link):
            if d.base is None or not d.models:
                await self._discover(link, d)
            if not rest:
                return {"items": [{"path": f"{dev_id}/{m}.{i}", "name": f"Model {m}{' #' + str(i) if i > 1 else ''} · {S.model_name(m)}", "kind": "folder",
                                   "has_children": True, "info": {"model": m, "instance": i, "address": a, "length": d.length[(m, i)]}} for m, i, a in d.models]}
            mid, _, inst = rest.partition(".")
            vals = await self._model(link, d, int(mid), int(inst or 1))
            items = []
            for k, v in vals.items():
                if k in ("ID", "L") or v.type in ("pad", "sunssf"):
                    continue
                dt = "string" if v.type in ("string", "ipaddr", "eui48", "ipv6addr") or (v.type.startswith("enum") and v.symbols) else \
                     "int" if v.type.startswith(("bitfield", "enum")) or v.type == "count" or (v.type in ("uint16", "int16", "uint32", "int32", "acc16", "acc32", "acc64", "uint64", "int64") and not _has_sf(int(mid), k)) else "float"
                sample = (S.bits_text(v) or "none") if v.type.startswith("bitfield") and v.raw is not None else v.value
                items.append({"path": f"{dev_id}/{mid}.{inst or 1}/{k}", "name": f"{k} · {v.label}", "kind": "variable", "has_children": False, "data_type": dt,
                              "address": {"device": dev_id, "model": int(mid), "point": k, **({"instance": int(inst)} if inst and int(inst) > 1 else {})},
                              "info": {**({"unit": v.units} if v.units else {}), **({"sample": sample} if v.raw is not None else {"not_implemented": True}),
                                       **({"access": "read-write (read only here)"} if v.access == "RW" else {})}})
            return {"items": items}
        return await self._with_link(cfg, run)

    async def read_now(self, args: dict) -> dict:
        if not (self.link and self.link.connected):
            raise ConnectorError("CONN_CLOSED", "not connected to the device")
        jobs = [(t, self.table.points[t].address, self.table.points[t].data_type) for t in args.get("tag_ids") or [] if self.table and t in self.table.points]
        jobs += [(None, x["address"], x.get("data_type", "float")) for x in args.get("addresses") or []]
        cache: dict[tuple, object] = {}
        out = []
        for t, a, dtp in jobs:
            d = self.devs.get(a.get("device"))
            if d is None:
                raise ConnectorError("ADDR_INVALID", f"unknown device {a.get('device')}")
            key = (d.id, a["model"], a.get("instance", 1))
            if key not in cache:
                try:
                    if d.base is None:
                        await self._discover(self.link, d)
                    cache[key] = await self._model(self.link, d, a["model"], a.get("instance", 1))
                except ModbusException as exc:
                    cache[key] = exc
                except DeviceTimeout:
                    cache[key] = None
                except ConnectorError as exc:
                    cache[key] = exc
            r = cache[key]
            if r is None:
                v, q, flags = None, Q.BAD_COMM_FAILURE, ["TIMEOUT"]
            else:
                v, q, flags = self._value(a, dtp, r)
                if q == Q.GOOD and dtp == "int" and isinstance(v, float):
                    v = round(v)
            out.append({"v": v, "q": q, **({"f": flags} if flags else {}), "ts": now_iso(), **({"t": t} if t else {"address": a})})
        return {"values": out}

    async def diagnostics(self) -> dict:
        return {**self.stats, "devices": {k: {"state": self.states.get(k), "base_address": d.base, "models": [m for m, _, _ in d.models]} for k, d in self.devs.items()}}


class _MapChanged(ConnectorError):
    def __init__(self, message: str):
        super().__init__("PROTOCOL_ERROR", message)


def _has_sf(mid: int, path: str) -> bool:
    g = S.MODELS[str(mid)]["g"]
    parts = path.split(".")
    for part in parts[:-1]:
        name = S.PATH_RE.match(part).group(1)
        g = next(s for s in g.get("g", []) if s["n"] == name)
    p = next((q for q in g["p"] if q[0] == parts[-1]), None)
    return bool(p and p[3])
