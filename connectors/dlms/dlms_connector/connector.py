"""DLMS/COSEM connector (spec OSS-DAQ-CON-001 section 15.28), built on opcare_connector_sdk and Opcare's own DLMS
code (axdr.py, hdlc.py, cosem.py): no third-party DLMS library.

Reads electricity, water, gas and heat meters that speak DLMS/COSEM (IEC 62056): over TCP with the wrapper
(IEC 62056-47, port 4059), or HDLC (IEC 62056-46) over a serial line or a serial-to-Ethernet gateway. Security: none
(public client), low (password) or high (HLS-GMAC, security suite 0, AES-GCM-128 with ciphered APDUs).

Each scan the connector associates with each meter, reads the configured registers (several per request), the new
rows of the configured load profiles (by date range, from where it stopped: rows missed during an outage are
back-filled with the meter's own time stamps), releases the association and closes the line, so meters on one bus
or gateway take turns.

Read-only (spec 12 and 15.28): GET only, plus the HLS reply that high-level security requires.
"""
from __future__ import annotations

import asyncio
import json
import random
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso
from opcare_connector_sdk.lines import bus_lock, line_key, open_stream

from . import axdr as X
from . import cosem as C
from .hdlc import Hdlc, Wrapper

REGISTER_CLASSES = {3: 3, 4: 3, 5: 4}           # class -> scaler_unit attribute
MECH = {"none": C.MECH_NONE, "low": C.MECH_LOW, "high_gmac": C.MECH_HLS_GMAC}
FLAG_OF = {3: "ACCESS_DENIED", 4: "NOT_FOUND", 9: "NOT_FOUND", 11: "NOT_FOUND", 12: "TYPE_MISMATCH", 13: "ACCESS_DENIED"}


def to_type(v, data_type: str):
    if data_type == "string":
        return v if isinstance(v, str) else json.dumps(v) if isinstance(v, (list, dict)) else str(v)
    if data_type == "bool":
        if isinstance(v, bool):
            return v
        if isinstance(v, (int, float)) and v in (0, 1):
            return bool(v)
        raise TypeError
    if v is None or isinstance(v, (str, list, dict)):
        raise TypeError
    if data_type in ("int", "enum"):
        if isinstance(v, float) and not v.is_integer():
            raise TypeError
        return int(v)
    return float(v)


def plain(v, tz=None, inverted=False):
    """Decoded DLMS data -> JSON-friendly: date-times to ISO, octet strings to text or hex."""
    if isinstance(v, X.DateTime):
        return v.iso(tz, inverted)
    if isinstance(v, bytes):
        if len(v) == 12 and 1990 <= int.from_bytes(v[:2], "big") <= 2200:
            try:
                return X.parse_datetime(v).iso(tz, inverted) or v.hex()
            except X.DecodeError:
                pass
        if v and all(32 <= c < 127 for c in v):
            return v.decode("ascii")
        return v.hex()
    if isinstance(v, (list, tuple)):
        return [plain(x, tz, inverted) for x in v]
    return v


@dataclass
class Meter:
    """What the connector keeps about one meter between scans."""
    conf: dict
    scalers: dict = field(default_factory=dict)          # (class, obis) -> (scaler, unit)
    captures: dict = field(default_factory=dict)         # profile obis -> ([(class, obis, attr)], period)
    last_ok: float | None = None
    clock_offset_s: float | None = None
    stats: dict = field(default_factory=lambda: {"sessions": 0, "requests": 0, "blocks": 0, "profile_rows": 0, "errors": 0})


class DlmsConnector(Connector):
    type = "dlms"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.meters: dict[str, Meter] = {}
        self.tasks: list[asyncio.Task] = []
        self.states: dict[str, str] = {}
        self.marks: dict[str, str] = {}                  # "device|profile" -> ISO time of the newest row read
        self.ic: dict[str, int] = {}                     # device -> next HLS invocation counter
        self.stats = {"scans": 0}

    # ---------------------------------------------------------------- configuration
    def devices(self, config: dict) -> list[str]:
        return [d["id"] for d in config["connection"]["devices"]]

    def device_of(self, address: dict) -> str:
        return address["device"]

    async def validate(self, config: dict) -> list[str]:
        errs = []
        devs = {d["id"]: d for d in config["connection"]["devices"]}
        for d in devs.values():
            framing = d.get("framing", "wrapper" if d.get("transport", "tcp") == "tcp" else "hdlc")
            if d.get("transport", "tcp") == "serial" and framing != "hdlc":
                errs.append(f"{d['id']}: a serial line carries HDLC (framing 'hdlc')")
            auth = d.get("auth", "none")
            if auth == "low" and not d.get("password_ref"):
                errs.append(f"{d['id']}: low-level security needs password_ref")
            if auth == "high_gmac" and not (d.get("encryption_key_ref") and d.get("authentication_key_ref")):
                errs.append(f"{d['id']}: HLS-GMAC needs encryption_key_ref and authentication_key_ref")
            if d.get("time_zone"):
                try:
                    ZoneInfo(d["time_zone"])
                except (ZoneInfoNotFoundError, ValueError):
                    errs.append(f"{d['id']}: unknown time zone '{d['time_zone']}'")
        for p in config["points"]:
            a = p["address"]
            if a["device"] not in devs:
                errs.append(f"{p['tag_id']}: unknown device '{a['device']}'")
            try:
                X.obis_bytes(a["obis"])
                if a.get("column"):
                    X.obis_bytes(a["column"])
            except ValueError as exc:
                errs.append(f"{p['tag_id']}: {exc}")
            if a.get("class_id", 3) == 7 and not a.get("column"):
                errs.append(f"{p['tag_id']}: a load profile point needs 'column' (the OBIS code of the captured value)")
            if a.get("column") and a.get("class_id", 3) != 7:
                errs.append(f"{p['tag_id']}: 'column' is for load profiles (class_id 7)")
        return errs

    # ---------------------------------------------------------------- lifecycle
    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        self.meters = {d["id"]: Meter(d) for d in config["connection"]["devices"]}
        self._load_marks()
        for dev in self.meters:
            self.tasks.append(asyncio.create_task(self._loop(dev)))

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
        self._save_marks()

    def _marks_file(self):
        return self.state_file(f"dlms-{self.config.get('source_id', 'source')}.json")

    def _load_marks(self) -> None:
        try:
            data = json.loads(self._marks_file().read_text())
            self.marks, self.ic = data.get("profiles", {}), data.get("invocation_counters", {})
        except (OSError, ValueError):
            self.marks, self.ic = {}, {}

    def _save_marks(self) -> None:
        try:
            self._marks_file().write_text(json.dumps({"profiles": self.marks, "invocation_counters": getattr(self, "ic", {})}))
        except OSError:
            pass

    def _set_state(self, dev: str, state: str, exc: ConnectorError | None = None) -> None:
        if self.states.get(dev) != state:
            self.states[dev] = state
            self.sink.device_state(dev, state, exc)

    # ---------------------------------------------------------------- one meter
    def _tz(self, d: dict):
        try:
            return ZoneInfo(d["time_zone"]) if d.get("time_zone") else None
        except (ZoneInfoNotFoundError, ValueError):
            return None

    def _blocked(self, request: str) -> None:
        if self.sink:
            self.sink.event("guard.blocked", "critical", f"Blocked DLMS {request}", attrs={"request": request})

    async def session(self, d: dict, fn, *, public: bool = False):
        """Open the line, associate, run fn(client), release, close. Devices on one bus take turns."""
        line = {"transport": d.get("transport", "tcp"), "host": d.get("host"), "port": d.get("port", 4059), "serial": d.get("serial")}
        timeout = (self.config.get("acquisition") or {}).get("request_timeout_ms", 10000) / 1000 if self.config else 10
        async with bus_lock(line_key(line)):
            stream = await open_stream(line, timeout)
            try:
                framing = d.get("framing", "wrapper" if line["transport"] == "tcp" else "hdlc")
                sap = 16 if public else d.get("client_sap", 16)
                if framing == "hdlc":
                    link = Hdlc(stream, sap, d.get("server_logical", 1), d.get("server_physical"), timeout_s=timeout,
                                max_info=d.get("hdlc_max_info", 128))
                else:
                    link = Wrapper(stream, sap, d.get("server_logical", 1), timeout_s=timeout)
                await link.connect()
                try:
                    guard = ReadOnlyGuard("dlms", ALLOW["dlms"], on_block=self._blocked)
                    auth = "none" if public else d.get("auth", "none")
                    sec = None
                    if auth == "high_gmac":
                        sec = C.Security(bytes.fromhex(d.get("system_title", "4F50434152450001")),
                                         _key(self.secret(d["encryption_key_ref"])), _key(self.secret(d["authentication_key_ref"])),
                                         ic=await self._next_ic(d, link))
                    pw = self.secret(d["password_ref"]).encode() if auth == "low" else b""
                    client = C.CosemClient(link, guard, mechanism=MECH[auth], password=pw, security=sec, max_pdu=d.get("max_pdu", 1024))
                    try:
                        await client.associate()
                        try:
                            return await fn(client)
                        finally:
                            await client.release()
                    finally:
                        if sec is not None:
                            self.ic[d["id"]] = sec.ic
                            self._save_marks()
                        m = self.meters.get(d["id"])
                        if m:
                            for k in ("requests", "blocks"):
                                m.stats[k] += client.session.stats[k]
                finally:
                    await link.close()
            finally:
                await stream.close()

    async def _next_ic(self, d: dict, link) -> int:
        """The invocation counter to use: the meter's own counter (read by the public client) when configured, else
        the one saved after the last session."""
        saved = int(self.ic.get(d["id"], 1))
        obis = d.get("invocation_counter_obis")
        if not obis:
            return saved
        guard = ReadOnlyGuard("dlms", ALLOW["dlms"], on_block=self._blocked)
        hdlc = isinstance(link, Hdlc)
        if hdlc:                                          # an HDLC link belongs to one client address: reconnect
            await link.close()
        old = _set_sap(link, 16)
        try:
            await link.connect()
            pub = C.CosemClient(link, guard, max_pdu=d.get("max_pdu", 1024))
            await pub.associate()
            value = await pub.get(C.Attr(1, X.obis_bytes(obis), 2))
            await pub.release()
            if hdlc:
                await link.close()
        finally:
            _set_sap(link, old)
        if hdlc:
            await link.connect()
        return max(saved, int(value) + 1)

    async def _loop(self, dev: str) -> None:
        m = self.meters[dev]
        delay = 1.0
        await asyncio.sleep(random.uniform(0, 0.5))
        while True:
            scan = (self.config.get("acquisition") or {}).get("default_scan_ms", 60000) / 1000
            started = time.monotonic()
            try:
                await self.session(m.conf, lambda c: self._scan(m, c))
                m.last_ok = time.time()
                m.stats["sessions"] += 1
                self._set_state(dev, "connected")
                self.sink.device_ok(dev)
                delay = 1.0
                self.stats["scans"] += 1
                wait = max(0.5, scan - (time.monotonic() - started))
            except ConnectorError as exc:
                m.stats["errors"] += 1
                self._set_state(dev, "unreachable", exc)
                wait = min(delay, scan) * random.uniform(0.8, 1.2)
                delay = min(delay * 2, 300.0)
            except asyncio.CancelledError:
                raise
            await asyncio.sleep(wait)

    async def _scan(self, m: Meter, client: C.CosemClient) -> None:
        d = m.conf
        tz, inv = self._tz(d), d.get("deviation_convention", "blue_book") == "inverted"
        try:
            clock = await client.get(C.Attr(8, C.CLOCK, 2))
            meter_time = X.parse_datetime(clock).to_utc(tz, inv) if isinstance(clock, bytes) else clock.to_utc(tz, inv)
            if meter_time:
                offset = (meter_time - datetime.now(timezone.utc)).total_seconds()
                if m.clock_offset_s is None or (abs(offset) > 300) != (abs(m.clock_offset_s) > 300):
                    if abs(offset) > 300:
                        self.sink.event("dlms.clock_drift", "low", f"Meter {d['id']} clock is {offset:+.0f} s off",
                                        device=d["id"], attrs={"offset_s": round(offset)})
                m.clock_offset_s = offset
        except ConnectorError:
            pass
        pts = [p for p in self.table.by_device(d["id"]) if p.enabled]
        regs = [p for p in pts if p.address.get("class_id", 3) != 7]
        profiles: dict[str, list] = {}
        for p in pts:
            if p.address.get("class_id", 3) == 7:
                profiles.setdefault(X.obis_norm(p.address["obis"]), []).append(p)
        if regs:
            for (v, q, f), p in zip(await self.read_points(m, client, [(p.address, p.data_type) for p in regs]), regs):
                self.sink.value(p.tag_id, v, q, flags=f)
        for obis, ps in profiles.items():
            await self._profile(m, client, obis, ps)

    async def _scaler(self, m: Meter, client, cls: int, obis: bytes):
        key = (cls, obis)
        if key not in m.scalers:
            try:
                su = await client.get(C.Attr(cls, obis, REGISTER_CLASSES[cls]))
                m.scalers[key] = (su[0], su[1]) if isinstance(su, tuple) and len(su) == 2 else (0, 255)
            except C.AccessError:
                return (0, 255)                         # not cached: another client may be allowed to read it
        return m.scalers[key]

    async def read_points(self, m: Meter, client, wanted: list[tuple[dict, str]]) -> list[tuple]:
        """[(address, data_type)] -> [(value, quality, flags)], ten attributes per request."""
        tz, inv = self._tz(m.conf), m.conf.get("deviation_convention", "blue_book") == "inverted"
        attrs = []
        for a, _dt in wanted:
            cls, obis = a.get("class_id", 3), X.obis_bytes(a["obis"])
            if cls in REGISTER_CLASSES and a.get("attribute", 2) == 2 and a.get("apply_scaler", True):
                await self._scaler(m, client, cls, obis)
            attrs.append(C.Attr(cls, obis, a.get("attribute", 2)))
        results = []
        for k in range(0, len(attrs), 10):
            results += await client.get_list(attrs[k:k + 10])
        out = []
        for (a, dt), at, r in zip(wanted, attrs, results):
            if isinstance(r, C.AccessError):
                out.append((None, Q.BAD_CONFIG_ERROR, [FLAG_OF.get(r.result, "REFUSED")]))
                continue
            v = r
            if at.class_id in REGISTER_CLASSES and at.attribute == 2 and a.get("apply_scaler", True) and isinstance(v, (int, float)):
                scaler = m.scalers.get((at.class_id, at.obis), (0, 255))[0]
                v = v * (10 ** scaler) if scaler else v
                if scaler < 0:
                    v = round(v, -scaler)
            for idx in _path(a.get("element")):
                try:
                    v = v[idx]
                except (IndexError, TypeError, KeyError):
                    v = _MISSING
                    break
            if v is _MISSING:
                out.append((None, Q.BAD_CONFIG_ERROR, ["NOT_FOUND"]))
                continue
            try:
                out.append((to_type(plain(v, tz, inv), dt), Q.GOOD, []))
            except (TypeError, ValueError):
                out.append((None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"]))
        return out

    async def _profile(self, m: Meter, client, obis: str, points: list) -> None:
        d = m.conf
        tz, inv = self._tz(d), d.get("deviation_convention", "blue_book") == "inverted"
        ob = X.obis_bytes(obis)
        if obis not in m.captures:
            cols = await client.get(C.Attr(7, ob, 3))
            try:
                period = await client.get(C.Attr(7, ob, 4))
            except C.AccessError:
                period = 0
            m.captures[obis] = ([(c[0], bytes(c[1]), c[2]) for c in cols], int(period or 0))
        cols, period = m.captures[obis]
        clock_col = next((i for i, c in enumerate(cols) if c[0] == 8), None)
        by_col = []
        for p in points:
            want = X.obis_bytes(p.address["column"])
            idx = next((i for i, c in enumerate(cols) if c[1] == want and c[2] == p.address.get("column_attribute", c[2])), None)
            if idx is None:
                self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, flags=["NOT_FOUND"])
                continue
            cls = cols[idx][0]
            scaler = (await self._scaler(m, client, cls, want))[0] if cls in REGISTER_CLASSES and p.address.get("apply_scaler", True) else 0
            by_col.append((p, idx, scaler))
        if not by_col or clock_col is None:
            return
        key = f"{d['id']}|{obis}"
        now = datetime.now(timezone.utc)
        horizon = now - timedelta(hours=d.get("profile_backfill_h", 48))
        since = horizon
        if key in self.marks:
            since = max(horizon, datetime.fromisoformat(self.marks[key].replace("Z", "+00:00")) + timedelta(seconds=1))
        if since > now:
            return
        rows = await client.get(C.Attr(7, ob, 2, 1, C.range_params(since, now + timedelta(minutes=5), inv, _deviation_of(d, tz, inv))))
        last_ts, prev = None, None
        for row in rows or []:
            stamp = row[clock_col]
            at = None
            if isinstance(stamp, (bytes, X.DateTime)):
                dt = X.parse_datetime(stamp) if isinstance(stamp, bytes) else stamp
                at = dt.to_utc(tz, inv)
            elif stamp is None and prev is not None and period:
                at = prev + timedelta(seconds=period)              # compressed profile: time left out
            if at is None or at < since:
                prev = at or prev
                continue
            prev = at
            ts = at.isoformat(timespec="milliseconds").replace("+00:00", "Z")
            for p, idx, scaler in by_col:
                v = row[idx]
                if isinstance(v, (int, float)) and scaler:
                    v = round(v * 10 ** scaler, max(0, -scaler))
                try:
                    self.sink.value(p.tag_id, to_type(plain(v, tz, inv), p.data_type), Q.GOOD, ts=ts, record=True)
                except (TypeError, ValueError):
                    self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, ts=ts, flags=["TYPE_MISMATCH"], record=True)
            m.stats["profile_rows"] += 1
            last_ts = ts
        if last_ts:
            self.marks[key] = last_ts
            self._save_marks()

    # ---------------------------------------------------------------- admin operations
    def _device(self, config: dict, dev: str) -> dict:
        for d in config["connection"]["devices"]:
            if d["id"] == dev:
                return d
        raise ConnectorError("ADDR_INVALID", f"unknown device '{dev}'")

    async def _with(self, config: dict, d: dict, fn, public: bool = False):
        saved = self.config
        if not self.config:
            self.config = config
        if d["id"] not in self.meters:
            self.meters[d["id"]] = Meter(d)
            if not self.ic:
                self._load_marks()
        try:
            return await self.session(d, fn, public=public)
        finally:
            self.config = saved

    async def test_connection(self, config: dict) -> dict:
        out = []
        for d in config["connection"]["devices"]:
            t0 = time.monotonic()
            entry = {"id": d["id"]}

            async def probe(c: C.CosemClient, d=d):
                info = {"security": {"none": "none (public client)", "low": "low-level (password)",
                                     "high_gmac": "high-level HLS-GMAC, AES-GCM-128"}[d.get("auth", "none")],
                        "client_sap": d.get("client_sap", 16), "max_pdu": c.session.max_pdu,
                        "conformance": _conformance_names(c.session.conformance)}
                if c.session.server_title:
                    info["system_title"] = c.session.server_title.hex().upper()
                for name, obis in (("serial_number", "0.0.96.1.0.255"), ("logical_device_name", "0.0.42.0.0.255"),
                                   ("firmware", "1.0.0.2.0.255")):
                    try:
                        info[name] = plain(await c.get(C.Attr(1, X.obis_bytes(obis), 2)))
                    except ConnectorError:
                        pass
                try:
                    clock = await c.get(C.Attr(8, C.CLOCK, 2))
                    t = (X.parse_datetime(clock) if isinstance(clock, bytes) else clock).to_utc(self._tz(d), d.get("deviation_convention") == "inverted")
                    if t:
                        info["meter_time"] = t.isoformat(timespec="seconds").replace("+00:00", "Z")
                        info["clock_offset_s"] = round((t - datetime.now(timezone.utc)).total_seconds())
                except ConnectorError:
                    pass
                try:
                    info["objects"] = len(await c.get(C.Attr(15, C.ASSOCIATION, 2)))
                except ConnectorError:
                    pass
                return info
            try:
                entry.update(ok=True, info=await self._with(config, d, probe))
            except ConnectorError as exc:
                entry.update(ok=False, error=exc.as_dict())
            entry["latency_ms"] = round((time.monotonic() - t0) * 1000, 1)
            out.append(entry)
        return {"devices": out}

    async def browse(self, args: dict) -> dict:
        """"" -> meters; "<device>" -> the association's object list (OBIS names, samples); "<device>/<profile OBIS>"
        -> the profile's columns."""
        cfg = args.get("config") or self.config
        path = args.get("path") or ""
        if not path:
            return {"items": [{"path": d["id"], "name": d.get("name") or d["id"], "kind": "folder", "has_children": True,
                               "info": {"transport": d.get("transport", "tcp"), "host": d.get("host"), "auth": d.get("auth", "none")}}
                              for d in cfg["connection"]["devices"]]}
        dev, _, sub = path.partition("/")
        d = self._device(cfg, dev)
        m = self.meters.get(dev) or Meter(d)
        tz, inv = self._tz(d), d.get("deviation_convention") == "inverted"

        async def objects(c: C.CosemClient):
            olist = await c.get(C.Attr(15, C.ASSOCIATION, 2))
            rows = [(int(o[0]), bytes(o[2])) for o in olist]
            readable = [(cls, ob) for cls, ob in rows if cls in (1, 3, 4, 5)][:args.get("max_items", 200)]
            for cls, ob in readable:
                if cls in REGISTER_CLASSES:
                    await self._scaler(m, c, cls, ob)
            vals = []
            for k in range(0, len(readable), 10):
                vals += await c.get_list([C.Attr(cls, ob, 2) for cls, ob in readable[k:k + 10]])
            sample = dict(zip(readable, vals))
            items = []
            for cls, ob in rows:
                text = X.obis_text(ob)
                name = X.obis_name(text)
                label = f"{text} · {name}" if name else text
                base = {"path": f"{dev}/{text}", "name": label, "info": {"class": f"{cls} {X.CLASSES.get(cls, '')}".strip()}}
                if cls == 7:
                    items.append({**base, "kind": "folder", "has_children": True})
                    continue
                item = {**base, "kind": "variable", "has_children": False}
                if (cls, ob) in sample:
                    v = sample[(cls, ob)]
                    if isinstance(v, C.AccessError):
                        item["info"]["access"] = v.message
                    else:
                        su = m.scalers.get((cls, ob))
                        if su and isinstance(v, (int, float)) and su[0]:
                            v = round(v * 10 ** su[0], max(0, -su[0]))
                        pv = plain(v, tz, inv)
                        item["info"]["sample"] = str(pv)[:80]
                        if su and su[1] in X.UNITS and X.UNITS[su[1]]:
                            item["info"]["unit"] = X.UNITS[su[1]]
                        item["data_type"] = "float" if isinstance(pv, float) or (su and su[0] < 0) else \
                            "int" if isinstance(pv, int) and not isinstance(pv, bool) else "bool" if isinstance(pv, bool) else "string"
                    item["address"] = {"device": dev, "obis": text, "class_id": cls}
                elif cls == 8:
                    item["address"] = {"device": dev, "obis": text, "class_id": 8}
                    item["data_type"] = "string"
                items.append(item)
            return {"items": items}

        async def columns(c: C.CosemClient):
            ob = X.obis_bytes(sub)
            cols = await c.get(C.Attr(7, ob, 3))
            try:
                period = await c.get(C.Attr(7, ob, 4))
            except C.AccessError:
                period = None
            items = []
            for cls, col, attr, _di in cols:
                text = X.obis_text(bytes(col))
                name = X.obis_name(text)
                info = {"class": f"{cls} {X.CLASSES.get(cls, '')}".strip(), "capture_period_s": period}
                item = {"path": f"{dev}/{sub}/{text}", "name": f"{text} · {name}" if name else text, "kind": "variable",
                        "has_children": False, "info": info}
                if cls != 8:
                    if cls in REGISTER_CLASSES:
                        su = await self._scaler(m, c, cls, bytes(col))
                        if X.UNITS.get(su[1]):
                            info["unit"] = X.UNITS[su[1]]
                    item["address"] = {"device": dev, "obis": X.obis_norm(sub), "class_id": 7, "column": text,
                                       **({"column_attribute": attr} if attr != 2 else {})}
                    item["data_type"] = "float"
                else:
                    info["note"] = "the row time stamp: every profile value carries it"
                items.append(item)
            return {"items": items}
        return await self._with(cfg, d, columns if sub else objects)

    async def read_now(self, args: dict) -> dict:
        wanted = []
        for t in args.get("tag_ids") or []:
            p = self.table.points.get(t) if self.table else None
            if p is None:
                raise ConnectorError("POINT_NOT_FOUND", f"no point {t}")
            wanted.append((t, p.address, p.data_type))
        for a in args.get("addresses") or []:
            wanted.append((None, a["address"], a.get("data_type", "float")))
        cfg = args.get("config") or self.config
        out = []
        by_dev: dict[str, list] = {}
        for w in wanted:
            by_dev.setdefault(w[1]["device"], []).append(w)
        for dev, items in by_dev.items():
            try:
                d = self._device(cfg, dev)
                m = self.meters.get(dev) or Meter(d)
                self.meters.setdefault(dev, m)
                profile = [w for w in items if w[1].get("class_id", 3) == 7]
                regular = [w for w in items if w not in profile]
                res = await self._with(cfg, d, lambda c: self.read_points(m, c, [(a, dt) for _t, a, dt in regular])) if regular else []
                for (t, a, _dt), (v, q, f) in zip(regular, res):
                    out.append({"v": v, "q": q, "ts": now_iso(), **({"f": f} if f else {}), **({"t": t} if t else {"address": a})})
                for t, a, _dt in profile:
                    out.append({"v": None, "q": Q.BAD_CONFIG_ERROR, "ts": now_iso(), "f": ["PROFILE"], **({"t": t} if t else {"address": a})})
            except ConnectorError:
                for t, a, _dt in items:
                    out.append({"v": None, "q": Q.BAD_COMM_FAILURE, "ts": now_iso(), **({"t": t} if t else {"address": a})})
        return {"values": out}

    async def diagnostics(self) -> dict:
        return {**self.stats, "devices": {k: {"state": self.states.get(k), "clock_offset_s": round(m.clock_offset_s) if m.clock_offset_s is not None else None,
                                              **m.stats} for k, m in self.meters.items()},
                "profiles": dict(self.marks)}


_MISSING = object()


def _path(element) -> list:
    if element is None:
        return []
    return [element] if isinstance(element, int) else list(element)


def _key(text: str) -> bytes:
    t = text.strip().replace(" ", "")
    try:
        k = bytes.fromhex(t)
    except ValueError:
        k = t.encode()
    if len(k) != 16:
        raise ConnectorError("CFG_INVALID", "a security suite 0 key has 16 bytes (32 hex digits)")
    return k


def _deviation_of(d: dict, tz, inverted: bool) -> int:
    """The deviation written in selective-access times, so the meter compares them with its own local time: from the
    meter's time zone (Blue Book sign: local time + deviation = UTC), else 0 (UTC)."""
    if tz is None:
        return 0
    offset = int(datetime.now(timezone.utc).astimezone(tz).utcoffset().total_seconds() // 60)
    return offset if inverted else -offset


def _set_sap(link, sap: int) -> int:
    """Switch the client address of a link (for the public client's read of the invocation counter)."""
    from .hdlc import enc_addr
    if isinstance(link, Wrapper):
        old, link.client = link.client, sap
        return old
    old = link.client_value
    link.client_value, link.client = sap, enc_addr(sap, 1)
    return old


def _conformance_names(c: int) -> list[str]:
    names = {11: "block-transfer-with-get", 14: "multiple-references", 19: "get", 20: "set", 21: "selective-access", 23: "action"}
    return [n for bit, n in names.items() if c & (1 << (23 - bit))]
