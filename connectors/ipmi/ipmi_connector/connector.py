"""IPMI connector (spec OSS-DAQ-CON-001 section 15.52): baseboard management controllers of servers, storage and
network appliances over IPMI 2.0 LAN (RMCP+, UDP 623) — for equipment without Redfish, or alongside it.

Tags are sensors from the BMC's SDR repository (temperatures, fans, voltages, power, discrete states), chassis status
bits, the DCMI power reading and a few counters. New SEL entries become events. Read-only (spec 12 rule 15): the
connector's guard lets through only the session commands and the Get / Reserve read commands listed in core.ALLOW —
never Chassis Control, Set, Clear SEL or any OEM command; sessions ask for the User privilege by default.
"""
from __future__ import annotations

import asyncio
import random
import struct
import time

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso
from opcare_connector_sdk.records import coerce

from . import rmcp as R

STATUS = {"ok": 0, "lower_non_critical": 1, "upper_non_critical": 1, "lower_critical": 2, "upper_critical": 2,
          "lower_non_recoverable": 3, "upper_non_recoverable": 3}
THRESH_EVENTS = ["lower non-critical going low", "lower non-critical going high", "lower critical going low", "lower critical going high",
                 "lower non-recoverable going low", "lower non-recoverable going high", "upper non-critical going low",
                 "upper non-critical going high", "upper critical going low", "upper critical going high", "upper non-recoverable going low",
                 "upper non-recoverable going high"]
CHASSIS = {"power_on": (0, 0), "power_overload": (0, 1), "power_interlock": (0, 2), "power_fault": (0, 3), "power_control_fault": (0, 4),
           "intrusion": (2, 0), "front_panel_lockout": (2, 1), "drive_fault": (2, 2), "cooling_fault": (2, 3)}
RESTORE = {0: "always-off", 1: "previous", 2: "always-on", 3: "unknown"}


def _err(e: Exception) -> ConnectorError:
    if isinstance(e, ConnectorError):
        return e
    if isinstance(e, R.IpmiError):
        return ConnectorError(e.code, str(e))
    return ConnectorError("INTERNAL", f"{type(e).__name__}: {e}")


class Bmc:
    def __init__(self, owner: "IpmiConnector", c: dict, dev: dict):
        self.o, self.c, self.dev = owner, c, dev
        self.s: R.Session | None = None
        self.sdr: list[R.Sdr] = []
        self.by_name: dict[str, R.Sdr] = {}
        self.by_num: dict[tuple, R.Sdr] = {}
        self.readings: dict[int, tuple] = {}         # sensor number -> (raw, status byte, state bits)
        self.chassis: bytes | None = None
        self.power: int | None = None
        self.device_id: bytes | None = None
        self.sel_info: tuple | None = None
        self.sel_seen: set[int] = set()
        self.sel_last_add = None

    def session(self) -> R.Session:
        user = self.dev.get("username") or self.c.get("username")
        ref = self.dev.get("password_ref") or self.c.get("password_ref")
        if not user or not ref:
            raise ConnectorError("CFG_INVALID", f"{self.dev['id']}: no username / password_ref")
        kg = self.dev.get("kg_ref") or self.c.get("kg_ref")
        suite = self.c.get("cipher_suite")
        return R.Session(self.dev["host"], self.dev.get("port", 623), user, self.o.secret(ref), self.o.secret(kg) if kg else None,
                         self.c.get("privilege", "user"), (suite,) if suite else (17, 3), self.c.get("timeout_ms", 2000) / 1000,
                         self.c.get("retries", 2), self.o.guard)

    async def open(self) -> None:
        self.s = self.session()
        await self.s.open()

    async def close(self) -> None:
        if self.s:
            await self.s.close()
            self.s = None

    async def read_sdr(self) -> None:
        s = self.s
        res = struct.unpack("<H", await s.command(R.NETFN_STORAGE, 0x22, b"", "RESERVE_SDR_REPOSITORY"))[0]
        out, rid, guard = [], 0, 0
        while rid != 0xFFFF and guard < 2048:
            guard += 1
            for attempt in range(3):
                try:
                    head = await s.command(R.NETFN_STORAGE, 0x23, struct.pack("<HHBB", res, rid, 0, 5), "GET_SDR")
                    nxt, rec = struct.unpack("<H", head[:2])[0], head[2:7]
                    total = 5 + rec[4]
                    while len(rec) < total:
                        n = min(16, total - len(rec))
                        part = await s.command(R.NETFN_STORAGE, 0x23, struct.pack("<HHBB", res, rid, len(rec), n), "GET_SDR")
                        rec += part[2:2 + n]
                    break
                except R.IpmiError as e:
                    if e.cc == 0xC5 and attempt < 2:                   # reservation cancelled: reserve again
                        res = struct.unpack("<H", await s.command(R.NETFN_STORAGE, 0x22, b"", "RESERVE_SDR_REPOSITORY"))[0]
                        continue
                    raise
            sd = R.parse_sdr(rec)
            if sd:
                out.append(sd)
            if nxt == rid:
                break
            rid = nxt
        self.sdr = out
        self.by_name = {x.name.lower(): x for x in out}
        self.by_num = {(x.owner, x.lun, x.number): x for x in out}

    def find(self, a: dict) -> R.Sdr | None:
        if "sensor" in a:
            return self.by_name.get(a["sensor"].lower())
        return self.by_num.get((a.get("owner", R.BMC_ADDR), a.get("lun", 0), a["sensor_number"]))

    async def poll(self, points: list[dict], want_sel: bool) -> None:
        nums = {}
        for a in points:
            if "sensor" in a or "sensor_number" in a:
                sd = self.find(a)
                if sd is not None and sd.owner == R.BMC_ADDR and sd.lun == 0:
                    nums[sd.number] = sd
        self.readings = {}
        for n in nums:
            try:
                d = await self.s.command(R.NETFN_SE, 0x2D, bytes([n]), "GET_SENSOR_READING")
                self.readings[n] = (d[0], d[1] if len(d) > 1 else 0, (d[2] if len(d) > 2 else 0) | ((d[3] & 0x7F) << 8 if len(d) > 3 else 0))
            except R.IpmiError as e:
                if e.cc is None:
                    raise
                self.readings[n] = (None, 0x20, 0)
        if any("chassis" in a for a in points):
            self.chassis = await self.s.command(R.NETFN_CHASSIS, 0x01, b"", "GET_CHASSIS_STATUS")
        if any(a.get("summary") == "power_watts" for a in points):
            try:
                d = await self.s.command(R.NETFN_DCMI, 0x02, bytes([0xDC, 0x01, 0, 0]), "GET_POWER_READING")
                self.power = struct.unpack("<H", d[1:3])[0] if len(d) >= 3 and d[0] == 0xDC else None
            except R.IpmiError:
                self.power = None
        if any(a.get("summary") in ("firmware", "manufacturer_id", "product_id") for a in points) and self.device_id is None:
            self.device_id = await self.s.command(R.NETFN_APP, 0x01, b"", "GET_DEVICE_ID")
        if want_sel or any(a.get("summary") in ("sel_entries", "sel_free_bytes") for a in points):
            d = await self.s.command(R.NETFN_STORAGE, 0x40, b"", "GET_SEL_INFO")
            self.sel_info = struct.unpack("<HHI", d[1:9])

    async def new_sel(self, first: bool, limit: int) -> list[bytes]:
        """Walk the SEL when it changed -> records not seen before (none on the first walk: history is not replayed)."""
        if self.sel_info is None:
            d = await self.s.command(R.NETFN_STORAGE, 0x40, b"", "GET_SEL_INFO")
            self.sel_info = struct.unpack("<HHI", d[1:9])
        count, _, last_add = self.sel_info
        if not first and last_add == self.sel_last_add:
            return []
        self.sel_last_add = last_add
        out, rid, n = [], 0, 0
        while rid != 0xFFFF and n < min(count + 8, 4096) and count:
            n += 1
            try:
                d = await self.s.command(R.NETFN_STORAGE, 0x43, struct.pack("<HHBB", 0, rid, 0, 0xFF), "GET_SEL_ENTRY")
            except R.IpmiError as e:
                if e.cc == 0xCB:
                    break
                raise
            nxt, rec = struct.unpack("<H", d[:2])[0], d[2:18]
            recid = struct.unpack("<H", rec[:2])[0]
            if recid not in self.sel_seen:
                self.sel_seen.add(recid)
                if not first and len(out) < limit:
                    out.append(rec)
            if nxt == rid:
                break
            rid = nxt
        return out


class IpmiConnector(Connector):
    type = "ipmi"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.tasks: list[asyncio.Task] = []
        self.bmcs: dict[str, Bmc] = {}
        self.state: dict[str, str] = {}
        self.sent: dict[str, tuple] = {}
        self.stats = {"polls": 0, "errors": 0, "values": 0, "events": 0, "sessions": 0}
        self.guard = ReadOnlyGuard("ipmi", ALLOW["ipmi"])

    def devices(self, config: dict) -> list[str]:
        return [d["id"] for d in config["connection"]["devices"]]

    async def validate(self, config: dict) -> list[str]:
        c, errs = config["connection"], []
        ids = [d["id"] for d in c["devices"]]
        if len(set(ids)) != len(ids):
            errs.append("connection/devices: two devices with the same id")
        for d in c["devices"]:
            if not ((d.get("username") or c.get("username")) and (d.get("password_ref") or c.get("password_ref"))):
                errs.append(f"connection/devices/{d['id']}: needs username and password_ref (its own or the connection's)")
        for p in config["points"]:
            if p["address"]["device"] not in ids:
                errs.append(f"{p['tag_id']}: unknown device '{p['address']['device']}'")
        return errs

    # ---------------------------------------------------------------- lifecycle
    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        self.guard = ReadOnlyGuard("ipmi", ALLOW["ipmi"], on_block=lambda r: sink.event(
            "guard.blocked", "critical", f"Blocked IPMI {r}", attrs={"request": r}))
        c = config["connection"]
        self.bmcs = {d["id"]: Bmc(self, c, d) for d in c["devices"]}
        self.tasks = [asyncio.create_task(self._run(b)) for b in self.bmcs.values()]

    async def stop(self) -> None:
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.tasks = []
        await asyncio.gather(*(asyncio.wait_for(b.close(), 4) for b in self.bmcs.values()), return_exceptions=True)

    def _points(self, did: str) -> list:
        return [p for p in self.table.points.values() if p.address["device"] == did]

    def _period(self, did: str) -> float:
        ms = min([p.scan_ms for p in self._points(did)] or [self.config["acquisition"].get("default_scan_ms", 10000)])
        return max(ms, 1000) / 1000

    def _set_state(self, did: str, state: str, exc=None) -> None:
        if self.state.get(did) != state:
            self.state[did] = state
            self.sink.device_state(did, state, exc)
        elif state == "connected":
            self.sink.device_ok(did)

    async def _run(self, b: Bmc) -> None:
        c = self.config["connection"]
        delay, first_sel, last_sel = 2.0, True, 0.0
        while True:
            start = time.monotonic()
            try:
                if b.s is None:
                    await b.open()
                    self.stats["sessions"] += 1
                    await b.read_sdr()
                pts = self._points(b.dev["id"])
                sel_due = c.get("sel_events", True) and (first_sel or time.monotonic() - last_sel >= c.get("sel_scan_ms", 30000) / 1000)
                await b.poll([p.address for p in pts], sel_due)
                if sel_due:
                    for rec in await b.new_sel(first_sel, c.get("max_events_per_poll", 100)):
                        self._sel_event(b, rec)
                    first_sel, last_sel = False, time.monotonic()
                self.stats["polls"] += 1
                self._set_state(b.dev["id"], "connected")
                for p in pts:
                    v, q, f = self.value_of(b, p.address, p.data_type)
                    self._emit(p, v, q, f)
                delay = 2.0
                await asyncio.sleep(max(0.2, self._period(b.dev["id"]) - (time.monotonic() - start)) * random.uniform(0.98, 1.02))
            except asyncio.CancelledError:
                raise
            except Exception as exc:                                    # noqa: BLE001
                exc = _err(exc)
                self.stats["errors"] += 1
                try:
                    await asyncio.wait_for(b.close(), 3)
                except Exception:                                       # noqa: BLE001
                    b.s = None
                self._set_state(b.dev["id"], "unreachable", exc)
                await asyncio.sleep(min(delay, self._period(b.dev["id"])) * random.uniform(0.8, 1.2))
                delay = min(delay * 2, 300.0)

    def _sel_event(self, b: Bmc, rec: bytes) -> None:
        rid, rtype, ts = struct.unpack("<HBI", rec[:7])
        if rtype != 0x02:
            self.sink.event("ipmi.sel", "low", f"OEM SEL record type 0x{rtype:02x}", device=b.dev["id"],
                            attrs={"record_id": rid, "raw": rec.hex()})
            return
        stype, snum, evt, d1, d2, d3 = rec[10], rec[11], rec[12], rec[13], rec[14], rec[15]
        sd = b.by_num.get((R.BMC_ADDR, 0, snum)) or next((x for x in b.sdr if x.number == snum), None)
        name = sd.name if sd else f"sensor 0x{snum:02x}"
        deassert, etype = bool(evt & 0x80), evt & 0x7F
        kind = R.SENSOR_TYPES.get(stype, f"type 0x{stype:02x}")
        if etype == 0x01:
            what = THRESH_EVENTS[d1 & 0x0F] if (d1 & 0x0F) < len(THRESH_EVENTS) else f"threshold event {d1 & 0x0F}"
            sev = "info" if deassert else "high" if ("critical" in what and "non-critical" not in what) or "non-recoverable" in what else "medium"
            reading = sd.convert(d2) if sd and (d1 & 0xC0) == 0x40 else None
            msg = f"{name} ({kind}): {what}" + (f", reading {reading:g}{(' ' + sd.units) if sd.units else ''}" if reading is not None else "")
        else:
            what = f"state {d1 & 0x0F}"
            sev = "info" if deassert else "low" if stype not in (0x05, 0x08, 0x0C, 0x13) else "medium"
            msg = f"{name} ({kind}): {what}"
        msg += " deasserted" if deassert else " asserted"
        when = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts)) if ts > 0x20000000 else None
        self.sink.event("ipmi.sel", sev, msg, device=b.dev["id"],
                        attrs={k: v for k, v in {"record_id": rid, "time": when, "sensor": name, "sensor_type": kind, "sensor_number": snum,
                                                 "event_type": etype, "offset": d1 & 0x0F, "asserted": not deassert}.items() if v is not None})
        self.stats["events"] += 1

    def _emit(self, p, v, q, flags) -> None:
        key = (v, q, tuple(flags))
        if self.sent.get(p.tag_id) == key:
            return
        self.sent[p.tag_id] = key
        self.stats["values"] += 1
        self.sink.value(p.tag_id, v, q, flags=flags)

    # ---------------------------------------------------------------- values
    def value_of(self, b: Bmc, a: dict, data_type: str) -> tuple:
        try:
            if "sensor" in a or "sensor_number" in a:
                sd = b.find(a)
                if sd is None:
                    return None, Q.BAD_CONFIG_ERROR, ["SENSOR_NOT_FOUND"]
                if sd.owner != R.BMC_ADDR or sd.lun != 0:
                    return None, Q.BAD_CONFIG_ERROR, ["SENSOR_BEHIND_SATELLITE"]
                r = b.readings.get(sd.number)
                if r is None:
                    return None, Q.BAD_COMM_FAILURE, ["NOT_READ"]
                raw, status, bits = r
                if raw is None or status & 0x20:
                    return None, Q.BAD, ["NOT_AVAILABLE"]
                f = a.get("field", "reading")
                if sd.threshold_based:
                    st = R.threshold_state(bits & 0x3F)
                    if f == "state":
                        return coerce(st, data_type) if data_type == "string" else coerce(STATUS[st], data_type), Q.GOOD, []
                    if f == "status":
                        return coerce(STATUS[st], data_type), Q.GOOD, []
                    v = sd.convert(raw)
                    if v is None:
                        return None, Q.BAD_CONFIG_ERROR, ["NOT_ANALOG"]
                    q, flags = (Q.GOOD, []) if st == "ok" else (Q.UNCERTAIN, [st.upper()])
                    return coerce(v, data_type), q, flags
                if f == "reading" and sd.type == 1 and sd.analog != 3:
                    return coerce(sd.convert(raw), data_type), Q.GOOD, []
                return coerce(bits, data_type) if data_type != "bool" else bool(bits & 0x01), Q.GOOD, []
            if "chassis" in a:
                if b.chassis is None:
                    return None, Q.BAD_COMM_FAILURE, ["NOT_READ"]
                k = a["chassis"]
                if k == "restore_policy":
                    return coerce(RESTORE[(b.chassis[0] >> 5) & 0x3], data_type) if data_type == "string" else coerce((b.chassis[0] >> 5) & 0x3, data_type), Q.GOOD, []
                if k == "last_power_event":
                    return coerce(b.chassis[1], data_type), Q.GOOD, []
                byte, bit = CHASSIS[k]
                return coerce(bool(b.chassis[byte] >> bit & 1), data_type), Q.GOOD, []
            k = a["summary"]
            if k == "power_watts":
                return (coerce(b.power, data_type), Q.GOOD, []) if b.power is not None else (None, Q.BAD, ["DCMI_NOT_SUPPORTED"])
            if k == "sdr_records":
                return coerce(len(b.sdr), data_type), Q.GOOD, []
            if k in ("sel_entries", "sel_free_bytes"):
                if b.sel_info is None:
                    return None, Q.BAD_COMM_FAILURE, ["NOT_READ"]
                return coerce(b.sel_info[0] if k == "sel_entries" else b.sel_info[1], data_type), Q.GOOD, []
            d = b.device_id
            if d is None:
                return None, Q.BAD_COMM_FAILURE, ["NOT_READ"]
            raw = {"firmware": f"{d[2] & 0x7F}.{d[3]:02x}", "manufacturer_id": d[6] | d[7] << 8 | (d[8] & 0x0F) << 16,
                   "product_id": d[9] | d[10] << 8}[k]
            return coerce(raw, data_type), Q.GOOD, []
        except (TypeError, ValueError, IndexError):
            return None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"]

    # ---------------------------------------------------------------- admin
    async def _tmp(self, config: dict, did: str) -> tuple[Bmc, bool]:
        own = config.get("connection") == self.config.get("connection")
        b = self.bmcs.get(did) if own else None
        if b is not None and b.s is not None:
            return b, False
        dev = next((d for d in config["connection"]["devices"] if d["id"] == did), None)
        if dev is None:
            raise ConnectorError("ADDR_INVALID", f"unknown device '{did}'")
        b = Bmc(self, config["connection"], dev)
        try:
            await b.open()
            await b.read_sdr()
        except Exception as e:                                          # noqa: BLE001
            await b.close()
            raise _err(e) from None
        return b, True

    async def test_connection(self, config: dict) -> dict:
        out = []
        for dev in config["connection"]["devices"]:
            t0 = time.monotonic()
            b = Bmc(self, config["connection"], dev)
            try:
                await b.open()
                d = await b.s.command(R.NETFN_APP, 0x01, b"", "GET_DEVICE_ID")
                b.device_id = d
                await b.read_sdr()
                pts = [p for p in config["points"] if p["address"]["device"] == dev["id"]]
                await b.poll([p["address"] for p in pts] + [{"chassis": "power_on"}], True)
                info = {"ipmi": f"{d[4] & 0x0F}.{d[4] >> 4}", "firmware": f"{d[2] & 0x7F}.{d[3]:02x}",
                        "manufacturer_id": d[6] | d[7] << 8 | (d[8] & 0x0F) << 16, "product_id": d[9] | d[10] << 8,
                        "cipher_suite": b.s.suite, "privilege": config["connection"].get("privilege", "user"),
                        "sdr_records": len(b.sdr), "sensors": sum(1 for x in b.sdr if x.owner == R.BMC_ADDR),
                        "power": "on" if b.chassis[0] & 1 else "off", "sel_entries": b.sel_info[0] if b.sel_info else None}
                if pts:
                    info["points_found"] = f"{sum(1 for p in pts if self.value_of(b, p['address'], p['data_type'])[1] != Q.BAD_CONFIG_ERROR)} of {len(pts)}"
                out.append({"id": dev["id"], "ok": True, "latency_ms": round((time.monotonic() - t0) * 1000, 1), "info": info})
            except Exception as e:                                      # noqa: BLE001
                out.append({"id": dev["id"], "ok": False, "latency_ms": round((time.monotonic() - t0) * 1000, 1), "error": _err(e).as_dict()})
            finally:
                await b.close()
        return {"devices": out}

    async def read_now(self, args: dict) -> dict:
        out = []
        for tag in args.get("tag_ids", []):
            p = self.table.points.get(tag) if self.table else None
            if p is None:
                raise ConnectorError("POINT_NOT_FOUND", f"unknown tag {tag}")
            b = self.bmcs.get(p.address["device"])
            v, q, _ = self.value_of(b, p.address, p.data_type) if b else (None, Q.BAD_COMM_FAILURE, [])
            out.append({"t": tag, "v": v, "q": q, "ts": now_iso()})
        for item in args.get("addresses", []):
            a = item["address"]
            b, tmp = await self._tmp(self.config, a["device"])
            try:
                await b.poll([a], False)
                v, q, _ = self.value_of(b, a, item["data_type"])
            except Exception as e:                                      # noqa: BLE001
                raise _err(e) from None
            finally:
                if tmp:
                    await b.close()
            out.append({"address": a, "v": v, "q": q, "ts": now_iso()})
        return {"values": out}

    async def browse(self, args: dict) -> dict:
        cfg = args.get("config") or self.config
        path = args.get("path") or ""
        if not path:
            return {"items": [{"path": d["id"], "name": d.get("name") or d["id"], "kind": "folder", "has_children": True,
                               "info": {"host": d["host"]}} for d in cfg["connection"]["devices"]]}
        did = path
        b, tmp = await self._tmp(cfg, did)
        try:
            sens = [{"sensor": x.name} for x in b.sdr if x.owner == R.BMC_ADDR and x.lun == 0]
            await b.poll([{"device": did, **s} for s in sens] + [{"chassis": "power_on"}, {"summary": "power_watts"}], False)
            items = []
            for x in b.sdr:
                if x.owner != R.BMC_ADDR or x.lun != 0:
                    continue
                kind = R.SENSOR_TYPES.get(x.sensor_type, f"type 0x{x.sensor_type:02x}")
                analog = x.type == 1 and x.analog != 3
                v = self.value_of(b, {"sensor": x.name}, "float" if analog else "int")
                items.append({"path": f"{did}/{x.record_id}", "name": f"{x.name}" + (f" ({x.units})" if analog and x.units else ""), "kind": "variable",
                              "has_children": False, "data_type": "float" if analog else "int", "address": {"device": did, "sensor": x.name},
                              "info": {"sensor_type": kind, "number": x.number, "sample": v[0] if v[1] != Q.BAD else "n/a",
                                       **({"unit": x.units} if analog and x.units else {}),
                                       **({k: round(t, 3) for k, t in x.thresholds.items() if t is not None} if analog else {}),
                                       **({"state": v[2][0].lower()} if v[2] else {})}})
                if x.threshold_based:
                    items.append({"path": f"{did}/{x.record_id}#state", "name": f"{x.name} state", "kind": "variable", "has_children": False,
                                  "data_type": "string", "address": {"device": did, "sensor": x.name, "field": "state"},
                                  "info": {"sample": self.value_of(b, {"sensor": x.name, "field": "state"}, "string")[0]}})
            for k in ("power_on", "intrusion", "power_fault", "cooling_fault", "drive_fault"):
                items.append({"path": f"{did}#chassis-{k}", "name": f"Chassis: {k.replace('_', ' ')}", "kind": "variable", "has_children": False,
                              "data_type": "bool", "address": {"device": did, "chassis": k}, "info": {"sample": self.value_of(b, {"chassis": k}, "bool")[0]}})
            if b.power is not None:
                items.append({"path": f"{did}#power", "name": "DCMI power reading (W)", "kind": "variable", "has_children": False,
                              "data_type": "float", "address": {"device": did, "summary": "power_watts"}, "info": {"sample": b.power, "unit": "W"}})
            return {"items": items}
        finally:
            if tmp:
                await b.close()

    async def diagnostics(self) -> dict:
        return {**self.stats, "devices": {d: {"session": b.s is not None, "suite": b.s.suite if b.s else None, "sdr": len(b.sdr),
                                              "round_trips": b.s.round_trips if b.s else None} for d, b in self.bmcs.items()}}
