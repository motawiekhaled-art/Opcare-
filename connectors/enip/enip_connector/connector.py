"""EtherNet/IP connector (spec OSS-DAQ-CON-001 section 15.20), built on opcare_connector_sdk and Opcare's own
EtherNet/IP / CIP code (cip.py, client.py): no third-party CIP library.

Three kinds of device on one source:
  logix  ControlLogix, CompactLogix, GuardLogix, Micro800 — symbolic tags ('Tank_Level', 'Program:Main.Pump[2].Speed',
         'Flags.5'), read in batches with Multiple Service Packet; browse lists controller and program tags and the
         members of structures (UDTs) from the controller's own tag and template lists
  pccc   SLC 500, MicroLogix (and PLC-5 data files they share) — data-file addresses N7:0, F8:1, B3:0/5, T4:0.ACC
  cip    any CIP device (PowerFlex drives, POINT / FLEX I/O adapters, other vendors' adapters) — class / instance /
         attribute with a CIP data type and an optional byte offset (assembly data)

Read-only (spec 12 and 15.20): the only requests are reads (see cip.py). There is no code for Write Tag, Set
Attribute, Forward Open, mode changes or PCCC writes, and the guard refuses anything else.
"""
from __future__ import annotations

import asyncio
import random
import struct
import time
from dataclasses import dataclass, field

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso

from . import cip as C
from .client import EnipClient, list_identity_udp

KINDS = ("logix", "pccc", "cip")
NOT_FOUND = (0x04, 0x05, 0x16, 0x14, 0x106, 0x1F0)


def to_type(v, data_type: str):
    if isinstance(v, list):
        raise TypeError("an array: address one element, e.g. Tag[0]")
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


PCCC_PRODUCTS = ("1747", "1766", "1763", "1762", "1764", "1761", "MICROLOGIX", "SLC", "1785", "PLC-5")


def guess_kind(ident: C.Identity) -> str:
    """Rockwell controllers: SLC 500 / MicroLogix / PLC-5 speak PCCC, the others Logix tags; anything else is CIP."""
    name = ident.product_name.upper()
    if ident.vendor == 1 and name.startswith(PCCC_PRODUCTS):
        return "pccc"
    if ident.vendor == 1 and ident.device_type == 0x0E:
        return "logix"
    return "cip"


def kind_of(a: dict) -> str:
    return "logix" if "tag" in a else "pccc" if "pccc" in a else "cip"


@dataclass
class Dev:
    id: str
    conf: dict
    client: EnipClient
    state: str = "connecting"
    tasks: list = field(default_factory=list)
    wake: asyncio.Event = field(default_factory=asyncio.Event)


class EnipConnector(Connector):
    type = "enip"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.devs: dict[str, Dev] = {}
        self.stats = {"scans": 0, "values": 0, "not_found": 0, "type_errors": 0}
        self.browse_cache: dict = {}

    # ---------------------------------------------------------------- configuration
    def device_of(self, address: dict) -> str:
        return address["device"]

    def devices(self, config: dict) -> list[str]:
        return [d["id"] for d in config["connection"]["devices"]]

    async def validate(self, config: dict) -> list[str]:
        errs, kinds, seen = [], {}, {}
        for d in config["connection"]["devices"]:
            if d["id"] in kinds:
                errs.append(f"connection/devices: device id '{d['id']}' is used twice")
            kinds[d["id"]] = d.get("kind", "logix")
        for p in config["points"]:
            a, tag = p["address"], p["tag_id"]
            given = [k for k in ("tag", "pccc", "class") if k in a]
            if len(given) != 1:
                errs.append(f"{tag}: give exactly one of 'tag' (Logix), 'pccc' (SLC / MicroLogix) or 'class' (CIP object)")
                continue
            if a["device"] not in kinds:
                errs.append(f"{tag}: unknown device '{a['device']}'")
                continue
            kind, dk = kind_of(a), kinds[a["device"]]
            if kind != dk:
                errs.append(f"{tag}: device '{a['device']}' is a {dk} device; this address is for a {kind} device")
                continue
            try:
                if kind == "logix":
                    C.split_tag(a["tag"])
                elif kind == "pccc":
                    pa = C.parse_pccc_address(a["pccc"])
                    if pa.file_type == "ST" and p["data_type"] != "string":
                        errs.append(f"{tag}: {a['pccc']} is a string file: use data type 'string'")
                else:
                    if a.get("cip_type", "UINT") not in C.BY_NAME and a.get("cip_type") not in ("SHORT_STRING", "STRING"):
                        errs.append(f"{tag}: CIP type {a.get('cip_type')} is not supported")
            except C.CipError as exc:
                errs.append(f"{tag}: {exc}")
            key = (a["device"], a.get("tag") or a.get("pccc") or (a.get("class"), a.get("instance"), a.get("attribute"), a.get("offset"), a.get("bit")),
                   p["data_type"])
            if key in seen:
                errs.append(f"{tag}: the same address and data type is already tag {seen[key]}")
            seen[key] = tag
        return errs

    def _blocked(self, request: str) -> None:
        if self.sink:
            self.sink.event("guard.blocked", "critical", f"Blocked EtherNet/IP {request}", attrs={"request": request})

    def _guard(self) -> ReadOnlyGuard:
        return ReadOnlyGuard("enip", ALLOW["enip"], on_block=self._blocked)

    def _client(self, d: dict, config: dict) -> EnipClient:
        timeout = (config.get("acquisition") or {}).get("request_timeout_ms", 5000) / 1000
        return EnipClient(self._guard(), d["host"], d.get("port", C.PORT), d.get("slot"), timeout, config["connection"].get("batch", True))

    async def _with_client(self, dev_conf: dict, config: dict, fn):
        dev = self.devs.get(dev_conf["id"])
        if dev and dev.conf == dev_conf:
            return await fn(dev.client)
        c = self._client(dev_conf, config)
        try:
            await c.open()
            return await fn(c)
        finally:
            await c.close()

    # ---------------------------------------------------------------- lifecycle
    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        for d in config["connection"]["devices"]:
            dev = Dev(d["id"], d, self._client(d, config))
            self.devs[dev.id] = dev
            dev.tasks.append(asyncio.create_task(self._run_device(dev)))

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        if config.get("connection") != self.config.get("connection") or (config.get("acquisition") or {}) != (self.config.get("acquisition") or {}):
            return False
        self.config, self.table = config, table
        for dev in self.devs.values():
            dev.wake.set()
        return True

    async def stop(self) -> None:
        tasks = [t for d in self.devs.values() for t in d.tasks]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for d in self.devs.values():
            await d.client.close()

    def _set_state(self, dev: Dev, state: str, exc: ConnectorError | None = None) -> None:
        if state != dev.state:
            dev.state = state
            self.sink.device_state(dev.id, state, exc)

    async def _run_device(self, dev: Dev) -> None:
        delay = 1.0
        default = (self.config.get("acquisition") or {}).get("default_scan_ms", 1000)
        due: dict[int, float] = {}
        while True:
            points = [p for p in self.table.points.values() if p.address["device"] == dev.id]
            groups: dict[int, list] = {}
            for p in points:
                groups.setdefault(p.scan_ms or default, []).append(p)
            now = time.monotonic()
            todo = [p for ms, ps in groups.items() if now >= due.get(ms, 0) for p in ps]
            try:
                if not dev.client.is_open:
                    await dev.client.open()
                if todo:
                    await self._scan(dev, todo)
                elif not points:
                    await dev.client.identity()               # nothing configured: still check the device answers
                self._set_state(dev, "connected")
                delay = 1.0
                for ms in groups:
                    if now >= due.get(ms, 0):
                        due[ms] = now + ms / 1000
                wait = max(0.01, min((due.get(ms, now) for ms in groups), default=now + default / 1000) - time.monotonic())
                dev.wake.clear()
                try:
                    await asyncio.wait_for(dev.wake.wait(), wait)
                    due.clear()
                except asyncio.TimeoutError:
                    pass
                continue
            except ConnectorError as exc:
                self._set_state(dev, "unreachable", exc)
                await dev.client.close()
            await asyncio.sleep(delay * random.uniform(0.8, 1.2))
            delay = min(delay * 2, 60.0)

    async def _scan(self, dev: Dev, points: list) -> None:
        self.stats["scans"] += 1
        ts = now_iso()
        for p, (v, q, flags) in zip(points, await self._read(dev.client, [(p.address, p.data_type) for p in points])):
            self.stats["values"] += 1
            self.sink.value(p.tag_id, v, q, ts=ts, flags=flags)

    async def _read(self, client: EnipClient, items: list[tuple[dict, str]]) -> list[tuple]:
        """Addresses -> (value, quality, flags). Logix tags go in batches; a bit is taken from its integer."""
        out: list = [None] * len(items)
        logix = [(k, a) for k, (a, _) in enumerate(items) if kind_of(a) == "logix"]
        if logix:
            reads = {}
            for k, a in logix:
                base, bit = C.bit_of(a["tag"])
                reads.setdefault(base, []).append((k, bit))
            names = list(reads)
            results = await client.read_tags([(n, 1) for n in names])
            for n, res in zip(names, results):
                for k, bit in reads[n]:
                    out[k] = self._from_logix(res, items[k][1], bit)
        for k, (a, dt) in enumerate(items):
            if out[k] is not None:
                continue
            try:
                if kind_of(a) == "pccc":
                    v = await client.pccc(C.parse_pccc_address(a["pccc"]))
                else:
                    raw = await client.get_attribute(a["class"], a["instance"], a["attribute"])
                    v = self._cip_value(raw, a)
                out[k] = self._typed(v, dt)
            except C.CipError as exc:
                out[k] = self._cip_error(exc)
        return out

    def _from_logix(self, res, data_type: str, bit: int | None):
        if isinstance(res, C.CipError):
            return self._cip_error(res)
        t, handle, raw = res
        try:
            v = C.decode(t, handle, raw)
        except C.CipError:
            self.stats["type_errors"] += 1
            return None, Q.BAD_CONFIG_ERROR, ["STRUCTURE"]
        if bit is not None:
            if isinstance(v, bool) or not isinstance(v, int):
                return None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"]
            v = bool((v >> bit) & 1)
        return self._typed(v, data_type)

    def _typed(self, v, data_type: str):
        try:
            return to_type(v, data_type), Q.GOOD, []
        except (TypeError, ValueError):
            self.stats["type_errors"] += 1
            return None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"]

    def _cip_error(self, exc: C.CipError):
        if exc.status in NOT_FOUND or "no such file" in str(exc):
            self.stats["not_found"] += 1
            return None, Q.BAD_CONFIG_ERROR, ["NOT_FOUND"]
        if exc.status == 0x0F or "privilege" in str(exc):
            return None, Q.BAD_CONFIG_ERROR, ["PRIVILEGE"]
        if exc.status == 0x08:
            return None, Q.BAD_CONFIG_ERROR, ["NOT_SUPPORTED"]
        return None, Q.BAD, [f"CIP_0x{exc.status & 0xFF:02X}"]

    @staticmethod
    def _cip_value(raw: bytes, a: dict):
        t, off = a.get("cip_type", "UINT"), a.get("offset", 0)
        if t == "SHORT_STRING":
            return raw[off + 1:off + 1 + raw[off]].decode("latin-1", "replace")
        if t == "STRING":
            n = struct.unpack_from("<H", raw, off)[0]
            return raw[off + 2:off + 2 + n].decode("latin-1", "replace")
        code = C.BY_NAME[t]
        size = C.TYPES[code][1]
        if len(raw) < off + size:
            raise C.CipError(0x13, f"the attribute has {len(raw)} byte(s); {t} at offset {off} needs {off + size}")
        v = C.decode(code, None, raw[off:off + size])
        if a.get("bit") is not None:
            return bool((int(v) >> a["bit"]) & 1)
        return v

    # ---------------------------------------------------------------- admin operations
    async def test_connection(self, config: dict) -> dict:
        out = []
        for d in config["connection"]["devices"]:
            t0 = time.monotonic()
            entry: dict = {"id": d["id"]}

            async def fn(c: EnipClient, d=d):
                ident = await c.identity()
                info = {"product": ident.product_name, "vendor": C.VENDORS.get(ident.vendor, f"vendor {ident.vendor}"),
                        "device_type": C.DEVICE_TYPES.get(ident.device_type, f"type {ident.device_type}"), "revision": ident.revision,
                        "serial": ident.serial, "product_code": ident.product_code, "route": f"backplane slot {d['slot']}" if d.get("slot") is not None else "direct"}
                if d.get("kind", "logix") == "logix":
                    try:
                        syms = await c.symbols()
                        info["controller_tags"] = len([s for s in syms if not s.is_system and not s.name.startswith("Program:")])
                        info["programs"] = len([s for s in syms if s.name.startswith("Program:")])
                    except (C.CipError, ConnectorError) as exc:
                        info["tag_list"] = f"not available ({exc})"
                return info
            try:
                entry.update(ok=True, info=await self._with_client(d, config, fn))
            except ConnectorError as exc:
                entry.update(ok=False, error=exc.as_dict())
            except C.CipError as exc:
                entry.update(ok=False, error={"code": "PROTOCOL_ERROR", "message": f"{d['id']}: {exc}"})
            entry["latency_ms"] = round((time.monotonic() - t0) * 1000, 1)
            out.append(entry)
        return {"devices": out}

    async def browse(self, args: dict) -> dict:
        """'' -> the configured devices, and with address 'broadcast' or a host: List Identity discovery.
        'dev' -> Logix controller tags and programs / PCCC data files that answer / CIP identity attributes.
        'dev/Program:Main', 'dev/Tag', 'dev/Program:Main.Udt.Member' -> deeper levels (programs, structures, arrays)."""
        cfg = args.get("config") or self.config
        if not cfg:
            raise ConnectorError("CFG_INVALID", "no configuration to browse")
        devices = {d["id"]: d for d in cfg["connection"]["devices"]}
        path = str(args.get("path") or "")
        if not path:
            items = [{"path": d["id"], "name": d.get("name") or d["id"], "kind": "folder", "has_children": True,
                      "info": {"host": d["host"], "kind": d.get("kind", "logix"), **({"slot": d["slot"]} if d.get("slot") is not None else {})}}
                     for d in devices.values()]
            if args.get("address"):
                known = {(d["host"], d.get("port", C.PORT)) for d in devices.values()}
                for ident in await list_identity_udp(str(args["address"]), int(args.get("port", C.PORT)), min(5.0, float(args.get("listen_s", 2))), self._guard()):
                    if (ident.address, C.PORT) in known:
                        continue
                    kind = guess_kind(ident)
                    did = ("plc" if kind != "cip" else "dev") + "-" + ident.address.replace(".", "-")
                    items.append({"path": f"new:{ident.address}", "name": ident.product_name or ident.address, "kind": "folder", "has_children": False,
                                  "info": {"host": ident.address, "vendor": C.VENDORS.get(ident.vendor, f"vendor {ident.vendor}"),
                                           "device_type": C.DEVICE_TYPES.get(ident.device_type, f"type {ident.device_type}"), "revision": ident.revision,
                                           "serial": ident.serial, "found": True},
                                  "device_entry": {"id": did, "host": ident.address, "kind": kind, "name": ident.product_name}})
            return {"items": items}
        dev_id, _, rest = path.partition("/")
        d = devices.get(dev_id)
        if d is None:
            raise ConnectorError("ADDR_INVALID", f"unknown device '{dev_id}'")
        kind = d.get("kind", "logix")
        limit = min(int(args.get("max_items", 500)), 2000)

        async def fn(c: EnipClient):
            if kind == "pccc":
                return await self._browse_pccc(c, dev_id)
            if kind == "cip":
                return await self._browse_cip(c, dev_id)
            return await self._browse_logix(c, dev_id, rest, limit)
        try:
            return await self._with_client(d, cfg, fn)
        except C.CipError as exc:
            raise ConnectorError("PROTOCOL_ERROR", str(exc)) from None

    async def _browse_logix(self, c: EnipClient, dev_id: str, rest: str, limit: int) -> dict:
        cache = self.browse_cache.setdefault((dev_id, c.host), {"syms": {}, "templates": {}, "t": time.monotonic()})
        if time.monotonic() - cache["t"] > 120:
            cache.update(syms={}, templates={}, t=time.monotonic())

        async def syms(program):
            if program not in cache["syms"]:
                cache["syms"][program] = await c.symbols(program)
            return cache["syms"][program]

        async def template(inst):
            if inst not in cache["templates"]:
                cache["templates"][inst] = await c.template(inst)
            return cache["templates"][inst]

        items: list[dict] = []
        leaves: list[tuple[int, str]] = []

        def add_symbol(full: str, name: str, type_code: int, dims: tuple, tmpl_name: str | None = None, info_extra=None):
            is_struct = bool(type_code & 0x8000)
            atomic = type_code & 0x00FF
            if dims:
                items.append({"path": f"{dev_id}/{full}[]", "name": f"{name}[{','.join(map(str, dims))}]", "kind": "folder", "has_children": True,
                              "info": {"type": (tmpl_name or C.TYPES.get(atomic, ('?',))[0]) + f"[{','.join(map(str, dims))}]", **(info_extra or {})}})
            elif is_struct:
                items.append({"path": f"{dev_id}/{full}", "name": name, "kind": "folder", "has_children": True,
                              "info": {"type": tmpl_name or "structure", **(info_extra or {})}})
            elif atomic in C.TYPES:
                tname = C.TYPES[atomic][0]
                dt = "bool" if tname == "BOOL" else "float" if tname in ("REAL", "LREAL") else "int"
                leaves.append((len(items), full))
                items.append({"path": f"{dev_id}/{full}", "name": name, "kind": "variable", "has_children": False,
                              "address": {"device": dev_id, "tag": full}, "data_type": dt, "info": {"type": tname, **(info_extra or {})}})

        if not rest or rest.startswith("Program:") and "." not in rest and not rest.endswith("[]"):
            program = rest or None
            for s in await syms(program):
                if s.is_system and not s.name.startswith("Program:"):
                    continue
                if s.name.startswith("Program:"):
                    if not program:
                        items.append({"path": f"{dev_id}/{s.name}", "name": s.name, "kind": "folder", "has_children": True, "info": {"type": "program"}})
                    continue
                full = f"{program}.{s.name}" if program else s.name
                tmpl = (await template(s.template))[0] if s.is_struct else None
                if tmpl == "ASCIISTRING82" or s.template == C.STRING_HANDLE or (s.is_struct and tmpl == "STRING"):
                    leaves.append((len(items), full))
                    items.append({"path": f"{dev_id}/{full}", "name": s.name, "kind": "variable", "has_children": False,
                                  "address": {"device": dev_id, "tag": full}, "data_type": "string", "info": {"type": "STRING"}})
                    continue
                add_symbol(full, s.name, s.type_code, s.dims, tmpl)
                if len(items) >= limit:
                    break
        elif rest.endswith("[]"):
            base = rest[:-2]
            sym = await self._find_symbol(base, syms)
            n = min(sym.dims[0] if sym and sym.dims else 0, limit, 100)
            for i in range(n):
                add_symbol(f"{base}[{i}]", f"[{i}]", sym.type_code & ~0x6000, (), None)
        else:
            sym_type = await self._member_type(rest, syms, template)
            if sym_type is None or not sym_type & 0x8000:
                raise ConnectorError("ADDR_INVALID", f"'{rest}' is not a structure")
            tname, _size, members = await template(sym_type & 0x0FFF)
            for m in members:
                if m.name.startswith(("ZZZZZZZZZZ", "__")):
                    continue                              # hidden host members of BOOLs
                dims = (m.info,) if m.info and m.type_code & 0x2000 else ()
                sub_t = (await template(m.type_code & 0x0FFF))[0] if m.type_code & 0x8000 else None
                add_symbol(f"{rest}.{m.name}", m.name, m.type_code, dims, sub_t)
        if leaves:                                        # sample values, in batches
            results = await c.read_tags([(full, 1) for _, full in leaves[:200]])
            for (k, _), res in zip(leaves, results):
                if isinstance(res, tuple):
                    try:
                        items[k]["info"]["sample"] = str(C.decode(*res))
                    except C.CipError:
                        pass
        return {"items": items}

    @staticmethod
    async def _find_symbol(full: str, syms):
        program, name = (full.split(".", 1) if full.startswith("Program:") else (None, full))
        for s in await syms(program):
            if s.name == name:
                return s
        return None

    async def _member_type(self, full: str, syms, template) -> int | None:
        parts = C.split_tag(full)
        program = parts.pop(0) if str(parts[0]).startswith("Program:") else None
        first = parts.pop(0)
        sym = next((s for s in await syms(program) if s.name == first), None)
        if sym is None:
            return None
        t = sym.type_code
        if parts and isinstance(parts[0], int):
            t &= ~0x6000
            while parts and isinstance(parts[0], int):
                parts.pop(0)
        for p in parts:
            if isinstance(p, int):
                t &= ~0x6000
                continue
            if not t & 0x8000:
                return None
            _, _, members = await template(t & 0x0FFF)
            m = next((m for m in members if m.name == p), None)
            if m is None:
                return None
            t = m.type_code
        return t

    async def _browse_pccc(self, c: EnipClient, dev_id: str) -> dict:
        probes = ["N7:0", "N7:1", "N7:2", "N7:3", "F8:0", "F8:1", "B3:0", "T4:0.ACC", "T4:0.PRE", "C5:0.ACC", "S:1", "I:0", "O:0",
                  "N10:0", "N11:0", "F12:0", "L9:0", "ST9:0"]
        items = []
        for a in probes:
            try:
                v = await c.pccc(C.parse_pccc_address(a))
            except C.CipError:
                continue
            ft = C.parse_pccc_address(a).file_type
            items.append({"path": f"{dev_id}/{a}", "name": a, "kind": "variable", "has_children": False, "address": {"device": dev_id, "pccc": a},
                          "data_type": "float" if ft == "F" else "string" if ft == "ST" else "int",
                          "info": {"sample": str(v), "type": {"N": "integer", "F": "float", "B": "bits", "T": "timer", "C": "counter", "S": "status",
                                                              "I": "input", "O": "output", "L": "long", "ST": "string"}.get(ft, ft)}})
        return {"items": items, "note": "SLC / MicroLogix files that answer at element 0; add any other address (N7:25, B3:4/7 …) by hand"}

    async def _browse_cip(self, c: EnipClient, dev_id: str) -> dict:
        attrs = [(1, "Vendor ID", "UINT"), (2, "Device type", "UINT"), (3, "Product code", "UINT"), (5, "Status", "WORD"),
                 (6, "Serial number", "UDINT"), (7, "Product name", "SHORT_STRING")]
        items = []
        for attr, name, t in attrs:
            try:
                raw = await c.get_attribute(0x01, 1, attr)
                v = self._cip_value(raw, {"cip_type": t})
            except C.CipError:
                continue
            items.append({"path": f"{dev_id}/1/1/{attr}", "name": f"Identity › {name}", "kind": "variable", "has_children": False,
                          "address": {"device": dev_id, "class": 1, "instance": 1, "attribute": attr, "cip_type": t},
                          "data_type": "string" if "STRING" in t else "int", "info": {"sample": str(v), "type": t}})
        return {"items": items, "note": "Other objects (drive parameters class 0x0F, assemblies class 0x04 …): add class / instance / attribute from the device's EDS or manual"}

    async def read_now(self, args: dict) -> dict:
        wanted = []
        for t in args.get("tag_ids") or []:
            p = self.table.points.get(t) if self.table else None
            if p is None:
                raise ConnectorError("POINT_NOT_FOUND", f"no point {t}")
            wanted.append((t, p.address, p.data_type))
        for a in args.get("addresses") or []:
            wanted.append((None, a["address"], a.get("data_type", "float")))
        if len(wanted) > 200:
            raise ConnectorError("CFG_INVALID", "read_now takes at most 200 points")
        by_dev: dict[str, list] = {}
        for k, (tag, a, dt) in enumerate(wanted):
            by_dev.setdefault(a.get("device"), []).append(k)
        out: list = [None] * len(wanted)
        for dev_id, ks in by_dev.items():
            dev = self.devs.get(dev_id)
            if dev is None:
                for k in ks:
                    out[k] = (None, Q.BAD_CONFIG_ERROR, [])
                continue
            try:
                res = await self._read(dev.client, [(wanted[k][1], wanted[k][2]) for k in ks])
            except ConnectorError:
                res = [(None, Q.BAD_COMM_FAILURE, [])] * len(ks)
            for k, r in zip(ks, res):
                out[k] = r
        values = []
        for (tag, a, _), (v, q, _f) in zip(wanted, out):
            values.append({"v": v, "q": q, "ts": now_iso(), **({"t": tag} if tag else {"address": a})})
        return {"values": values}

    async def diagnostics(self) -> dict:
        return {**self.stats, "devices": {d.id: {"state": d.state, "kind": d.conf.get("kind", "logix"), "host": d.conf["host"],
                                                 "last_ms": d.client.last_ms, **d.client.stats} for d in self.devs.values()}}
