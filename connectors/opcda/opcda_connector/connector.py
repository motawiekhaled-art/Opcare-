"""OPC Classic connector (spec OSS-DAQ-CON-001 section 15.36): OPC Data Access 2.05a / 3.0 and OPC Historical Data
Access 1.20 servers over COM, built on opcare_connector_sdk and Opcare's own COM client (com.py).

OPC Classic needs Windows (COM/DCOM). The connector therefore runs inside the Opcare OPC Classic bridge: a small
Windows service on the OPC server's computer (or a computer with DCOM access to it) that joins the site as its own
edge node (spec 6 rule 9, `edge_id`) and talks to the site's broker over MQTT/TLS.

DA points (`source: "da"`, the default) are read every scan from one OPC group (cache reads, or device reads when
`read_source` is "device") with the server's own time stamp and quality. HDA points (`source: "hda"`) are read with
ReadRaw from the last time stamp the connector has (kept in /data), so history is back-filled after an outage (up to
`hda_backfill_h`) and published as records.

Read-only (spec 12 and 15.36): groups, items, synchronous reads, browsing, properties and status; HDA item handles,
ReadRaw and browsing. No Write, WriteVQT, HDA insert / replace / delete or annotations.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import random
import time

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso

from .backend import ComBackend, executor_for

DA, HDA = "da", "hda"


def iso(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{t.microsecond // 1000:03d}Z"


def opc_quality(q: int) -> int:
    q &= 0xFC
    if q in Q.ALL:
        return q
    return 24 if q == 8 else 12 if q == 16 else 192 if q >= 192 else 64 if q >= 64 else 0


def to_type(v, data_type: str):
    if v is None:
        raise TypeError
    if isinstance(v, (list, tuple)):
        raise TypeError
    if data_type == "string":
        return v.isoformat() if isinstance(v, dt.datetime) else str(v)
    if data_type == "bool":
        if isinstance(v, str):
            raise TypeError
        return bool(v)
    if isinstance(v, (str, dt.datetime)):
        raise TypeError
    if data_type in ("int", "enum"):
        if isinstance(v, float) and not v.is_integer():
            raise TypeError
        return int(v)
    return float(v)


class OpcdaConnector(Connector):
    type = "opcda"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self, backend_factory=None):
        """backend_factory(connection, guard) -> backend; default ComBackend (Windows)."""
        self.factory = backend_factory or ComBackend
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.task: asyncio.Task | None = None
        self.hda_task: asyncio.Task | None = None
        self.backend = None
        self.executor = None
        self.states: dict[str, str] = {}
        self.handles: dict[str, int | None] = {}                # tag -> DA server handle
        self.errors: dict[str, str] = {}
        self.hda_handles: dict[str, int | None] = {}
        self.marks: dict[str, str] = {}
        self.server: dict = {}
        self.stats = {"cycles": 0, "reads": 0, "values": 0, "hda_reads": 0, "hda_values": 0, "reconnects": 0}

    # ---------------------------------------------------------------- configuration
    def devices(self, config: dict) -> list[str]:
        return [DA] + ([HDA] if config["connection"].get("hda_progid") or config["connection"].get("hda_clsid") else [])

    def device_of(self, address: dict) -> str:
        return address.get("source", DA)

    async def validate(self, config: dict) -> list[str]:
        c, errs = config["connection"], []
        if not (c.get("server_progid") or c.get("server_clsid")):
            errs.append("give the OPC DA server's ProgID (e.g. Matrikon.OPC.Simulation.1) or CLSID")
        if c.get("host") and not c.get("server_clsid") and c["host"].lower() not in ("localhost", "127.0.0.1", "."):
            errs.append("a remote OPC server (DCOM) needs its CLSID: the ProgID is only known on its own computer")
        has_hda = bool(c.get("hda_progid") or c.get("hda_clsid"))
        for p in config["points"]:
            if p["address"].get("source") == HDA and not has_hda:
                errs.append(f"{p['tag_id']}: an HDA point needs the historian (hda_progid)")
        return errs

    def _blocked(self, request: str) -> None:
        if self.sink:
            self.sink.event("guard.blocked", "critical", f"Blocked OPC Classic {request}", attrs={"request": request})

    def _guard(self):
        return ReadOnlyGuard("opcda", ALLOW["opcda"], on_block=self._blocked)

    async def run(self, fn, *args):
        return await asyncio.get_running_loop().run_in_executor(self.executor, fn, *args)

    # ---------------------------------------------------------------- lifecycle
    def _marks_file(self):
        return self.state_file(f"opcda-{self.config.get('source_id', 'source')}.json")

    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        try:
            self.marks = json.loads(self._marks_file().read_text()).get("marks", {})
        except (OSError, ValueError):
            self.marks = {}
        self.task = asyncio.create_task(self._loop())

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        return False                                             # re-create the group with the new item set

    async def stop(self) -> None:
        for t in (self.task, self.hda_task):
            if t:
                t.cancel()
        await asyncio.gather(*[t for t in (self.task, self.hda_task) if t], return_exceptions=True)
        await self._close()
        self._save()

    async def _close(self) -> None:
        if self.backend is not None:
            try:
                await self.run(self.backend.close)
            except Exception:                                    # noqa: BLE001
                pass
        if self.executor:
            self.executor.shutdown(wait=False)
        self.backend = self.executor = None

    def _save(self) -> None:
        try:
            self._marks_file().write_text(json.dumps({"marks": self.marks}))
        except OSError:
            pass

    def _state(self, dev: str, state: str, exc=None) -> None:
        if self.states.get(dev) != state:
            self.states[dev] = state
            self.sink.device_state(dev, state, exc)

    async def _open(self, config: dict):
        backend = self.factory(config["connection"], self._guard())
        self.backend, self.executor = backend, executor_for(backend)
        return backend

    async def _loop(self) -> None:
        delay = 1.0
        while True:
            try:
                await self._session()
            except ConnectorError as exc:
                for d in self.devices(self.config):
                    self._state(d, "unreachable", exc)
                if self.hda_task:
                    self.hda_task.cancel()
                    self.hda_task = None
                await self._close()
                self.stats["reconnects"] += 1
                await asyncio.sleep(delay * random.uniform(0.8, 1.2))
                delay = min(delay * 2, 120.0)
                continue
            delay = 1.0

    async def _session(self) -> None:
        c = self.config["connection"]
        acq = self.config.get("acquisition") or {}
        scan = acq.get("default_scan_ms", 1000)
        b = await self._open(self.config)
        self.server = await self.run(b.da_connect, int(c.get("update_rate_ms", scan)))
        pts = [p for p in self.table.by_device(DA) if p.enabled]
        res = await self.run(b.da_add, [(p.address["item_id"], p.address.get("access_path", "")) for p in pts])
        self.handles, self.errors = {}, {}
        for p, (h, err, _vt, rights) in zip(pts, res):
            if h is None:
                self.errors[p.tag_id] = err or "rejected"
                self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, flags=["NOT_FOUND"])
            elif rights and not rights & 1:
                self.errors[p.tag_id] = "not readable"
                self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, flags=["ACCESS_DENIED"])
            else:
                self.handles[p.tag_id] = h
        if self.server.get("state") not in (None, "running"):
            self.sink.event("opcda.server_state", "medium", f"OPC server state: {self.server['state']}", attrs={"state": self.server["state"]})
        self._state(DA, "connected")
        if HDA in self.devices(self.config) and any(p.enabled for p in self.table.by_device(HDA)):
            self.hda_task = asyncio.create_task(self._hda_loop())
        last_status = time.monotonic()
        while True:
            t0 = time.monotonic()
            await self._read_da(c.get("read_source", "cache") == "device")
            if time.monotonic() - last_status > 30:
                st = await self.run(b.da_status)
                if st.get("state") != self.server.get("state"):
                    self.sink.event("opcda.server_state", "medium" if st.get("state") != "running" else "low",
                                    f"OPC server state: {st.get('state')}", attrs={"state": st.get("state")})
                self.server.update(st)
                last_status = time.monotonic()
            self.stats["cycles"] += 1
            await asyncio.sleep(max(0.05, scan / 1000 - (time.monotonic() - t0)))

    async def _read_da(self, device: bool) -> None:
        tags = [t for t, h in self.handles.items() if h is not None]
        if not tags:
            return
        res = await self.run(self.backend.da_read, [self.handles[t] for t in tags], device)
        self.stats["reads"] += 1
        self.sink.device_ok(DA)
        for t, (v, qw, ts, err) in zip(tags, res):
            p = self.table.points.get(t)
            if p is None:
                continue
            stamp = iso(ts) if isinstance(ts, dt.datetime) and ts.year > 1990 else now_iso()
            if err:
                self.sink.value(t, None, Q.BAD, ts=stamp, flags=["READ_ERROR"])
                continue
            q = opc_quality(qw)
            if v is None:
                self.sink.value(t, None, q if Q.is_bad(q) else Q.BAD, ts=stamp, flags=["NO_VALUE"])
                continue
            try:
                self.sink.value(t, to_type(v, p.data_type), q, ts=stamp)
                self.stats["values"] += 1
            except (TypeError, ValueError):
                self.sink.value(t, None, Q.BAD_CONFIG_ERROR, ts=stamp, flags=["TYPE_MISMATCH"])

    async def _hda_loop(self) -> None:
        c = self.config["connection"]
        b = self.backend
        try:
            st = await self.run(b.hda_connect)
            self.server["historian"] = st
            pts = [p for p in self.table.by_device(HDA) if p.enabled]
            res = await self.run(b.hda_handles, [p.address["item_id"] for p in pts])
            handles = {}
            for p, (h, err) in zip(pts, res):
                if h is None:
                    self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, flags=["NOT_FOUND"])
                else:
                    handles[p.tag_id] = h
            self._state(HDA, "connected")
            period = c.get("hda_scan_ms", 60000) / 1000
            while True:
                await self._read_hda(handles)
                self.sink.device_ok(HDA)
                await asyncio.sleep(period)
        except ConnectorError as exc:
            self._state(HDA, "unreachable", exc)
        except asyncio.CancelledError:
            pass

    async def _read_hda(self, handles: dict[str, int]) -> None:
        c = self.config["connection"]
        now = dt.datetime.now(dt.timezone.utc)
        horizon = now - dt.timedelta(hours=c.get("hda_backfill_h", 24))
        maxv = c.get("hda_max_values", 10000)
        for tag, h in handles.items():
            p = self.table.points.get(tag)
            if p is None:
                continue
            mark = self.marks.get(tag)
            start = max(horizon, dt.datetime.fromisoformat(mark.replace("Z", "+00:00")) + dt.timedelta(milliseconds=1)) if mark else horizon
            for _ in range(c.get("hda_max_requests", 20)):
                rows, err, more = (await self.run(self.backend.hda_read_raw, [h], start, now, maxv))[0]
                self.stats["hda_reads"] += 1
                if err:
                    if "no data" not in err:
                        self.sink.value(tag, None, Q.BAD, flags=["READ_ERROR"])
                    break
                last = None
                for ts, v, qd in rows:
                    if ts is None or (mark and iso(ts) <= mark):
                        continue
                    q = opc_quality(qd & 0xFFFF)
                    try:
                        val = to_type(v, p.data_type) if v is not None else None
                    except (TypeError, ValueError):
                        self.sink.value(tag, None, Q.BAD_CONFIG_ERROR, ts=iso(ts), flags=["TYPE_MISMATCH"], record=True)
                        continue
                    self.sink.value(tag, val, q if val is not None else Q.BAD, ts=iso(ts), record=True)
                    self.stats["hda_values"] += 1
                    last = ts
                if last is not None:
                    self.marks[tag] = mark = iso(last)
                    start = last + dt.timedelta(milliseconds=1)
                if not more or last is None:
                    break
        self._save()

    # ---------------------------------------------------------------- admin operations
    async def _temp(self, config: dict, fn):
        """A short-lived backend (its own COM thread) for test, browse and read_now."""
        backend = self.factory(config["connection"], self._guard())
        ex = executor_for(backend)
        loop = asyncio.get_running_loop()
        try:
            return await fn(backend, lambda f, *a: loop.run_in_executor(ex, f, *a))
        finally:
            try:
                await loop.run_in_executor(ex, backend.close)
            except Exception:                                    # noqa: BLE001
                pass
            ex.shutdown(wait=False)

    async def test_connection(self, config: dict) -> dict:
        c = config["connection"]

        async def run(b, call):
            out = []
            t0 = time.monotonic()
            try:
                st = await call(b.da_connect, 1000)
                items = [p["address"]["item_id"] for p in config["points"] if p["address"].get("source", DA) == DA][:20]
                res = await call(b.da_add, [(i, "") for i in items]) if items else []
                bad = [f"{i}: {r[1]}" for i, r in zip(items, res) if r[0] is None]
                out.append({"id": DA, "ok": True, "latency_ms": round((time.monotonic() - t0) * 1000, 1),
                            "info": {**st, "server": c.get("server_progid") or c.get("server_clsid"), "items_checked": len(items),
                                     "items_rejected": bad[:10]}})
            except ConnectorError as exc:
                out.append({"id": DA, "ok": False, "error": exc.as_dict(), "latency_ms": round((time.monotonic() - t0) * 1000, 1)})
            if HDA in self.devices(config):
                t1 = time.monotonic()
                try:
                    st = await call(b.hda_connect)
                    out.append({"id": HDA, "ok": True, "latency_ms": round((time.monotonic() - t1) * 1000, 1),
                                "info": {**st, "server": c.get("hda_progid") or c.get("hda_clsid")}})
                except ConnectorError as exc:
                    out.append({"id": HDA, "ok": False, "error": exc.as_dict(), "latency_ms": round((time.monotonic() - t1) * 1000, 1)})
            return out
        try:
            return {"devices": await self._temp(config, run)}
        except ConnectorError as exc:
            return {"devices": [{"id": d, "ok": False, "error": exc.as_dict(), "latency_ms": 0} for d in self.devices(config)]}

    async def browse(self, args: dict) -> dict:
        """"" -> the DA server (and the historian); "da" / "da/<branch>/..." and "hda/..." -> branches and items."""
        cfg = args.get("config") or self.config
        path = (args.get("path") or "").strip("/")
        if not path:
            return {"items": [{"path": d, "name": ("OPC DA server " + (cfg["connection"].get("server_progid") or "")) if d == DA
                               else "OPC HDA historian " + (cfg["connection"].get("hda_progid") or ""), "kind": "folder", "has_children": True}
                              for d in self.devices(cfg)]}
        root, *rest = path.split("/")
        if root not in (DA, HDA):
            raise ConnectorError("ADDR_INVALID", f"unknown path '{path}'")

        async def run(b, call):
            if root == DA:
                await call(b.da_connect, 1000)
                tree = await call(b.da_browse, rest)
                leaves = tree["leaves"][:args.get("max_items", 500)]
                values = await call(b.da_read, [h for h, *_ in await call(b.da_add, [(i, "") for _, i in leaves])], False) if leaves else []
                props = {}
                for _, item in leaves[:50]:
                    props[item] = await call(b.da_properties, item)
            else:
                await call(b.hda_connect)
                tree = await call(b.hda_browse, rest)
                leaves, values, props = tree["leaves"][:args.get("max_items", 500)], [], {}
            items = [{"path": "/".join([path, br]), "name": br, "kind": "folder", "has_children": True} for br in tree["branches"]]
            for i, (name, item) in enumerate(leaves):
                v = values[i] if i < len(values) else None
                sample = v[0] if v and v[3] is None else None
                dtype = "bool" if isinstance(sample, bool) else "int" if isinstance(sample, int) else "string" if isinstance(sample, str) else "float"
                pr = props.get(item, {})
                items.append({"path": "/".join([path, name]), "name": name, "kind": "variable", "has_children": False, "data_type": dtype,
                              "address": {"item_id": item, **({"source": HDA} if root == HDA else {})},
                              "info": {**({"sample": str(sample)[:60]} if sample is not None else {}), **({"quality": opc_quality(v[1])} if v and v[3] is None else {}),
                                       **({"unit": str(pr["unit"])} if pr.get("unit") else {}), **({"description": str(pr["description"])} if pr.get("description") else {})}})
            return {"items": items}
        return await self._temp(cfg, run)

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
        da = [(t, a, d) for t, a, d in wanted if a.get("source", DA) == DA]

        async def run(b, call):
            await call(b.da_connect, 1000)
            res = await call(b.da_add, [(a["item_id"], a.get("access_path", "")) for _, a, _ in da])
            handles = [h for h, *_ in res]
            values = await call(b.da_read, [h for h in handles if h is not None], True)
            it = iter(values)
            out = []
            for (t, a, dtp), h in zip(da, handles):
                if h is None:
                    v, q, f, ts = None, Q.BAD_CONFIG_ERROR, ["NOT_FOUND"], now_iso()
                else:
                    raw, qw, tstamp, err = next(it)
                    ts = iso(tstamp) if tstamp else now_iso()
                    try:
                        v, q, f = (to_type(raw, dtp), opc_quality(qw), []) if not err and raw is not None else (None, Q.BAD, ["READ_ERROR"])
                    except (TypeError, ValueError):
                        v, q, f = None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"]
                out.append({"v": v, "q": q, "ts": ts, **({"f": f} if f else {}), **({"t": t} if t else {"address": a})})
            return out
        return {"values": await self._temp(cfg, run) if da else []}

    async def diagnostics(self) -> dict:
        return {**self.stats, "server": self.server, "items": len(self.handles), "rejected": dict(list(self.errors.items())[:20]),
                "hda_marks": dict(list(self.marks.items())[:20])}
