"""IO-Link connector (spec OSS-DAQ-CON-001 section 15.47): sensors and actuators on IO-Link masters, read over the
master's HTTP interface — the IO-Link Community's JSON REST API, or ifm's IoT Core. Each configured port is a device;
its process data are decoded with the device's IODD (uploaded as a secret), or by bit offset and type without one.
Acyclic parameters (ISDU index / subindex) and the port status can be read too.

Read-only (spec 12 rule 11): GET requests on JSON masters; on IoT Core masters only the read services getdata,
getdatamulti, gettree and iolreadacyclic. Process data out, parameters and port settings are never written.
"""
from __future__ import annotations

import asyncio
import random
import ssl
import time

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso
from opcare_connector_sdk.records import coerce

from . import iodd as I
from .masters import ONLINE, IotCoreMaster, JsonMaster, auth_headers

RAW_TYPES = {"uint": "UIntegerT", "int": "IntegerT", "float32": "Float32T", "bool": "BooleanT", "string": "StringT", "octets": "OctetStringT"}
STD_PARAMS = [(16, "Vendor name"), (18, "Product name"), (19, "Product ID"), (21, "Serial number"), (23, "Firmware revision"), (24, "Application-specific tag")]


class IoLinkConnector(Connector):
    type = "iolink"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.task: asyncio.Task | None = None
        self.master = None
        self.iodds: dict[str, I.Iodd] = {}
        self.state: dict[str, str] = {}
        self.last: dict[str, tuple] = {}
        self.pd: dict[str, tuple[bytes, bool, str]] = {}
        self.stats = {"polls": 0, "values": 0, "parameter_reads": 0, "errors": 0, "invalid": 0}
        self.guard = ReadOnlyGuard("iolink", ALLOW["iolink"])

    def devices(self, config: dict) -> list[str]:
        return [d["id"] for d in config["connection"]["devices"]]

    def device_of(self, address: dict) -> str:
        return address["device"]

    def _dev(self, did: str, config: dict | None = None) -> dict:
        return next(d for d in (config or self.config)["connection"]["devices"] if d["id"] == did)

    async def validate(self, config: dict) -> list[str]:
        errs = []
        c = config["connection"]
        ids = {d["id"] for d in c["devices"]}
        ports = [(d.get("master", 1), d["port"]) for d in c["devices"]]
        if len(set(ports)) != len(ports):
            errs.append("connection/devices: two devices on the same port")
        if c.get("auth") == "basic" and not (c.get("username") and c.get("password_ref")):
            errs.append("connection: auth 'basic' needs username and password_ref")
        parsed = {}
        for d in c["devices"]:
            if d.get("iodd_ref"):
                try:
                    parsed[d["id"]] = I.parse(self.secret(d["iodd_ref"]))
                except (I.IoddError, ConnectorError, OSError) as exc:
                    errs.append(f"connection/devices/{d['id']}: IODD: {getattr(exc, 'message', exc)}")
        for p in config["points"]:
            a, t = p["address"], p["tag_id"]
            if a["device"] not in ids:
                errs.append(f"{t}: unknown device '{a['device']}'")
                continue
            if "item" in a and "index" not in a:
                dd = parsed.get(a["device"])
                if dd is None and not any(x.get("iodd_ref") for x in c["devices"] if x["id"] == a["device"]):
                    errs.append(f"{t}: item '{a['item']}' needs an IODD for device '{a['device']}' (or give bit_offset and type)")
                elif dd is not None and dd.item(a["item"]) is None:
                    errs.append(f"{t}: the IODD of '{a['device']}' has no process data item '{a['item']}' (it has: "
                                f"{', '.join(i.name for i in dd.items())})")
        return errs

    # ---------------------------------------------------------------- lifecycle
    def _master(self, config: dict):
        c = config["connection"]
        ctx = None
        if str(c["url"]).startswith("https:"):
            ctx = ssl.create_default_context()
            t = c.get("tls") or {}
            if t.get("ca_cert_ref"):
                ctx.load_verify_locations(cadata=self.secret(t["ca_cert_ref"]))
            if t.get("insecure_skip_verify"):
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
        hdrs = auth_headers(c.get("username"), self.secret(c["password_ref"]).strip() if c.get("password_ref") else None) if c.get("auth") == "basic" else {}
        cls = IotCoreMaster if c.get("api", "json") == "iotcore" else JsonMaster
        return cls(c["url"], hdrs, ctx, c.get("timeout_ms", 5000) / 1000, self.guard)

    def _load_iodds(self, config: dict) -> None:
        self.iodds = {}
        for d in config["connection"]["devices"]:
            if d.get("iodd_ref"):
                self.iodds[d["id"]] = I.parse(self.secret(d["iodd_ref"]))

    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        self.guard = ReadOnlyGuard("iolink", ALLOW["iolink"], on_block=lambda r: sink.event(
            "guard.blocked", "critical", f"Blocked IO-Link {r}", attrs={"request": r}))
        self._load_iodds(config)
        self.master = self._master(config)
        self.task = asyncio.create_task(self._run())

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        return False

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None

    def _set_state(self, dev: str, state: str, exc=None) -> None:
        if self.state.get(dev) != state:
            self.state[dev] = state
            self.sink.device_state(dev, state, exc)
        elif state == "connected":
            self.sink.device_ok(dev)

    # ---------------------------------------------------------------- reading
    def _value(self, p, pd: bytes, valid: bool):
        a = p.address
        try:
            if "index" in a:
                raise AssertionError                              # parameters are read separately
            if "bit_offset" in a:
                dt = I.Datatype(RAW_TYPES[a.get("type", "uint")], int(a.get("bit_length", 32 if a.get("type") == "float32" else 1 if a.get("type") == "bool" else 8)),
                                int(a.get("bit_length", 8)) // 8)
                v = I.extract(pd, a["bit_offset"], dt)
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    v = v * a.get("gradient", 1) + a.get("offset", 0)
            else:
                dd = self.iodds.get(a["device"])
                it = dd.item(a["item"]) if dd else None
                if it is None:
                    return None, Q.BAD_CONFIG_ERROR, ["ITEM_NOT_FOUND"]
                v = I.decode_item(pd, it, names=p.data_type == "string")
        except I.IoddError:
            return None, Q.BAD_CONFIG_ERROR, ["PD_TOO_SHORT"]
        try:
            v = coerce(v, p.data_type)
        except (TypeError, ValueError):
            return None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"]
        return (v, Q.GOOD, []) if valid else (v, Q.UNCERTAIN, ["PD_INVALID"])

    def _emit(self, p, v, q, flags) -> None:
        self.last[p.tag_id] = (v, q, flags, now_iso())
        self.stats["values"] += 1
        self.sink.value(p.tag_id, v, q, flags=flags)

    async def _run(self) -> None:
        delay = 1.0
        params_due: dict[str, float] = {}
        while True:
            try:
                classes = self.table.scan_classes()
                due = {ms: time.monotonic() for ms in classes}
                while True:
                    now = time.monotonic()
                    for ms, pts in classes.items():
                        if now < due[ms]:
                            continue
                        due[ms] = now + ms / 1000
                        await self._poll(pts, params_due)
                    delay = 1.0
                    await asyncio.sleep(max(0.01, min(due.values()) - time.monotonic()))
            except (ConnectorError, Exception) as exc:                 # noqa: BLE001 — never let the loop die
                if not isinstance(exc, ConnectorError):
                    exc = ConnectorError("INTERNAL", f"{type(exc).__name__}: {exc}")
                self.stats["errors"] += 1
                for d in self.devices(self.config):
                    self._set_state(d, "unreachable", exc)
                await asyncio.sleep(delay * random.uniform(0.8, 1.2))
                delay = min(delay * 2, 60.0)

    async def _poll(self, pts, params_due: dict) -> None:
        pd_pts = [p for p in pts if "index" not in p.address and not p.address.get("status")]
        devs = sorted({p.address["device"] for p in pts})
        ports = [(self._dev(d).get("master", 1), self._dev(d)["port"]) for d in devs]
        res = await self.master.process_data(ports)
        self.stats["polls"] += 1
        status = {}
        for did, mp in zip(devs, ports):
            r = res.get(mp, {"status": "NOT_AVAILABLE", "valid": False, "pd": b""})
            status[did] = r["status"]
            if r["status"] == ONLINE:
                self._set_state(did, "connected")
                self.pd[did] = (r["pd"], r["valid"], r["status"])
                if not r["valid"]:
                    self.stats["invalid"] += 1
            else:
                self._set_state(did, "unreachable", ConnectorError("CONN_CLOSED", f"port {mp[1]}: {r['status']}" + (f" ({r['error']})" if r.get("error") else "")))
        for p in pts:
            did = p.address["device"]
            if p.address.get("status"):
                st = status.get(did, "NOT_AVAILABLE")
                self._emit(p, st if p.data_type == "string" else int(st == ONLINE), Q.GOOD, [])
                continue
            if status.get(did) != ONLINE:
                self._emit(p, None, Q.BAD_COMM_FAILURE, [status.get(did, "NOT_AVAILABLE")])
                continue
            if p in pd_pts:
                v, q, f = self._value(p, *self.pd[did][:2])
                self._emit(p, v, q, f)
            else:                                                  # an acyclic parameter, at its own scan rate
                if time.monotonic() < params_due.get(p.tag_id, 0):
                    continue
                params_due[p.tag_id] = time.monotonic() + p.scan_ms / 1000
                await self._parameter(p)

    def _param_value(self, did: str, a: dict, raw: bytes, data_type: str):
        dd = self.iodds.get(did)
        var = next((v for v in dd.variables.values() if v.index == a["index"]), None) if dd else None
        kind = a.get("type")
        if kind is None and var is not None and var.datatype is not None and var.datatype.kind != "RecordT":
            dt = var.datatype
        elif kind is None and (var is None or var.datatype is None):
            dt = I.Datatype("StringT" if data_type == "string" else "UIntegerT", len(raw) * 8, len(raw))
        elif kind is None:
            it = next((x for x in var.datatype.items if str(a.get("item", a.get("subindex", ""))) in (x.name, str(x.subindex))), None)
            if it is None:
                raise ConnectorError("ADDR_INVALID", f"parameter {a['index']} is a record: give its item")
            return I.decode_item(raw, it, names=data_type == "string")
        else:
            dt = I.Datatype(RAW_TYPES[kind], int(a.get("bit_length", len(raw) * 8)), len(raw))
        dt = I.Datatype(dt.kind, min(dt.bit_length or len(raw) * 8, len(raw) * 8), len(raw) if dt.kind in ("StringT", "OctetStringT") else dt.fixed_length,
                        dt.single_values)
        v = I.extract(raw, a.get("bit_offset", 0), dt)
        if data_type == "string" and dt.single_values and v in dt.single_values:
            v = dt.single_values[v]
        return v

    async def _parameter(self, p) -> None:
        a, did = p.address, p.address["device"]
        d = self._dev(did)
        try:
            raw = await self.master.parameter(d.get("master", 1), d["port"], a["index"], a.get("subindex", 0))
            self.stats["parameter_reads"] += 1
            v = self._param_value(did, a, raw, p.data_type)
            self._emit(p, coerce(v, p.data_type), Q.GOOD, [])
        except ConnectorError as exc:
            if exc.code in ("AUTH_FAILED", "CONN_REFUSED", "CONN_TIMEOUT", "TIMEOUT"):
                raise
            self._emit(p, None, Q.BAD_CONFIG_ERROR, ["PARAMETER_NOT_READ"])
        except (I.IoddError, TypeError, ValueError):
            self._emit(p, None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"])

    # ---------------------------------------------------------------- admin
    async def _tmp_master(self, config: dict):
        if config is self.config or config.get("connection") == self.config.get("connection"):
            return self.master or self._master(config)
        return self._master(config)

    async def test_connection(self, config: dict) -> dict:
        t0 = time.monotonic()
        m = await self._tmp_master(config)
        try:
            ident = await m.identification()
        except ConnectorError as exc:
            return {"devices": [{"id": d["id"], "ok": False, "latency_ms": round((time.monotonic() - t0) * 1000, 1), "error": exc.as_dict()}
                                for d in config["connection"]["devices"]]}
        lat = round((time.monotonic() - t0) * 1000, 1)
        devs = config["connection"]["devices"]
        res = await m.process_data([(d.get("master", 1), d["port"]) for d in devs])
        out = []
        for d in devs:
            r = res.get((d.get("master", 1), d["port"]), {})
            if r.get("status") != ONLINE:
                out.append({"id": d["id"], "ok": False, "latency_ms": lat, "error": {"code": "CONN_CLOSED",
                            "message": f"master {ident['product'] or '?'}: port {d['port']} is {r.get('status', 'NOT_AVAILABLE')}"}})
                continue
            info = {"master": f"{ident['vendor']} {ident['product']}".strip(), "api": ident["api"], "port": d["port"], "pd_bytes": len(r["pd"]),
                    "pd": r["pd"].hex(" ").upper()}
            try:
                di = await m.device_identification(d.get("master", 1), d["port"])
                info["device"] = f"{di.get('vendor') or ''} {di.get('product') or ''}".strip()
                info["ids"] = f"vendor {di.get('vendor_id')} / device {di.get('device_id')}"
                if d.get("iodd_ref"):
                    try:
                        dd = I.parse(self.secret(d["iodd_ref"]))
                        same = (str(dd.vendor_id), str(dd.device_id)) == (str(di.get("vendor_id")), str(di.get("device_id")))
                        info["iodd"] = f"{dd.product_name} — " + ("matches the device" if same else "does NOT match the device")
                        if same:
                            info["decoded"] = "; ".join(f"{k}={v:g}" if isinstance(v, float) else f"{k}={v}" for k, v in I.decode(r["pd"], dd).items())[:300]
                    except (I.IoddError, ConnectorError) as exc:
                        info["iodd"] = f"unreadable: {getattr(exc, 'message', exc)}"
            except ConnectorError as exc:
                info["device"] = f"identification not read ({exc.message})"
            if "does NOT match" in info.get("iodd", "") or info.get("iodd", "").startswith("unreadable"):
                out.append({"id": d["id"], "ok": False, "latency_ms": lat, "info": info, "error": {"code": "CFG_INVALID",
                            "message": f"port {d['port']}: the IODD {info['iodd']} ({info.get('ids', 'device ids not read')})"}})
                continue
            out.append({"id": d["id"], "ok": True, "latency_ms": lat, "info": info})
        return {"devices": out}

    async def browse(self, args: dict) -> dict:
        cfg = args.get("config") or self.config
        m = await self._tmp_master(cfg)
        path = args.get("path") or ""
        devs = cfg["connection"]["devices"]
        if not path:
            ports = await m.ports(1)
            items = []
            known = {(d.get("master", 1), d["port"]): d for d in devs}
            for prt in ports:
                d = known.get((1, prt["port"]))
                if d:
                    items.append({"path": d["id"], "name": d.get("name") or d["id"], "kind": "folder", "has_children": True,
                                  "info": {"port": prt["port"], "status": prt["status"], "alias": prt["alias"]}})
                elif prt["status"] == ONLINE:
                    items.append({"path": f"port:{prt['port']}", "name": f"Port {prt['port']} · {prt['alias'] or 'IO-Link device'} (not configured)",
                                  "kind": "folder", "has_children": False, "info": {"found": True, "port": prt["port"], "status": prt["status"]},
                                  "device_entry": {"id": (prt["alias"] or f"port-{prt['port']}").lower().replace("_", "-").replace(" ", "-")[:40], "port": prt["port"],
                                                   "name": prt["alias"] or f"Port {prt['port']}"}})
                else:
                    items.append({"path": f"port:{prt['port']}", "name": f"Port {prt['port']} · {prt['status']}", "kind": "object", "has_children": False,
                                  "info": {"port": prt["port"], "status": prt["status"]}})
            return {"items": items}
        d = next((x for x in devs if x["id"] == path), None)
        if d is None:
            raise ConnectorError("ADDR_INVALID", f"unknown device '{path}'")
        r = (await m.process_data([(d.get("master", 1), d["port"])]))[(d.get("master", 1), d["port"])]
        items = [{"path": f"{path}/status", "name": "Port status", "kind": "variable", "has_children": False, "data_type": "string",
                  "address": {"device": path, "status": True}, "info": {"sample": r["status"]}}]
        dd = None
        if d.get("iodd_ref"):
            dd = I.parse(self.secret(d["iodd_ref"]))
        if dd is not None:
            for it in dd.items():
                try:
                    v = I.decode_item(r["pd"], it, names=True) if r["pd"] else None
                except I.IoddError:
                    v = None
                dt = "bool" if it.datatype.kind == "BooleanT" else "string" if it.datatype.kind in ("StringT", "OctetStringT") or it.datatype.single_values else "float"
                items.append({"path": f"{path}/pd/{it.subindex}", "name": it.name, "kind": "variable", "has_children": False, "data_type": dt,
                              "address": {"device": path, "item": it.name}, "info": {**({"unit": it.unit} if it.unit else {}), "bits": f"{it.bit_offset}+{it.datatype.bit_length}",
                                                                                      "sample": v}})
        else:
            pd = r["pd"]
            for i in range(len(pd)):
                off = (len(pd) - 1 - i) * 8
                items.append({"path": f"{path}/pd/byte{i}", "name": f"Process data byte {i} (bits {off}–{off + 7})", "kind": "variable", "has_children": False,
                              "data_type": "float", "address": {"device": path, "bit_offset": off, "bit_length": 8, "type": "uint"}, "info": {"sample": pd[i]}})
        for idx, name in STD_PARAMS:
            items.append({"path": f"{path}/param/{idx}", "name": f"{name} (index {idx})", "kind": "variable", "has_children": False, "data_type": "string",
                          "address": {"device": path, "index": idx}, "info": {"acyclic": True}})
        for v in (dd.variables.values() if dd else []):
            if v.index > 63 and v.datatype is not None and v.datatype.kind != "RecordT":
                items.append({"path": f"{path}/param/{v.index}", "name": f"{v.name} (index {v.index})", "kind": "variable", "has_children": False,
                              "data_type": "string" if v.datatype.kind in ("StringT", "OctetStringT") else "float",
                              "address": {"device": path, "index": v.index}, "info": {"acyclic": True}})
        return {"items": items}

    async def read_now(self, args: dict) -> dict:
        out = []
        for t in args.get("tag_ids") or []:
            v = self.last.get(t)
            out.append({"t": t, "ts": v[3] if v else now_iso(), **({"v": v[0], "q": v[1], **({"f": v[2]} if v[2] else {})} if v else
                                                                  {"v": None, "q": Q.UNCERTAIN, "f": ["NOT_RECEIVED"]})})
        for a in args.get("addresses") or []:
            addr, dt = a["address"], a.get("data_type", "float")
            d = self._dev(addr["device"])
            try:
                if "index" in addr:
                    raw = await self.master.parameter(d.get("master", 1), d["port"], addr["index"], addr.get("subindex", 0))
                    v = coerce(self._param_value(addr["device"], addr, raw, dt), dt)
                    out.append({"address": addr, "v": v, "q": Q.GOOD, "ts": now_iso()})
                    continue
                r = (await self.master.process_data([(d.get("master", 1), d["port"])]))[(d.get("master", 1), d["port"])]
                if addr.get("status"):
                    out.append({"address": addr, "v": r["status"], "q": Q.GOOD, "ts": now_iso()})
                    continue
                if r["status"] != ONLINE:
                    out.append({"address": addr, "v": None, "q": Q.BAD_COMM_FAILURE, "f": [r["status"]], "ts": now_iso()})
                    continue
                fake = type("P", (), {"address": addr, "data_type": dt})()
                v, q, f = self._value(fake, r["pd"], r["valid"])
                out.append({"address": addr, "v": v, "q": q, **({"f": f} if f else {}), "ts": now_iso()})
            except ConnectorError as exc:
                out.append({"address": addr, "v": None, "q": Q.BAD_CONFIG_ERROR, "f": [exc.code], "ts": now_iso()})
        return {"values": out}

    async def diagnostics(self) -> dict:
        return {**self.stats, "api": self.config.get("connection", {}).get("api", "json"),
                "ports": {d: s for d, s in self.state.items()}, "iodds": {k: f"{v.vendor_name} {v.product_name}" for k, v in self.iodds.items()}}

