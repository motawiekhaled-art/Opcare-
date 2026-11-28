"""BACnet/IP client connector (spec OSS-DAQ-CON-001 section 15.10), built on opcare_connector_sdk and our own BACnet
stack (tags.py, apdu.py, client.py): no third-party BACnet library.

Reads building automation controllers, plant controllers and meters (Siemens Desigo PXC, Johnson Controls Metasys,
Honeywell, Schneider EcoStruxure Building, Trane, Carrier, Distech, Delta Controls, Tridium Niagara ...) over
BACnet/IP, and MS/TP devices behind BACnet routers: ReadPropertyMultiple polling (ReadProperty for devices without
it), change-of-value subscriptions, status-flags as quality, object-list browsing.

Read-only (spec 12 and 15.10): the stack only builds ReadProperty, ReadPropertyMultiple, SubscribeCOV, the SimpleACK
that confirms a received COV notification, and SegmentACK. There is no code for writes, commands, time sync,
reinitialise or device communication control.
"""
from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass, field

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso

from . import apdu as A
from . import tags as T
from .client import BacnetClient, BacnetError, Peer

DEVICE_TYPE, OBJECT_ID, OBJECT_LIST, OBJECT_NAME, PV, SF = 8, 75, 76, 77, 85, 111
ANALOG = {0, 1, 2, 46}                     # AI, AO, AV, large analog value
BINARY = {3, 4, 5}
MULTI = {13, 14, 19}
COV_TYPES = ANALOG | BINARY | MULTI | {23, 45, 48}
ADDABLE = {A.OBJECT_TYPES[n] for n in ("analog-input", "analog-output", "analog-value", "binary-input",
                                         "binary-output", "binary-value", "multi-state-input", "multi-state-output",
                                         "multi-state-value", "accumulator", "pulse-converter", "integer-value",
                                         "positive-integer-value", "large-analog-value", "characterstring-value", "loop")}
PV_TYPES = {"binary": ("bool", "int", "enum", "string"), "multi": ("int", "enum", "string", "float"),
            "analog": ("float", "int", "string"), "text": ("string",)}
ERROR_FLAGS = {31: (Q.BAD_CONFIG_ERROR, "UNKNOWN_OBJECT"), 32: (Q.BAD_CONFIG_ERROR, "UNKNOWN_PROPERTY"),
               42: (Q.BAD_CONFIG_ERROR, "INVALID_INDEX"), 50: (Q.BAD_CONFIG_ERROR, "INVALID_INDEX"),
               27: (Q.BAD_CONFIG_ERROR, "ACCESS_DENIED")}


def pv_kind(obj_type: int) -> str:
    return "binary" if obj_type in BINARY else "multi" if obj_type in MULTI else \
        "text" if obj_type == A.OBJECT_TYPES["characterstring-value"] else "analog"


def default_data_type(obj_type: int) -> str:
    return {"binary": "bool", "multi": "string", "text": "string"}.get(pv_kind(obj_type), "float")   # multi: state-text


def status_quality(sf) -> tuple[int, list[str]]:
    """status-flags {in-alarm, fault, overridden, out-of-service} -> (quality, flags), spec 15.10."""
    if not isinstance(sf, T.BitString):
        return Q.GOOD, []
    flags = [n for i, n in enumerate(("IN_ALARM", "FAULT", "OVERRIDDEN", "OUT_OF_SERVICE")) if sf[i]]
    if sf[1]:
        return Q.BAD_DEVICE_FAILURE, flags
    if sf[3]:
        return Q.UNCERTAIN, flags
    if sf[2]:
        return Q.GOOD_LOCAL_OVERRIDE, flags
    return Q.GOOD, flags


def error_quality(error_class: int, error_code: int) -> tuple[int, list[str]]:
    q, flag = ERROR_FLAGS.get(error_code, (Q.BAD, None))
    if flag:
        return q, [flag]
    return q, [f"ERROR:{A.ERROR_CODES.get(error_code, error_code)}"[:32]]           # flags are at most 32 characters


def text_of(v) -> str:
    if isinstance(v, list):
        return ", ".join(text_of(x) for x in v)
    if isinstance(v, T.ObjectId):
        return f"{A.object_name(v.type)} {v.instance}"
    if isinstance(v, T.BitString):
        return "".join("1" if b else "0" for b in v.bits)
    if isinstance(v, bytes):
        return v.hex()
    if isinstance(v, dict):
        return text_of(list(v.values())[0] if v else "")
    return str(v)


def coerce(obj_type: int, prop: int, values: list, data_type: str, texts: dict | None = None):
    """Property value(s) -> configured data type. Raises TypeError when it does not fit (spec 15.10 mapping)."""
    v = values[0] if len(values) == 1 else values
    if data_type == "string":
        if prop == PV and obj_type in MULTI and isinstance(v, int) and texts and texts.get("states"):
            states = texts["states"]
            return states[v - 1] if 1 <= v <= len(states) else str(int(v))
        if prop == PV and obj_type in BINARY and isinstance(v, int) and texts is not None:
            return (texts.get("active") or "active") if v else (texts.get("inactive") or "inactive")
        if prop == PV and obj_type in BINARY and isinstance(v, int):
            return "active" if v else "inactive"
        return text_of(v)
    if isinstance(v, list) or v is None:
        raise TypeError("not a single value")
    if data_type == "bool":
        if isinstance(v, bool):
            return v
        if isinstance(v, int) and int(v) in (0, 1):
            return bool(v)
        raise TypeError("not an on/off value")
    if data_type in ("int", "enum"):
        if isinstance(v, (bool, int)):
            return int(v)
        if isinstance(v, float) and v.is_integer():
            return int(v)
        raise TypeError("not a whole number")
    if data_type == "float":
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return float(v)
        raise TypeError("not a number")
    raise TypeError(f"unknown data type {data_type}")


@dataclass
class Dev:
    id: str
    peer: Peer
    instance: int | None
    name: str = ""
    state: str = "connecting"
    rpm: bool = True
    subs: dict = field(default_factory=dict)          # (type, instance) -> (pid, renew at)
    cov_failed: set = field(default_factory=set)
    texts: dict = field(default_factory=dict)         # (type, instance) -> {"states": [...], "active", "inactive"}
    task: asyncio.Task | None = None
    wake: asyncio.Event = field(default_factory=asyncio.Event)


class BacnetConnector(Connector):
    type = "bacnet"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.client: BacnetClient | None = None
        self.devs: dict[str, Dev] = {}
        self.pids: dict[int, tuple[str, tuple]] = {}
        self.pid_base = random.randint(1, 1 << 20)
        self.stats = {"polls": 0, "values": 0, "cov_values": 0, "cov_subscriptions": 0, "cov_rejected": 0,
                      "type_errors": 0, "rpm_fallbacks": 0}

    # ---------------------------------------------------------------- configuration
    def device_of(self, address: dict) -> str:
        return address["device"]

    def devices(self, config: dict) -> list[str]:
        return [d["id"] for d in config["connection"]["devices"]]

    async def validate(self, config: dict) -> list[str]:
        errs, ids, seen = [], set(), {}
        for d in config["connection"]["devices"]:
            if d["id"] in ids:
                errs.append(f"connection/devices: device id '{d['id']}' is used twice")
            ids.add(d["id"])
        for p in config["points"]:
            a = p["address"]
            if a["device"] not in ids:
                errs.append(f"{p['tag_id']}: unknown device '{a['device']}'")
            try:
                prop = A.property_id(a.get("property", "present-value"))
            except A.ApduError as exc:
                errs.append(f"{p['tag_id']}: {exc}")
                continue
            t = A.object_type(a["object_type"])
            if prop == PV and p["data_type"] not in PV_TYPES[pv_kind(t)]:
                errs.append(f"{p['tag_id']}: the present-value of a {a['object_type']} cannot be '{p['data_type']}' "
                            f"(use {' or '.join(PV_TYPES[pv_kind(t)])})")
            key = (a["device"], t, a["instance"], prop, a.get("index"), p["data_type"])
            if key in seen:                                  # the same property as another data type is fine
                errs.append(f"{p['tag_id']}: the same property and data type is already tag {seen[key]}")
            seen[key] = p["tag_id"]
        return errs

    def _acq(self, config: dict | None = None) -> dict:
        return (config or self.config).get("acquisition") or {}

    def _blocked(self, request: str) -> None:
        if self.sink:
            self.sink.event("guard.blocked", "critical", f"Blocked BACnet {request}", attrs={"request": request})

    def _make_client(self, config: dict, on_cov=None) -> BacnetClient:
        conn = config["connection"]
        return BacnetClient(ReadOnlyGuard("bacnet", ALLOW["bacnet"], on_block=self._blocked),
                            local_port=conn.get("local_port", 0), timeout=conn.get("apdu_timeout_ms", 3000) / 1000,
                            retries=conn.get("retries", 2), on_cov=on_cov)

    @staticmethod
    def _peer(d: dict) -> Peer:
        return Peer(d["host"], d.get("port", 47808), d.get("network"), bytes.fromhex(d["mac"]) if d.get("mac") else None)

    # ---------------------------------------------------------------- lifecycle
    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        self.client = self._make_client(config, self._on_cov)
        await self.client.open()
        for d in config["connection"]["devices"]:
            dev = Dev(d["id"], self._peer(d), d.get("device_instance"), d.get("name", ""))
            self.devs[dev.id] = dev
            dev.task = asyncio.create_task(self._run_device(dev))

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        if config.get("connection") != self.config.get("connection") or self._acq(config) != self._acq():
            return False
        self.config, self.table = config, table
        for dev in self.devs.values():
            dev.wake.set()                                   # subscribe and read the new points now
        return True

    async def stop(self) -> None:
        tasks = [d.task for d in self.devs.values() if d.task]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self.client:
            for dev in self.devs.values():                   # cancel subscriptions (best effort, short)
                for (t, i), (pid, _) in list(dev.subs.items()):
                    try:
                        await asyncio.wait_for(self.client.cancel_cov(dev.peer, pid, t, i), 1.0)
                    except (ConnectorError, BacnetError, asyncio.TimeoutError):
                        pass
            await self.client.close()
            self.client = None

    def _points(self, dev: Dev) -> list:
        return [p for p in self.table.points.values() if p.address["device"] == dev.id]

    def _set_state(self, dev: Dev, state: str, exc: ConnectorError | None = None) -> None:
        if state != dev.state:
            dev.state = state
            self.sink.device_state(dev.id, state, exc)

    async def _run_device(self, dev: Dev) -> None:
        delay = 1.0
        while True:
            try:
                await self._resolve(dev)
                if self._acq().get("cov"):
                    await self._subscribe_all(dev)
                await self._read_points(dev, self._points(dev))      # every point once, COV ones included
                self._set_state(dev, "connected")
                delay = 1.0
                await self._poll_loop(dev)
            except ConnectorError as exc:
                dev.subs.clear()
                self._set_state(dev, "unreachable", exc)
            await asyncio.sleep(delay * random.uniform(0.8, 1.2))
            delay = min(delay * 2, 60.0)

    async def _resolve(self, dev: Dev) -> None:
        if dev.instance is not None:
            return
        try:
            vals = await self.client.read_property(dev.peer, DEVICE_TYPE, T.WILDCARD_INSTANCE, OBJECT_ID)
        except BacnetError as exc:
            raise ConnectorError("ADDR_INVALID", f"device {dev.peer} does not tell its instance ({exc.text}): "
                                                 "set device_instance") from None
        if not vals or not isinstance(vals[0], T.ObjectId):
            raise ConnectorError("PROTOCOL_ERROR", f"device {dev.peer} answered the instance query without an object id")
        dev.instance = vals[0].instance

    async def _poll_loop(self, dev: Dev) -> None:
        scan = self._acq().get("default_scan_ms", 1000) / 1000
        while True:
            try:
                await asyncio.wait_for(dev.wake.wait(), scan)
                dev.wake.clear()
                if self._acq().get("cov"):
                    await self._subscribe_all(dev)
                await self._read_points(dev, self._points(dev))
                continue
            except asyncio.TimeoutError:
                pass
            t0 = time.monotonic()
            if self._acq().get("cov"):
                await self._renew(dev)
            polled = [p for p in self._points(dev) if not self._by_cov(dev, p)]
            if polled:
                await self._read_points(dev, polled)
            else:                                            # everything comes by COV: still notice a dead device
                await self.client.read_property(dev.peer, DEVICE_TYPE, dev.instance, 112)     # system-status
            self.sink.device_ok(dev.id)
            if time.monotonic() - t0 > scan:
                self.sink.scan_overrun(int(scan * 1000))

    # ---------------------------------------------------------------- COV
    def _by_cov(self, dev: Dev, p) -> bool:
        a = p.address
        return (A.property_id(a.get("property", "present-value")) in (PV, SF) and a.get("index") is None
                and (A.object_type(a["object_type"]), a["instance"]) in dev.subs)

    async def _subscribe_all(self, dev: Dev) -> None:
        acq = self._acq()
        wanted = {(A.object_type(p.address["object_type"]), p.address["instance"]) for p in self._points(dev)
                  if A.property_id(p.address.get("property", "present-value")) == PV}
        for obj in sorted(wanted):
            if obj in dev.subs or obj in dev.cov_failed or obj[0] not in COV_TYPES:
                continue
            pid = self.pid_base + len(self.pids) + 1
            self.pids[pid] = (dev.id, obj)                   # before subscribing: the first notification comes at once
            try:
                await self.client.subscribe_cov(dev.peer, pid, *obj, acq.get("cov_confirmed", False),
                                                acq.get("cov_lifetime_s", 300))
            except (BacnetError, ConnectorError) as exc:
                del self.pids[pid]
                if isinstance(exc, ConnectorError):
                    raise
                dev.cov_failed.add(obj)
                self.stats["cov_rejected"] += 1
                self.sink.event("config.rejected", "low", f"Device {dev.id} rejected change-of-value for "
                                f"{A.object_name(obj[0])} {obj[1]} ({exc.text}): it is polled instead",
                                device=dev.id, attrs={"object": f"{A.object_name(obj[0])}:{obj[1]}"})
                continue
            dev.subs[obj] = (pid, time.monotonic() + acq.get("cov_lifetime_s", 300) * 2 / 3)
            self.stats["cov_subscriptions"] += 1

    async def _renew(self, dev: Dev) -> None:
        acq, now = self._acq(), time.monotonic()
        for obj, (pid, renew_at) in list(dev.subs.items()):
            if now >= renew_at:
                await self.client.subscribe_cov(dev.peer, pid, *obj, acq.get("cov_confirmed", False),
                                                acq.get("cov_lifetime_s", 300))
                dev.subs[obj] = (pid, now + acq.get("cov_lifetime_s", 300) * 2 / 3)

    def _on_cov(self, source: Peer, note: A.CovNotification) -> None:
        dev_id, obj = self.pids.get(note.pid, (None, None))
        dev = self.devs.get(dev_id)
        if dev is None or obj != (note.object.type, note.object.instance):
            return
        props = {r.prop: r.values for r in note.values}
        self.stats["cov_values"] += 1
        for p in self._points(dev):
            a = p.address
            if (A.object_type(a["object_type"]), a["instance"]) != obj or a.get("index") is not None:
                continue
            prop = A.property_id(a.get("property", "present-value"))
            if prop in props:
                self._publish(dev, p, prop, props[prop], (props.get(SF) or [None])[0])
        self.sink.device_ok(dev.id)

    # ---------------------------------------------------------------- reading
    async def _texts(self, dev: Dev, obj: tuple) -> dict:
        if obj not in dev.texts:
            texts: dict = {}
            try:
                if obj[0] in MULTI:
                    texts["states"] = [str(x) for x in await self.client.read_property(dev.peer, *obj, 110)]
                else:
                    res = await self.client.read_multiple(dev.peer, [(*obj, [(4, None), (46, None)])])
                    for r in res[0].results:
                        if r.values:
                            texts["active" if r.prop == 4 else "inactive"] = str(r.values[0])
            except BacnetError:
                pass
            dev.texts[obj] = texts
        return dev.texts[obj]

    async def _read_points(self, dev: Dev, points: list) -> None:
        """Reads points with ReadPropertyMultiple (present-value with status-flags), batched; ReadProperty for
        devices that do not support it. Publishes every value."""
        if not points:
            return
        sf_too = self._acq().get("read_status_flags", True)
        for p in points:
            a = p.address
            obj = (A.object_type(a["object_type"]), a["instance"])
            if p.data_type == "string" and A.property_id(a.get("property", "present-value")) == PV and obj[0] in BINARY | MULTI:
                await self._texts(dev, obj)
        refs: dict[tuple, set] = {}
        for p in points:
            a = p.address
            obj = (A.object_type(a["object_type"]), a["instance"])
            prop = A.property_id(a.get("property", "present-value"))
            refs.setdefault(obj, set()).add((prop, a.get("index")))
            if sf_too and prop == PV and obj[0] in ADDABLE:
                refs[obj].add((SF, None))
        results = await self._read_refs(dev, refs)
        self.stats["polls"] += 1
        for p in points:
            a = p.address
            obj = (A.object_type(a["object_type"]), a["instance"])
            prop = A.property_id(a.get("property", "present-value"))
            r = results.get((obj, prop, a.get("index")))
            sf = results.get((obj, SF, None))
            if r is None:
                continue
            if isinstance(r, A.PropertyError):
                q, flags = error_quality(r.error_class, r.error_code)
                self.sink.value(p.tag_id, None, q, flags=flags)
                continue
            self._publish(dev, p, prop, r, sf[0] if isinstance(sf, list) and sf else None)

    async def _read_refs(self, dev: Dev, refs: dict) -> dict:
        """{(type, inst): {(prop, index)}} -> {((type, inst), prop, index): values list or PropertyError}"""
        out: dict = {}
        flat = [(obj, pi) for obj, pis in refs.items() for pi in sorted(pis, key=lambda x: (x[0], x[1] or -1))]
        if dev.rpm:
            size = self.config["connection"].get("max_properties_per_request", 50) if self.config else 50
            for i in range(0, len(flat), size):
                chunk = flat[i:i + size]
                specs: dict[tuple, list] = {}
                for obj, pi in chunk:
                    specs.setdefault(obj, []).append(pi)
                try:
                    res = await self.client.read_multiple(dev.peer, [(*obj, pis) for obj, pis in specs.items()])
                except BacnetError as exc:
                    if exc.kind == "reject" or (exc.kind == "error" and exc.error_code in (29, 45)) or \
                            (exc.kind == "abort" and exc.reason in (4, 11)):
                        dev.rpm = False                      # no ReadPropertyMultiple (or answers too long)
                        self.stats["rpm_fallbacks"] += 1
                        return await self._read_refs(dev, refs)
                    for obj, (prop, idx) in chunk:           # the whole request failed: read one by one
                        out.update(await self._read_one(dev, obj, prop, idx))
                    continue
                for o in res:
                    for r in o.results:
                        key = ((o.object.type, o.object.instance), r.prop, r.index)
                        out[key] = r.error if r.error else r.values
            return out
        for obj, (prop, idx) in flat:
            out.update(await self._read_one(dev, obj, prop, idx))
        return out

    async def _read_one(self, dev: Dev, obj: tuple, prop: int, idx: int | None) -> dict:
        try:
            return {(obj, prop, idx): await self.client.read_property(dev.peer, *obj, prop, idx)}
        except BacnetError as exc:
            return {(obj, prop, idx): A.PropertyError(exc.error_class if exc.kind == "error" else 7,
                                                      exc.error_code if exc.kind == "error" else 0)}

    def _publish(self, dev: Dev, p, prop: int, values: list, sf) -> None:
        a = p.address
        obj = (A.object_type(a["object_type"]), a["instance"])
        q, flags = status_quality(sf) if prop == PV else (Q.GOOD, [])
        self.stats["values"] += 1
        if Q.is_bad(q):
            self.sink.value(p.tag_id, None, q, flags=flags)
            return
        try:
            v = coerce(obj[0], prop, values, p.data_type, dev.texts.get(obj))
        except TypeError:
            self.stats["type_errors"] += 1
            self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, flags=["TYPE_MISMATCH"])
            return
        self.sink.value(p.tag_id, v, q, flags=flags)

    # ---------------------------------------------------------------- admin operations
    async def _with_client(self, config: dict, fn):
        if self.client is not None and config.get("connection", {}).get("local_port", 0) == \
                self.config.get("connection", {}).get("local_port", 0):
            return await fn(self.client)
        c = self._make_client(config)
        await c.open()
        try:
            return await fn(c)
        finally:
            await c.close()

    async def _instance(self, c: BacnetClient, d: dict) -> int:
        if d.get("device_instance") is not None:
            return d["device_instance"]
        known = self.devs.get(d["id"])
        if known and known.instance is not None and known.peer == self._peer(d):
            return known.instance
        vals = await c.read_property(self._peer(d), DEVICE_TYPE, T.WILDCARD_INSTANCE, OBJECT_ID)
        return vals[0].instance

    async def _device_info(self, c: BacnetClient, d: dict) -> dict:
        inst = await self._instance(c, d)
        props = [(OBJECT_NAME, None), (121, None), (70, None), (44, None), (139, None), (62, None), (107, None),
                 (OBJECT_LIST, 0)]
        try:
            res = (await c.read_multiple(self._peer(d), [(DEVICE_TYPE, inst, props)]))[0].results
            got = {r.prop: (r.values[0] if r.values else None) for r in res if not r.error}
        except BacnetError as exc:
            if exc.kind != "reject" and not (exc.kind == "error" and exc.error_code in (29, 45)):
                raise
            got = {}
            for prop, idx in props:
                try:
                    got[prop] = (await c.read_property(self._peer(d), DEVICE_TYPE, inst, prop, idx))[0]
                except BacnetError:
                    pass
        seg = {0: "both", 1: "transmit", 2: "receive", 3: "none"}.get(got.get(107))
        return {k: v for k, v in {"device_instance": inst, "name": got.get(OBJECT_NAME), "vendor": got.get(121),
                                  "model": got.get(70), "firmware": got.get(44), "protocol_revision": got.get(139),
                                  "max_apdu": got.get(62), "segmentation": seg, "objects": got.get(OBJECT_LIST),
                                  "via": f"network {d['network']}, MAC {d['mac']}" if d.get("network") else None}.items()
                if v is not None}

    async def test_connection(self, config: dict) -> dict:
        async def fn(c: BacnetClient):
            out = []
            for d in config["connection"]["devices"]:
                t0 = time.monotonic()
                entry: dict = {"id": d["id"]}
                try:
                    entry.update(ok=True, info=await self._device_info(c, d))
                except ConnectorError as exc:
                    entry.update(ok=False, error=exc.as_dict())
                except BacnetError as exc:
                    entry.update(ok=False, error={"code": "ADDR_INVALID", "message": f"device {d['id']} answered {exc.text}"})
                entry["latency_ms"] = round((time.monotonic() - t0) * 1000, 1)
                out.append(entry)
            return {"devices": out}
        return await self._with_client(config, fn)

    async def browse(self, args: dict) -> dict:
        cfg = args.get("config") or self.config
        if not cfg:
            raise ConnectorError("CFG_INVALID", "no configuration to browse")
        path = str(args.get("path") or "")
        max_items = min(int(args.get("max_items", 2000)), 5000)
        devices = {d["id"]: d for d in cfg["connection"]["devices"]}

        async def fn(c: BacnetClient):
            if not path:
                items = []
                for d in devices.values():
                    try:
                        info = await self._device_info(c, d)
                        items.append({"path": d["id"], "name": f"{d['id']} · {info.get('name', '')}".rstrip(" ·"),
                                      "kind": "folder", "has_children": True, "info": info})
                    except (ConnectorError, BacnetError) as exc:
                        items.append({"path": d["id"], "name": d["id"], "kind": "folder", "has_children": False,
                                      "info": {"error": getattr(exc, "message", None) or str(exc)}})
                return {"items": items}
            dev_id, _, offset = path.partition(">")
            if dev_id not in devices:
                raise ConnectorError("ADDR_INVALID", f"unknown device '{dev_id}'")
            return await self._browse_objects(c, devices[dev_id], int(offset or 0), max_items, cfg)
        return await self._with_client(cfg, fn)

    async def _browse_objects(self, c: BacnetClient, d: dict, offset: int, max_items: int, cfg: dict) -> dict:
        peer, inst = self._peer(d), await self._instance(c, d)
        count = (await c.read_property(peer, DEVICE_TYPE, inst, OBJECT_LIST, 0))[0]
        batch = cfg["connection"].get("max_properties_per_request", 50)
        end = min(count, offset + max_items)
        ids: list[T.ObjectId] = []
        for i in range(offset + 1, end + 1, batch):          # element by element: no segmentation needed
            idx = list(range(i, min(end, i + batch - 1) + 1))
            try:
                res = await c.read_multiple(peer, [(DEVICE_TYPE, inst, [(OBJECT_LIST, k) for k in idx])])
                ids += [r.values[0] for r in res[0].results if r.values]
            except BacnetError:
                for k in idx:
                    ids += (await c.read_property(peer, DEVICE_TYPE, inst, OBJECT_LIST, k))[:1]
        objs = [o for o in ids if isinstance(o, T.ObjectId) and o.type in ADDABLE]
        details: dict = {}
        per = max(1, batch // 5)
        for i in range(0, len(objs), per):
            chunk = objs[i:i + per]
            wanted = [(OBJECT_NAME, None), (PV, None), (SF, None), (117, None), (28, None)]
            try:
                res = await c.read_multiple(peer, [(o.type, o.instance, wanted if o.type in ANALOG else wanted[:3] + wanted[4:])
                                                   for o in chunk])
                for r in res:
                    details[r.object] = {x.prop: (x.values[0] if x.values else None) for x in r.results if not x.error}
            except BacnetError:
                for o in chunk:
                    got = {}
                    for prop in (OBJECT_NAME, PV):
                        try:
                            got[prop] = (await c.read_property(peer, o.type, o.instance, prop))[0]
                        except BacnetError:
                            pass
                    details[o] = got
        items = []
        for o in objs:
            det = details.get(o, {})
            sample = det.get(PV)
            q, flags = status_quality(det.get(SF))
            info = {"type": A.object_name(o.type), "sample": text_of(sample)[:40] if sample is not None else "", "quality": q}
            if det.get(117) is not None and int(det[117]) in A.UNITS:
                info["unit"] = A.UNITS[int(det[117])]
            if det.get(28):
                info["description"] = str(det[28])[:100]
            if flags:
                info["flags"] = ", ".join(flags)
            items.append({"path": f"{d['id']}/{A.object_name(o.type)}:{o.instance}",
                          "name": str(det.get(OBJECT_NAME) or f"{A.object_name(o.type)} {o.instance}"),
                          "kind": "variable", "has_children": False,
                          "address": {"device": d["id"], "object_type": A.object_name(o.type), "instance": o.instance},
                          "data_type": default_data_type(o.type), "info": info})
        out = {"items": items}
        if end < count:
            out["next_path"] = f"{d['id']}>{end}"
        return out

    async def read_now(self, args: dict) -> dict:
        wanted: list[tuple[str | None, dict, str]] = []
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
            entry: dict = {"ts": None}
            if dev is None or dev.instance is None:
                entry.update(v=None, q=Q.BAD_COMM_FAILURE if dev else Q.BAD_CONFIG_ERROR)
            else:
                obj = (A.object_type(a["object_type"]), a["instance"])
                prop = A.property_id(a.get("property", "present-value"))
                try:
                    res = await self._read_refs(dev, {obj: {(prop, a.get("index"))} | ({(SF, None)} if prop == PV else set())})
                    r, sf = res.get((obj, prop, a.get("index"))), res.get((obj, SF, None))
                    if isinstance(r, A.PropertyError) or r is None:
                        entry.update(v=None, q=error_quality(r.error_class, r.error_code)[0] if r else Q.BAD)
                    else:
                        q = status_quality(sf[0] if isinstance(sf, list) and sf else None)[0] if prop == PV else Q.GOOD
                        entry.update(v=None if Q.is_bad(q) else coerce(obj[0], prop, r, dt, dev.texts.get(obj)), q=q)
                except ConnectorError:
                    entry.update(v=None, q=Q.BAD_COMM_FAILURE)
                except TypeError:
                    entry.update(v=None, q=Q.BAD_CONFIG_ERROR)
            entry["ts"] = now_iso()
            entry.update({"t": tag} if tag else {"address": a})
            out.append(entry)
        return {"values": out}

    async def diagnostics(self) -> dict:
        return {**self.stats, "local_port": self.client.port if self.client else None,
                "link": self.client.stats if self.client else {},
                "devices": {d.id: {"state": d.state, "instance": d.instance, "read_property_multiple": d.rpm,
                                   "cov_subscriptions": len(d.subs),
                                   "cov_rejected": [f"{A.object_name(t)}:{i}" for t, i in sorted(d.cov_failed)]}
                            for d in self.devs.values()}}
