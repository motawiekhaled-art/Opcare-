"""WITSML 1.4.1.1 / 1.3.1.1 store connector (spec OSS-DAQ-CON-001 section 15.34), built on opcare_connector_sdk
and Opcare's own Store API client (store.py).

Reads drilling logs from a WITSML server (the rig contractor's, the mud logger's, or an aggregator's): each
configured log is a device; points name curve mnemonics. Time-indexed logs are read incrementally from the last row
the connector has (kept in /data), so rows missed while the server or the edge node was down are back-filled (up to
`backfill_h`) and published as records with the row's own time. Depth-indexed logs publish their newest row.

Read-only (spec 12 and 15.34): WMLS_GetVersion, WMLS_GetCap and WMLS_GetFromStore only.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import random
import time

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso

from . import store as S

INDEX = "@index"


def to_type(raw: str, data_type: str):
    raw = raw.strip()
    if raw == "":
        return None
    if data_type == "string":
        return raw
    if data_type == "bool":
        return raw.lower() in ("1", "true", "yes")
    v = float(raw)
    return int(v) if data_type in ("int", "enum") else v


class WitsmlConnector(Connector):
    type = "witsml"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.task: asyncio.Task | None = None
        self.states: dict[str, str] = {}
        self.headers: dict[str, S.LogHeader] = {}
        self.marks: dict[str, str] = {}
        self.store: S.Store | None = None
        self.server: dict = {}
        self.stats = {"cycles": 0, "rows": 0, "requests": 0, "partial": 0, "backfilled_rows": 0}

    # ---------------------------------------------------------------- configuration
    def devices(self, config: dict) -> list[str]:
        return [d["id"] for d in config["connection"]["devices"]]

    def device_of(self, address: dict) -> str:
        return address["device"]

    async def validate(self, config: dict) -> list[str]:
        errs, seen = [], {}
        ids = {d["id"] for d in config["connection"]["devices"]}
        for d in config["connection"]["devices"]:
            key = (d["uid_well"], d["uid_wellbore"], d["uid_log"])
            if key in seen:
                errs.append(f"{d['id']}: the same log as {seen[key]}")
            seen[key] = d["id"]
        for p in config["points"]:
            if p["address"]["device"] not in ids:
                errs.append(f"{p['tag_id']}: unknown device '{p['address']['device']}'")
        if config["connection"].get("username") and not config["connection"].get("password_ref"):
            errs.append("a user name needs its password (password_ref)")
        return errs

    def _store(self, config: dict) -> S.Store:
        c = config["connection"]
        pw = self.secret(c["password_ref"]) if c.get("password_ref") else None
        ca = str(self.secret_path(c["ca_ref"])) if c.get("ca_ref") else None
        timeout = (config.get("acquisition") or {}).get("request_timeout_ms", 30000) / 1000
        return S.Store(c["url"], c.get("username"), pw, ReadOnlyGuard("witsml", ALLOW["witsml"], on_block=self._blocked),
                       c.get("verify_tls", True), ca, timeout, c.get("version", "1.4.1.1"))

    def _blocked(self, request: str) -> None:
        if self.sink:
            self.sink.event("guard.blocked", "critical", f"Blocked WITSML {request}", attrs={"request": request})

    # ---------------------------------------------------------------- lifecycle
    def _marks_file(self):
        return self.state_file(f"witsml-{self.config.get('source_id', 'source')}.json")

    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        try:
            self.marks = json.loads(self._marks_file().read_text()).get("marks", {})
        except (OSError, ValueError):
            self.marks = {}
        self.store = self._store(config)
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
        self._save()

    def _save(self) -> None:
        try:
            self._marks_file().write_text(json.dumps({"marks": self.marks}))
        except OSError:
            pass

    def _state(self, dev: str, state: str, exc=None) -> None:
        if self.states.get(dev) != state:
            self.states[dev] = state
            self.sink.device_state(dev, state, exc)

    async def _loop(self) -> None:
        delay = 1.0
        while True:
            scan = (self.config.get("acquisition") or {}).get("default_scan_ms", 10000) / 1000
            t0 = time.monotonic()
            try:
                await self._cycle()
                self.stats["cycles"] += 1
                delay = 1.0
                wait = max(0.5, scan - (time.monotonic() - t0))
            except ConnectorError as exc:                     # the server itself
                for d in self.config["connection"]["devices"]:
                    self._state(d["id"], "unreachable", exc)
                wait = min(delay, scan) * random.uniform(0.8, 1.2)
                delay = min(delay * 2, 300.0)
            await asyncio.sleep(wait)

    async def header(self, store: S.Store, d: dict, fresh: bool = False) -> S.LogHeader:
        if not fresh and d["id"] in self.headers:
            return self.headers[d["id"]]
        _, root, _ = await asyncio.to_thread(store.get_from_store, "log", S.q_log_headers(d["uid_well"], d["uid_wellbore"], store.version, d["uid_log"]),
                                             "returnElements=header-only")
        hs = S.parse_log_headers(root)
        if not hs:
            raise ConnectorError("POINT_NOT_FOUND", f"log {d['uid_well']}/{d['uid_wellbore']}/{d['uid_log']} is not on the server")
        self.headers[d["id"]] = hs[0]
        return hs[0]

    async def read_rows(self, store: S.Store, d: dict, h: S.LogHeader, mnemonics: list[str], start: str | None) -> S.LogData:
        """GetFromStore from `start` (inclusive), following partial results (result 2) up to max_requests."""
        c = self.config.get("connection") or {}
        opts = f"returnElements=data-only;maxReturnNodes={c.get('max_rows', 10000)}"
        out = S.LogData([], [], [])
        for _ in range(c.get("max_requests", 20)):
            self.stats["requests"] += 1
            code, root, _ = await asyncio.to_thread(store.get_from_store, "log", S.q_log_data(h, mnemonics, start, store.version), opts)
            part = S.parse_log_data(root)
            if part.mnemonics and not out.mnemonics:
                out.mnemonics, out.units = part.mnemonics, part.units
            if part.rows:
                if out.rows and part.rows[0][0] == out.rows[-1][0]:
                    part.rows = part.rows[1:]                       # the start index is inclusive
                out.rows += part.rows
            if code != 2 or not part.rows:
                break
            self.stats["partial"] += 1
            start = out.rows[-1][0]
        return out

    @staticmethod
    def _after(h: S.LogHeader, idx: str, mark: str | None) -> bool:
        if mark is None:
            return True
        if h.time_indexed:
            a, b = S.parse_time(idx), S.parse_time(mark)
            return a is not None and (b is None or a > b)
        try:
            return float(idx) > float(mark)
        except ValueError:
            return idx > mark

    async def _cycle(self) -> None:
        store = self.store
        for d in self.config["connection"]["devices"]:
            pts = [p for p in self.table.by_device(d["id"]) if p.enabled]
            try:
                h = await self.header(store, d)
                mnems = sorted({p.address["mnemonic"] for p in pts if p.address["mnemonic"] != INDEX})
                mark = self.marks.get(d["id"])
                if h.time_indexed:
                    horizon = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=d.get("backfill_h", 24))
                    if mark is None or (S.parse_time(mark) or horizon) < horizon:
                        start = S.iso(horizon)
                    else:
                        start = mark
                else:
                    start = mark or (h.end or None)
                data = await self.read_rows(store, d, h, mnems, start)
            except ConnectorError as exc:
                if exc.code in ("CONN_REFUSED", "CONN_TIMEOUT", "TLS_FAILED", "AUTH_FAILED"):
                    raise
                self.headers.pop(d["id"], None)
                self._state(d["id"], "unreachable", exc)
                continue
            self._state(d["id"], "connected")
            self.sink.device_ok(d["id"])
            rows = [r for r in data.rows if r and self._after(h, r[0], mark)]
            if not rows:
                continue
            col = {m: i for i, m in enumerate(data.mnemonics)}
            backfill = len(rows) > 1
            publish = rows if h.time_indexed else rows[-1:]
            for r in publish:
                ts = S.iso(S.parse_time(r[0])) if h.time_indexed and S.parse_time(r[0]) else now_iso()
                for p in pts:
                    m = p.address["mnemonic"]
                    i = 0 if m == INDEX else col.get(m)
                    if i is None or i >= len(r):
                        self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, ts=ts, flags=["NOT_FOUND"], record=h.time_indexed)
                        continue
                    try:
                        v = to_type(r[i], p.data_type) if not (m == INDEX and h.time_indexed) else r[i]
                    except ValueError:
                        self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, ts=ts, flags=["TYPE_MISMATCH"], record=h.time_indexed)
                        continue
                    if v is None:
                        continue                                       # an empty cell: this curve has no value in the row
                    self.sink.value(p.tag_id, v, Q.GOOD, ts=ts, record=h.time_indexed)
            self.stats["rows"] += len(publish)
            if backfill:
                self.stats["backfilled_rows"] += len(publish) - 1
            self.marks[d["id"]] = rows[-1][0]
            self._save()

    # ---------------------------------------------------------------- admin operations
    async def test_connection(self, config: dict) -> dict:
        store = self._store(config)
        t0 = time.monotonic()
        try:
            version = await asyncio.to_thread(store.get_version)
            try:
                cap = await asyncio.to_thread(store.get_cap)
            except ConnectorError:
                cap = {}
        except ConnectorError as exc:
            return {"devices": [{"id": d["id"], "ok": False, "error": exc.as_dict(), "latency_ms": round((time.monotonic() - t0) * 1000, 1)}
                                for d in config["connection"]["devices"]]}
        out = []
        for d in config["connection"]["devices"]:
            t1 = time.monotonic()
            e = {"id": d["id"]}
            try:
                h = await self.header(store, d, fresh=True)
                e.update(ok=True, info={"server": cap.get("name") or "", "vendor": cap.get("vendor") or "", "versions": version,
                                        "log": h.name, "well": h.name_well, "wellbore": h.name_wellbore, "index_type": h.index_type,
                                        "index_curve": h.index_curve, "start": h.start, "end": h.end, "curves": len(h.curves),
                                        "growing": h.status == "true"})
            except ConnectorError as exc:
                e.update(ok=False, error=exc.as_dict())
            e["latency_ms"] = round((time.monotonic() - t1) * 1000, 1)
            out.append(e)
        return {"devices": out}

    async def browse(self, args: dict) -> dict:
        """"" -> configured logs and the server's wells; "well:<uid>" -> wellbores; "wellbore:<well>/<wellbore>" -> logs
        (to add); "<device>" -> the curves of a configured log."""
        cfg = args.get("config") or self.config
        store = self._store(cfg)
        path = args.get("path") or ""
        devs = cfg["connection"]["devices"]
        v = store.version
        if not path:
            items = [{"path": d["id"], "name": d.get("name") or d["id"], "kind": "folder", "has_children": True,
                      "info": {"uid_log": d["uid_log"]}} for d in devs]
            _, root, _ = await asyncio.to_thread(store.get_from_store, "well", S.q_wells(v), "returnElements=requested")
            for w in (root if root is not None else []):
                items.append({"path": f"well:{w.get('uid', '')}", "name": f"Well {S.text(w, 'name') or w.get('uid')}", "kind": "folder",
                              "has_children": True, "info": {"field": S.text(w, "field"), "operator": S.text(w, "operator"),
                                                             "status": S.text(w, "statusWell")}})
            return {"items": items}
        if path.startswith("well:"):
            uw = path[5:]
            _, root, _ = await asyncio.to_thread(store.get_from_store, "wellbore", S.q_wellbores(uw, v), "returnElements=requested")
            return {"items": [{"path": f"wellbore:{uw}/{b.get('uid', '')}", "name": f"Wellbore {S.text(b, 'name') or b.get('uid')}",
                               "kind": "folder", "has_children": True, "info": {"status": S.text(b, "statusWellbore"), "active": S.text(b, "isActive")}}
                              for b in (root if root is not None else [])]}
        if path.startswith("wellbore:"):
            uw, ub = path[9:].split("/", 1)
            _, root, _ = await asyncio.to_thread(store.get_from_store, "log", S.q_log_headers(uw, ub, v), "returnElements=header-only")
            known = {(d["uid_well"], d["uid_wellbore"], d["uid_log"]) for d in devs}
            items = []
            for h in S.parse_log_headers(root):
                entry = {"id": "".join(ch if ch.isalnum() else "-" for ch in (h.name or h.uid).lower()).strip("-")[:60] or "log",
                         "name": h.name or h.uid, "uid_well": h.uid_well, "uid_wellbore": h.uid_wellbore, "uid_log": h.uid}
                items.append({"path": f"{path}/{h.uid}", "name": f"{h.name or h.uid} ({h.index_type}, {len(h.curves)} curves)", "kind": "folder",
                              "has_children": False, "device_entry": entry,
                              "info": {"found": True, "known": (h.uid_well, h.uid_wellbore, h.uid) in known, "index_type": h.index_type,
                                       "start": h.start, "end": h.end, "curves": len(h.curves), "growing": h.status == "true"}})
            return {"items": items}
        d = next((x for x in devs if x["id"] == path), None)
        if d is None:
            raise ConnectorError("ADDR_INVALID", f"unknown device '{path}'")
        h = await self.header(store, d, fresh=True)
        last = {}
        try:
            data = await self.read_rows(store, d, h, [c.mnemonic for c in h.curves if c.mnemonic != h.index_curve], h.end or None)
            if data.rows:
                last = dict(zip(data.mnemonics, data.rows[-1]))
        except ConnectorError:
            pass
        items = []
        for c in h.curves:
            is_index = c.mnemonic == h.index_curve
            dtype = "string" if c.type_log_data in ("string", "date time") or (is_index and h.time_indexed) else \
                "int" if c.type_log_data in ("int", "long", "short", "byte") else "float"
            items.append({"path": f"{path}/{c.mnemonic}", "name": f"{c.mnemonic}{' (index)' if is_index else ''}", "kind": "variable",
                          "has_children": False, "data_type": dtype,
                          "address": {"device": path, "mnemonic": INDEX if is_index else c.mnemonic},
                          "info": {"description": c.description, **({"unit": c.unit} if c.unit else {}),
                                   **({"sample": last[c.mnemonic]} if c.mnemonic in last else {})}})
        return {"items": items}

    async def read_now(self, args: dict) -> dict:
        cfg = args.get("config") or self.config
        store = self._store(cfg)
        wanted = []
        for t in args.get("tag_ids") or []:
            p = self.table.points.get(t) if self.table else None
            if p is None:
                raise ConnectorError("POINT_NOT_FOUND", f"no point {t}")
            wanted.append((t, p.address, p.data_type))
        for a in args.get("addresses") or []:
            wanted.append((None, a["address"], a.get("data_type", "float")))
        out = []
        for t, a, dtype in wanted:
            v, q, f, ts = None, Q.BAD_COMM_FAILURE, [], now_iso()
            try:
                d = next(x for x in cfg["connection"]["devices"] if x["id"] == a["device"])
                h = await self.header(store, d)
                data = await self.read_rows(store, d, h, [a["mnemonic"]] if a["mnemonic"] != INDEX else [], h.end or None)
                if data.rows:
                    r = data.rows[-1]
                    i = 0 if a["mnemonic"] == INDEX else data.mnemonics.index(a["mnemonic"])
                    v, q = to_type(r[i], dtype), Q.GOOD
                    if h.time_indexed and S.parse_time(r[0]):
                        ts = S.iso(S.parse_time(r[0]))
                else:
                    q, f = Q.BAD_CONFIG_ERROR, ["NO_VALUE"]
            except (ConnectorError, StopIteration):
                pass
            except ValueError:
                q, f = Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"]
            out.append({"v": v, "q": q, "ts": ts, **({"f": f} if f else {}), **({"t": t} if t else {"address": a})})
        return {"values": out}

    async def diagnostics(self) -> dict:
        return {**self.stats, "store": self.store.stats if self.store else {}, "marks": dict(self.marks),
                "logs": {k: {"state": self.states.get(k), "index_type": h.index_type, "end": h.end} for k, h in self.headers.items()}}
