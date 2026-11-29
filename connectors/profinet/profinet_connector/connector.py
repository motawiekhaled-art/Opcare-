"""PROFINET connector (spec OSS-DAQ-CON-001 section 15.21): device discovery, presence, identification and
diagnosis — not process data. Built on opcare_connector_sdk and Opcare's own DCP and DCE/RPC code (dcp.py, rpc.py).

PROFINET cyclic I/O belongs to the IO controller that owns the devices (the PLC); reading it would mean being that
controller or tapping the network. This connector watches the devices instead, without an application relationship:

  DCP Identify   every identify_interval_s: which devices answer (by NameOfStation), their IP address, MAC, vendor,
                 device ID, type of station and role — 'online' turns false when a device stops answering
  Read Implicit  every scan: I&M0 (order number, serial, hardware and firmware revision) and the device's diagnosis
                 (channel, maintenance and qualified diagnosis), with events when a diagnosis appears or disappears

Process values of PROFINET devices are read from their controller: S7 through OPC UA, Logix through EtherNet/IP.

Read-only (spec 12 and 15.21): DCP Identify and Get, RPC Read Implicit. No DCP Set (name, IP, blink, reset), no
Connect / Write / Control, nothing that could take a device away from its controller.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso

from . import dcp as D
from . import rpc as R

DCP_VALUES = {"online": "bool", "name_of_station": "string", "ip_address": "string", "mac_address": "string", "vendor_id": "int",
              "device_id": "int", "vendor": "string", "type_of_station": "string", "device_role": "string"}
IM_VALUES = {"order_id": "string", "serial_number": "string", "hardware_revision": "int", "software_revision": "string",
             "revision_counter": "int", "profile_id": "int"}
DIAG_VALUES = {"diagnosis_count": "int", "diagnosis_active": "bool", "maintenance_required": "bool", "diagnosis_text": "string"}
VALUES = {**DCP_VALUES, **IM_VALUES, **DIAG_VALUES}


@dataclass
class Dev:
    id: str
    conf: dict
    found: D.Device | None = None
    missed: int = 0
    state: str = "connecting"
    im: dict = field(default_factory=dict)          # (slot, subslot) -> I&M0
    im_at: float | None = None                      # monotonic time of the last I&M0 read (None: never)
    diag: dict = field(default_factory=dict)        # key -> Diagnosis
    diag_ok: bool = False
    diag_index: int = R.DIAG_DEVICE
    rpc_error: str | None = None


class ProfinetConnector(Connector):
    type = "profinet"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.link: D.Link | None = None
        self.rpc: R.RpcClient | None = None
        self.devs: dict[str, Dev] = {}
        self.last_identify: list[D.Device] = []
        self.tasks: list[asyncio.Task] = []
        self.lock = asyncio.Lock()
        self.identified = asyncio.Event()
        self.stats = {"identifies": 0, "answers": 0, "rpc_reads": 0, "rpc_failures": 0, "diagnosis_events": 0}

    # ---------------------------------------------------------------- configuration
    def device_of(self, address: dict) -> str:
        return address["device"]

    def devices(self, config: dict) -> list[str]:
        return [d["id"] for d in config["connection"]["devices"]]

    async def validate(self, config: dict) -> list[str]:
        errs, ids, names, seen = [], set(), {}, {}
        for d in config["connection"]["devices"]:
            if d["id"] in ids:
                errs.append(f"connection/devices: device id '{d['id']}' is used twice")
            ids.add(d["id"])
            n = d["name_of_station"].lower()
            if n in names:
                errs.append(f"connection/devices: {d['id']} and {names[n]} have the same NameOfStation '{d['name_of_station']}'")
            names[n] = d["id"]
        for p in config["points"]:
            a = p["address"]
            if a["device"] not in ids:
                errs.append(f"{p['tag_id']}: unknown device '{a['device']}'")
            want = VALUES[a["value"]]
            if want == "string" and p["data_type"] != "string":
                errs.append(f"{p['tag_id']}: {a['value']} is text: use data type 'string'")
            if ("slot" in a or "subslot" in a) and a["value"] not in IM_VALUES and a["value"] not in DIAG_VALUES:
                errs.append(f"{p['tag_id']}: slot / subslot apply to I&M and diagnosis values only")
            key = (a["device"], a["value"], a.get("slot"), a.get("subslot"), p["data_type"])
            if key in seen:
                errs.append(f"{p['tag_id']}: the same value is already tag {seen[key]}")
            seen[key] = p["tag_id"]
        return errs

    def _blocked(self, request: str) -> None:
        if self.sink:
            self.sink.event("guard.blocked", "critical", f"Blocked PROFINET {request}", attrs={"request": request})

    def _guard(self) -> ReadOnlyGuard:
        return ReadOnlyGuard("profinet", ALLOW["profinet"], on_block=self._blocked)

    def _open_link(self, conn: dict) -> D.Link:
        try:
            return D.open_link(conn["interface"])
        except D.DcpError as exc:
            raise ConnectorError("CONN_REFUSED", str(exc)) from None

    def _rpc(self, conn: dict) -> R.RpcClient:
        return R.RpcClient(self._guard(), conn.get("rpc_port", R.PORT), conn.get("rpc_timeout_ms", 2000) / 1000, conn.get("rpc_retries", 1))

    async def _identify(self, link: D.Link, conn: dict, name: str | None = None) -> list[D.Device]:
        self._guard().check("DCP_IDENTIFY")
        async with self.lock:
            return await D.identify_all(link, conn.get("identify_timeout_s", 2.0), name)

    # ---------------------------------------------------------------- lifecycle
    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        conn = config["connection"]
        self.link = self._open_link(conn)
        self.rpc = self._rpc(conn)
        await self.rpc.open()
        for d in conn["devices"]:
            self.devs[d["id"]] = Dev(d["id"], d)
        self.tasks = [asyncio.create_task(self._identify_loop()), asyncio.create_task(self._poll_loop())]

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        if config.get("connection") != self.config.get("connection") or (config.get("acquisition") or {}) != (self.config.get("acquisition") or {}):
            return False
        self.config, self.table = config, table
        for dev in self.devs.values():
            self._publish(dev)
        return True

    async def stop(self) -> None:
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        if self.rpc:
            self.rpc.close()
        if self.link:
            self.link.close()

    def _points(self, dev: Dev):
        if self.table is None:                                           # a browse before any configuration
            return []
        return [p for p in self.table.points.values() if p.address["device"] == dev.id]

    async def _identify_loop(self) -> None:
        conn = self.config["connection"]
        while True:
            try:
                found = await self._identify(self.link, conn)
            except ConnectorError:
                found = []
            self.stats["identifies"] += 1
            self.stats["answers"] += len(found)
            self.last_identify = found
            by_name = {f.name_of_station.lower(): f for f in found}
            for dev in self.devs.values():
                f = by_name.get(dev.conf["name_of_station"].lower())
                if f:
                    came_back = dev.found is None or dev.found.mac != f.mac
                    dev.found, dev.missed = f, 0
                    if came_back:
                        dev.im_at = None                                 # read identification again
                    self._set_state(dev, "connected")
                else:
                    dev.missed += 1
                    if dev.missed >= conn.get("missed_identifies", 2) or dev.found is None:
                        if dev.state != "unreachable":
                            self._set_state(dev, "unreachable", ConnectorError("CONN_TIMEOUT",
                                            f"'{dev.conf['name_of_station']}' does not answer DCP Identify on {conn['interface']}"))
                        dev.found = None
                self._publish(dev)
            self.identified.set()
            await asyncio.sleep(conn.get("identify_interval_s", 30))

    async def _poll_loop(self) -> None:
        scan = (self.config.get("acquisition") or {}).get("default_scan_ms", 10000) / 1000
        await self.identified.wait()
        while True:
            for dev in self.devs.values():
                if dev.found and self._needs_rpc(dev):
                    await self._read_records(dev)
                    self._publish(dev)
            await asyncio.sleep(scan)

    def _needs_rpc(self, dev: Dev) -> bool:
        wants = {p.address["value"] for p in self._points(dev)}
        return bool(wants & (set(IM_VALUES) | set(DIAG_VALUES))) or self.config["connection"].get("diagnosis_events", True)

    def _ip(self, dev: Dev) -> str | None:
        return dev.conf.get("ip") or (dev.found.ip if dev.found and dev.found.ip and dev.found.ip != "0.0.0.0" else None)

    async def _read_records(self, dev: Dev) -> None:
        ip, f = self._ip(dev), dev.found
        if not ip:
            dev.rpc_error = "the device has no IP address yet (its controller assigns it)"
            return
        try:
            im_slots = {(0, 1)} | {(p.address.get("slot", 0), p.address.get("subslot", 1)) for p in self._points(dev) if p.address["value"] in IM_VALUES}
            if dev.im_at is None or time.monotonic() - dev.im_at > 600:
                for slot, sub in sorted(im_slots):
                    try:
                        dev.im[(slot, sub)] = R.parse_im0(await self.rpc.read(ip, f.vendor_id, f.device_id, f.instance, R.IM0, slot, sub))
                    except R.RpcError as exc:
                        if exc.status:
                            dev.im[(slot, sub)] = {"error": str(exc)}
                        else:
                            raise
                dev.im_at = time.monotonic()
            await self._read_diagnosis(dev, ip, f)
            dev.rpc_error = None
            self.stats["rpc_reads"] += 1
        except R.RpcError as exc:
            dev.rpc_error = str(exc)
            dev.diag_ok = False
            self.stats["rpc_failures"] += 1

    async def _read_diagnosis(self, dev: Dev, ip: str, f: D.Device) -> None:
        try:
            raw = await self.rpc.read(ip, f.vendor_id, f.device_id, f.instance, dev.diag_index, 0, 0)
        except R.RpcError as exc:
            if exc.status and dev.diag_index == R.DIAG_DEVICE:          # no device-wide record: API 0's record instead
                dev.diag_index = R.DIAG_API
                raw = await self.rpc.read(ip, f.vendor_id, f.device_id, f.instance, R.DIAG_API, 0, 0)
            else:
                raise
        now = {d.key: d for d in R.parse_diagnosis(raw)}
        if dev.diag_ok or dev.diag:
            for k in now.keys() - dev.diag.keys():
                self._diag_event(dev, now[k], True)
            for k in dev.diag.keys() - now.keys():
                self._diag_event(dev, dev.diag[k], False)
        elif now:
            for d in now.values():                                       # present at the first read
                self._diag_event(dev, d, True)
        dev.diag, dev.diag_ok = now, True

    def _diag_event(self, dev: Dev, d: R.Diagnosis, appears: bool) -> None:
        self.stats["diagnosis_events"] += 1
        sev = ("high" if d.maintenance == "fault" else "medium" if d.maintenance in ("maintenance demanded",) else "low") if appears else "info"
        self.sink.event("profinet.diagnosis", sev, f"{dev.conf['name_of_station']} {d.text} {'appears' if appears else 'is gone'}"
                        + ("" if d.maintenance == "fault" else f" ({d.maintenance})"), device=dev.id,
                        attrs={"slot": d.slot, "subslot": d.subslot, "channel": d.channel, "error_type": d.error_type,
                               "maintenance": d.maintenance, "appears": appears})

    def _set_state(self, dev: Dev, state: str, exc: ConnectorError | None = None) -> None:
        if state != dev.state:
            dev.state = state
            self.sink.device_state(dev.id, state, exc)

    # ---------------------------------------------------------------- values
    def _value(self, dev: Dev, a: dict):
        """-> (value, quality, flags)."""
        v, f = a["value"], dev.found
        if v == "online":
            return f is not None, Q.GOOD, []
        if f is None:
            return None, Q.BAD_COMM_FAILURE, []
        if v in DCP_VALUES:
            return {"name_of_station": f.name_of_station, "ip_address": f.ip, "mac_address": f.mac, "vendor_id": f.vendor_id,
                    "device_id": f.device_id, "vendor": f.vendor, "type_of_station": f.type_of_station,
                    "device_role": ", ".join(f.roles)}[v], Q.GOOD, []
        if dev.rpc_error and not (v in IM_VALUES and (a.get("slot", 0), a.get("subslot", 1)) in dev.im):
            return None, Q.BAD_COMM_FAILURE, ["RPC_NO_ANSWER"]
        if v in IM_VALUES:
            im = dev.im.get((a.get("slot", 0), a.get("subslot", 1)))
            if im is None:
                return None, Q.UNCERTAIN, ["NOT_READ_YET"]
            if "error" in im:
                return None, Q.BAD_CONFIG_ERROR, ["NOT_FOUND"]
            return im[v], Q.GOOD, []
        if not dev.diag_ok:
            return None, Q.UNCERTAIN, ["NOT_READ_YET"]
        ds = [d for d in dev.diag.values() if ("slot" not in a or d.slot == a["slot"]) and ("subslot" not in a or d.subslot == a["subslot"])]
        if v == "diagnosis_count":
            return len(ds), Q.GOOD, []
        if v == "diagnosis_active":
            return any(d.maintenance == "fault" for d in ds), Q.GOOD, []
        if v == "maintenance_required":
            return any(d.maintenance != "fault" for d in ds), Q.GOOD, []
        return "; ".join(d.text for d in ds), Q.GOOD, []

    def _publish(self, dev: Dev) -> None:
        ts = now_iso()
        for p in self._points(dev):
            v, q, flags = self._value(dev, p.address)
            if q == Q.GOOD and p.data_type == "string" and not isinstance(v, str):
                v = str(v)
            elif q == Q.GOOD and p.data_type in ("int", "enum") and isinstance(v, bool):
                v = int(v)
            elif q == Q.GOOD and p.data_type == "float" and isinstance(v, (int, bool)):
                v = float(v)
            self.sink.value(p.tag_id, v, q, ts=ts, flags=flags)

    # ---------------------------------------------------------------- admin operations
    async def _with_link(self, config: dict, fn):
        if self.link and config.get("connection", {}).get("interface") == self.config.get("connection", {}).get("interface"):
            return await fn(self.link, self.rpc)
        link = self._open_link(config["connection"])
        rpc = self._rpc(config["connection"])
        try:
            await rpc.open()
            return await fn(link, rpc)
        finally:
            rpc.close()
            link.close()

    async def test_connection(self, config: dict) -> dict:
        conn = config["connection"]

        async def fn(link, rpc):
            t0 = time.monotonic()
            found = {d.name_of_station.lower(): d for d in await self._identify(link, conn)}
            out = []
            for d in conn["devices"]:
                f = found.get(d["name_of_station"].lower())
                if f is None:
                    names = ", ".join(sorted(x.name_of_station for x in found.values() if x.name_of_station)[:8]) or "none"
                    unnamed = sum(1 for x in found.values() if not x.name_of_station)
                    names += f"; {unnamed} without a name" if unnamed else ""
                    out.append({"id": d["id"], "ok": False, "latency_ms": round((time.monotonic() - t0) * 1000, 1),
                                "error": {"code": "CONN_TIMEOUT", "message": f"'{d['name_of_station']}' does not answer DCP Identify on "
                                                                             f"{conn['interface']} (devices that answered: {names})"}})
                    continue
                info = {"ip": f.ip, "mac": f.mac, "vendor": f.vendor, "device_id": f"0x{f.device_id:04x}", "type_of_station": f.type_of_station,
                        "role": ", ".join(f.roles)}
                ip = d.get("ip") or f.ip
                try:
                    im = R.parse_im0(await rpc.read(ip, f.vendor_id, f.device_id, f.instance, R.IM0, 0, 1))
                    info.update(order_id=im["order_id"], serial_number=im["serial_number"], software_revision=im["software_revision"])
                    diag = None
                    for index in (R.DIAG_DEVICE, R.DIAG_API):              # as the running source: the device record, else API 0's
                        try:
                            diag = R.parse_diagnosis(await rpc.read(ip, f.vendor_id, f.device_id, f.instance, index, 0, 0))
                            break
                        except R.RpcError as exc:
                            info["diagnosis"] = f"not readable ({exc})"
                            if not exc.status:
                                break
                    if diag is not None:
                        info["diagnosis"] = [x.text for x in diag] or "none"
                except R.RpcError as exc:
                    info["identification"] = f"not readable ({exc})"
                out.append({"id": d["id"], "ok": True, "latency_ms": round((time.monotonic() - t0) * 1000, 1), "info": info})
            return {"devices": out}
        return await self._with_link(config, fn)

    async def browse(self, args: dict) -> dict:
        """'' -> the configured devices and every device that answers DCP Identify (new ones with device_entry);
        a device -> the values it offers, with samples."""
        cfg = args.get("config") or self.config
        if not cfg:
            raise ConnectorError("CFG_INVALID", "no configuration to browse")
        conn, path = cfg["connection"], str(args.get("path") or "")
        configured = {d["id"]: d for d in conn["devices"]}

        async def fn(link, rpc):
            found = await self._identify(link, conn)
            by_name = {f.name_of_station.lower(): f for f in found}
            if not path:
                items, known = [], set()
                for d in configured.values():
                    f = by_name.get(d["name_of_station"].lower())
                    known.add(d["name_of_station"].lower())
                    items.append({"path": d["id"], "name": d.get("name") or d["name_of_station"], "kind": "folder", "has_children": True,
                                  "info": {"name_of_station": d["name_of_station"], "online": f is not None,
                                           **({"ip": f.ip, "vendor": f.vendor, "type_of_station": f.type_of_station} if f else {})}})
                for f in sorted(found, key=lambda x: x.name_of_station):
                    if f.name_of_station.lower() in known:
                        continue
                    did = (f.name_of_station or f.mac.replace(":", "")).lower().replace(".", "-")[:63]
                    items.append({"path": f"new:{f.name_of_station or f.mac}", "name": f.name_of_station or f"(no name) {f.mac}", "kind": "folder",
                                  "has_children": bool(f.name_of_station), "info": {"ip": f.ip, "mac": f.mac, "vendor": f.vendor,
                                  "device_id": f"0x{f.device_id:04x}", "type_of_station": f.type_of_station, "role": ", ".join(f.roles), "found": True},
                                  **({"device_entry": {"id": did, "name_of_station": f.name_of_station, "name": f.type_of_station or f.name_of_station}}
                                     if f.name_of_station else {})})
                return {"items": items}
            if path.startswith("new:"):
                name = path[4:]
                d = {"id": (name.lower().replace(".", "-"))[:63], "name_of_station": name}
                entry = {"id": d["id"], "name_of_station": name}
            elif path in configured:
                d, entry = configured[path], None
            else:
                raise ConnectorError("ADDR_INVALID", f"unknown device '{path}'")
            f = by_name.get(d["name_of_station"].lower())
            if f is None:
                raise ConnectorError("CONN_TIMEOUT", f"'{d['name_of_station']}' does not answer DCP Identify")
            dev = Dev(d["id"], d, f)
            await self._read_records_with(dev, rpc)
            items = []
            for v, dt in VALUES.items():
                val, q, _ = self._value(dev, {"device": d["id"], "value": v})
                items.append({"path": f"{path}/{v}", "name": v.replace("_", " "), "kind": "variable", "has_children": False,
                              "address": {"device": d["id"], "value": v}, "data_type": dt,
                              "info": {"sample": "" if val is None else str(val), "source": "DCP" if v in DCP_VALUES else "I&M0" if v in IM_VALUES else "diagnosis",
                                       **({"note": dev.rpc_error} if q != Q.GOOD and dev.rpc_error else {})},
                              **({"device_entry": entry} if entry else {})})
            return {"items": items}
        return await self._with_link(cfg, fn)

    async def _read_records_with(self, dev: Dev, rpc: R.RpcClient) -> None:
        saved, self.rpc = self.rpc, rpc
        sink, self.sink = self.sink, _NullSink()                         # a browse read raises no events
        try:
            await self._read_records(dev)
        finally:
            self.rpc, self.sink = saved, sink

    async def read_now(self, args: dict) -> dict:
        wanted = []
        for t in args.get("tag_ids") or []:
            p = self.table.points.get(t) if self.table else None
            if p is None:
                raise ConnectorError("POINT_NOT_FOUND", f"no point {t}")
            wanted.append((t, p.address))
        for a in args.get("addresses") or []:
            wanted.append((None, a["address"]))
        out = []
        for tag, a in wanted:
            dev = self.devs.get(a["device"])
            v, q = (None, Q.BAD_CONFIG_ERROR) if dev is None else self._value(dev, a)[:2]
            out.append({"v": v, "q": q, "ts": now_iso(), **({"t": tag} if tag else {"address": a})})
        return {"values": out}

    async def diagnostics(self) -> dict:
        return {**self.stats, "rpc": self.rpc.stats if self.rpc else {},
                "devices": {d.id: {"state": d.state, "ip": self._ip(d), "mac": d.found.mac if d.found else None, "diagnosis": len(d.diag),
                                   "rpc_error": d.rpc_error} for d in self.devs.values()}}


class _NullSink:
    def event(self, *a, **k):
        pass
