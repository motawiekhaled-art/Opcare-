"""HART connector (spec OSS-DAQ-CON-001 section 15.32), built on opcare_connector_sdk and Opcare's own HART code
(hart.py).

Field instruments reached three ways:
- HART-IP (TCP or UDP, port 5094): instruments with an Ethernet port, WirelessHART gateways, HART multiplexers and
  I/O systems; one session per endpoint, kept open with keep-alives;
- sub-devices behind such a gateway: by their unique address through the gateway's session, or by I/O card and
  channel with command 77;
- a HART FSK modem on a serial port (or a transparent serial gateway): point-to-point or multidrop by polling address.

Values: the loop current, PV, SV, TV, QV (command 3), percent of range (command 2) and any device variable with its
own status (command 9). Quality follows the field device status and the device-variable status. A changed
configuration counter or a device malfunction raises an event.

Read-only (spec 12 and 15.32): read commands only (hart.READ_COMMANDS); nothing that writes, ranges, trims, resets
or fixes the loop current.
"""
from __future__ import annotations

import asyncio
import random
import time

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso
from opcare_connector_sdk.lines import bus_lock, line_key, open_stream

from . import hart as H

DYNAMIC = ("pv", "sv", "tv", "qv")


def to_type(v, data_type: str):
    if v is None:
        raise TypeError
    if data_type == "string":
        return str(v)
    if data_type == "bool":
        return bool(v)
    if data_type in ("int", "enum"):
        return int(round(v)) if isinstance(v, float) else int(v)
    return float(v)


class Endpoint:
    """One open path: a HART-IP session or a serial line, shared by the devices behind it."""

    def __init__(self, key: str, link: H.Link, stream=None):
        self.key, self.link, self.stream = key, link, stream

    async def close(self) -> None:
        await self.link.close()
        if self.stream:
            await self.stream.close()


class HartConnector(Connector):
    type = "hart"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.task: asyncio.Task | None = None
        self.states: dict[str, str] = {}
        self.idents: dict[str, H.Identity] = {}
        self.status_seen: dict[str, int] = {}
        self.endpoints: dict[str, Endpoint] = {}
        self.stats = {"cycles": 0, "commands": 0, "timeouts": 0, "config_changes": 0}

    # ---------------------------------------------------------------- configuration
    def devices(self, config: dict) -> list[str]:
        return [d["id"] for d in config["connection"]["devices"]]

    def device_of(self, address: dict) -> str:
        return address["device"]

    async def validate(self, config: dict) -> list[str]:
        errs = []
        devs = {d["id"]: d for d in config["connection"]["devices"]}
        seen = {}
        for d in devs.values():
            if d.get("via"):
                gw = devs.get(d["via"])
                if gw is None:
                    errs.append(f"{d['id']}: unknown gateway '{d['via']}'")
                elif gw.get("via") or gw.get("transport") == "serial":
                    errs.append(f"{d['id']}: the gateway '{d['via']}' must be a HART-IP device")
                if not d.get("unique_id"):
                    errs.append(f"{d['id']}: a sub-device needs its unique_id (10 hex digits, from browse)")
                if (d.get("card") is None) != (d.get("channel") is None):
                    errs.append(f"{d['id']}: give both card and channel, or neither")
            elif d.get("transport") != "serial" and not d.get("host"):
                errs.append(f"{d['id']}: a HART-IP device needs its host")
            key = (d.get("via") or self._endpoint_key(d), d.get("unique_id") or d.get("polling_address", 0))
            if key in seen:
                errs.append(f"{d['id']}: the same address as {seen[key]}")
            seen[key] = d["id"]
        for p in config["points"]:
            a = p["address"]
            if a["device"] not in devs:
                errs.append(f"{p['tag_id']}: unknown device '{a['device']}'")
            if a.get("variable") == "device_variable" and a.get("code") is None:
                errs.append(f"{p['tag_id']}: a device variable needs its code (0-249, or 242-249 for the standard ones)")
        return errs

    @staticmethod
    def _endpoint_key(d: dict) -> str:
        if d.get("transport") == "serial":
            return "serial:" + d["serial"]["device"]
        return f"{d.get('protocol', 'udp')}://{d['host']}:{d.get('port', 5094)}"

    # ---------------------------------------------------------------- lifecycle
    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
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
        for ep in list(self.endpoints.values()):
            await ep.close()
        self.endpoints.clear()

    def _blocked(self, request: str) -> None:
        if self.sink:
            self.sink.event("guard.blocked", "critical", f"Blocked HART {request}", attrs={"request": request})

    def _guard(self):
        return ReadOnlyGuard("hart", ALLOW["hart"], on_block=self._blocked)

    async def _open(self, cfg: dict, d: dict, cache: dict[str, Endpoint]) -> Endpoint:
        """The endpoint for device d (its gateway's for a sub-device), opened once per cache."""
        devs = {x["id"]: x for x in cfg["connection"]["devices"]}
        base = devs[d["via"]] if d.get("via") else d
        key = self._endpoint_key(base)
        ep = cache.get(key)
        if ep and not getattr(ep.link, "closed", False):
            return ep
        timeout = ((cfg.get("acquisition") or {}).get("request_timeout_ms", 3000)) / 1000
        if base.get("transport") == "serial":
            line = {"transport": "serial", "serial": {"baud": 1200, "parity": "O", "data_bits": 8, **base["serial"]}}
            stream = await open_stream(line, timeout)
            ep = Endpoint(key, H.SerialHart(stream, self._guard(), base.get("preambles", 5), base.get("rts_control", False),
                                            max(timeout, 0.5)), stream)
        else:
            link = await H.HartIp.open(base["host"], base.get("port", 5094), self._guard(), base.get("protocol", "udp"),
                                       timeout, base.get("inactivity_ms", 60000))
            ep = Endpoint(key, link)
        cache[key] = ep
        return ep

    async def _ident(self, d: dict, ep: Endpoint, fresh: bool = False) -> H.Identity:
        """Command 0 for the device: by polling address, or by unique address (sub-devices, configured unique ids)."""
        if not fresh and d["id"] in self.idents:
            return self.idents[d["id"]]
        via = self._via(d)
        unique = bytes.fromhex(d["unique_id"]) if d.get("unique_id") else None
        if d.get("via"):
            ident = await H.identify(ep.link, unique=unique, via=via) if via else await H.identify(ep.link, unique=unique)
        else:
            ident = await H.identify(ep.link, polling_address=d.get("polling_address", 0))
            if unique and ident.unique[1:] != unique[1:]:
                raise ConnectorError("PROTOCOL_ERROR", f"{d['id']}: instrument {ident.unique_hex} answers at polling address "
                                     f"{d.get('polling_address', 0)}, not {d['unique_id'].upper()} as configured")
        await H.read_tags(ep.link, ident, via)
        self.idents[d["id"]] = ident
        return ident

    def _via(self, d: dict):
        if d.get("via") and d.get("card") is not None:
            gw = self.idents.get(d["via"])
            if gw is None:
                return None
            return (gw.unique, d["card"], d["channel"])
        return None

    async def cmd(self, d: dict, ep: Endpoint, ident: H.Identity, command: int, data: bytes = b"") -> H.Reply:
        self.stats["commands"] += 1
        via = self._via(d)
        if via:
            return await ep.link.sub_command(H.long_address(via[0]), via[1], via[2], ident.unique, command, data)
        return await ep.link.command(H.long_address(ident.unique), command, data)

    async def _prepare(self, cfg: dict, d: dict, cache: dict) -> tuple[Endpoint, H.Identity]:
        if d.get("via"):
            gw = next(x for x in cfg["connection"]["devices"] if x["id"] == d["via"])
            ep = await self._open(cfg, gw, cache)
            if d.get("card") is not None and gw["id"] not in self.idents:
                await self._ident(gw, ep)
        else:
            ep = await self._open(cfg, d, cache)
        return ep, await self._ident(d, ep)

    # ---------------------------------------------------------------- reading
    async def read_device(self, d: dict, ep: Endpoint, ident: H.Identity, addresses: list[dict]) -> dict:
        """Read what the addresses need -> {key: (value, unit code, quality, flags)} and the field status."""
        want = {a.get("variable", "pv") for a in addresses}
        out: dict = {}
        status = 0
        if want & {*DYNAMIC, "loop_current", "device_status"} or not want:
            r = await self.cmd(d, ep, ident, 3)
            status = r.status
            for k, (v, unit) in H.parse_cmd3(r.data).items():
                key = "loop_current" if k == "current" else k
                out[key] = (v, unit, H.status_quality(r.status, k), [])
            out["device_status"] = (r.status, None, Q.GOOD, [])
        if "percent_range" in want:
            r = await self.cmd(d, ep, ident, 2)
            status = r.status
            v, _ = H.parse_cmd2(r.data)["percent_range"]
            out["percent_range"] = (v, 57, H.status_quality(r.status, "pv"), [])
        codes = sorted({a["code"] for a in addresses if a.get("variable") == "device_variable"})
        if codes:
            if ident.universal_rev < 6:
                for c in codes:
                    out[f"dv{c}"] = (None, None, Q.BAD_CONFIG_ERROR, ["OP_UNSUPPORTED"])
            else:
                step = 8 if ident.universal_rev >= 7 else 4
                for i in range(0, len(codes), step):
                    chunk = codes[i:i + step]
                    got = {}
                    for part in [chunk] if len(chunk) == 1 else [chunk, *[[c] for c in chunk]]:
                        try:
                            r = await self.cmd(d, ep, ident, 9, bytes(part))
                            status = r.status
                            got.update(H.parse_cmd9(r.data))
                            if part is chunk:
                                break                       # one request answered them all
                        except ConnectorError as exc:
                            if exc.code in ("TIMEOUT", "CONN_CLOSED", "CONN_TIMEOUT"):
                                raise
                            # 'invalid selection' fails the whole request: ask for the codes one by one
                    for c in chunk:
                        if c in got:
                            v, unit, _cls, st = got[c]
                            q = 12 if r.status & 0x80 else H.variable_quality(st)
                            out[f"dv{c}"] = (v, unit, q, [])
                        else:
                            out[f"dv{c}"] = (None, None, Q.BAD_CONFIG_ERROR, ["NOT_FOUND"])
        out["_status"] = status
        return out

    @staticmethod
    def key_of(a: dict) -> str:
        v = a.get("variable", "pv")
        return f"dv{a['code']}" if v == "device_variable" else v

    def value_of(self, got: dict, a: dict, data_type: str):
        k = self.key_of(a)
        if k not in got:
            return None, Q.BAD_CONFIG_ERROR, ["NOT_FOUND"]
        v, _unit, q, f = got[k]
        if f:
            return None, q, f
        if v is None:
            return None, Q.BAD_DEVICE_FAILURE if q == 12 else Q.BAD, ["NO_VALUE"]
        try:
            return to_type(v, data_type), q, []
        except (TypeError, ValueError):
            return None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"]

    async def _loop(self) -> None:
        delay = 1.0
        while True:
            scan = (self.config.get("acquisition") or {}).get("default_scan_ms", 5000) / 1000
            t0 = time.monotonic()
            try:
                await self._cycle()
                self.stats["cycles"] += 1
                delay = 1.0
                wait = max(0.2, scan - (time.monotonic() - t0))
            except ConnectorError:
                wait = min(delay, scan) * random.uniform(0.8, 1.2)
                delay = min(delay * 2, 60.0)
            await asyncio.sleep(wait)

    def _state(self, dev: str, state: str, exc=None) -> None:
        if self.states.get(dev) != state:
            self.states[dev] = state
            self.sink.device_state(dev, state, exc)

    async def _cycle(self) -> None:
        cfg = self.config
        for d in cfg["connection"]["devices"]:
            pts = [p for p in self.table.by_device(d["id"]) if p.enabled]
            try:
                async with self._lock_for(cfg, d):
                    ep, ident = await self._prepare(cfg, d, self.endpoints)
                    got = await self.read_device(d, ep, ident, [p.address for p in pts]) if pts else {"_status": 0}
                    if (got["_status"] & 0x40) or not pts:      # configuration changed: compare the counter
                        await self._check_config(d, ep)
            except ConnectorError as exc:
                await self._drop(cfg, d, exc)
                self._state(d["id"], "unreachable", exc)
                continue
            self._state(d["id"], "connected")
            self.sink.device_ok(d["id"])
            self._status_events(d, got["_status"])
            ts = now_iso()
            for p in pts:
                v, q, f = self.value_of(got, p.address, p.data_type)
                self.sink.value(p.tag_id, v, q, ts=ts, flags=f)

    def _lock_for(self, cfg: dict, d: dict):
        devs = {x["id"]: x for x in cfg["connection"]["devices"]}
        base = devs.get(d.get("via")) or d
        if base.get("transport") == "serial":
            return bus_lock(line_key({"transport": "serial", "serial": base["serial"]}))
        return bus_lock(self._endpoint_key(base))

    async def _drop(self, cfg: dict, d: dict, exc: ConnectorError) -> None:
        """Forget the identity; close the endpoint when the session itself failed."""
        self.idents.pop(d["id"], None)
        if exc.code in ("CONN_CLOSED", "CONN_REFUSED", "CONN_TIMEOUT", "TIMEOUT"):
            devs = {x["id"]: x for x in cfg["connection"]["devices"]}
            base = devs.get(d.get("via")) or d
            ep = self.endpoints.pop(self._endpoint_key(base), None)
            if ep and (exc.code != "TIMEOUT" or not d.get("via")):
                await ep.close()
            elif ep:
                self.endpoints[ep.key] = ep                        # a silent sub-device: keep the gateway session

    async def _check_config(self, d: dict, ep: Endpoint) -> None:
        old = self.idents.get(d["id"])
        if old is None:
            return
        new = await self._ident(d, ep, fresh=True)
        if old.config_counter is not None and new.config_counter is not None and new.config_counter != old.config_counter:
            self.stats["config_changes"] += 1
            self.sink.event("hart.config_changed", "medium",
                            f"{d.get('name') or d['id']} ({new.long_tag or new.tag}): configuration changed "
                            f"(counter {old.config_counter} → {new.config_counter})",
                            attrs={"device": d["id"], "counter": new.config_counter})

    def _status_events(self, d: dict, status: int) -> None:
        old = self.status_seen.get(d["id"], 0)
        self.status_seen[d["id"]] = status
        if (status & 0x80) and not (old & 0x80):
            self.sink.event("hart.malfunction", "high", f"{d.get('name') or d['id']}: device malfunction",
                            attrs={"device": d["id"], "status": status})
        elif (old & 0x80) and not (status & 0x80):
            self.sink.event("hart.malfunction_cleared", "low", f"{d.get('name') or d['id']}: malfunction cleared",
                            attrs={"device": d["id"]})

    # ---------------------------------------------------------------- admin operations
    async def _with(self, cfg: dict, fn):
        cache: dict[str, Endpoint] = {}
        saved = dict(self.idents)
        try:
            return await fn(cache)
        finally:
            for ep in cache.values():
                await ep.close()
            if self.config:                       # a running source keeps what its own loop learnt
                self.idents = saved

    def _ident_info(self, ident: H.Identity) -> dict:
        return {"manufacturer": ident.manufacturer_name, "manufacturer_id": ident.manufacturer, "device_type": ident.device_type,
                "device_id": ident.device_id, "unique_id": ident.unique_hex, "tag": ident.tag, "long_tag": ident.long_tag,
                "descriptor": ident.descriptor, "hart_revision": ident.universal_rev, "device_revision": ident.device_rev,
                "config_counter": ident.config_counter, "io_system": ident.is_io_system}

    async def test_connection(self, config: dict) -> dict:
        async def run(cache):
            out = []
            for d in config["connection"]["devices"]:
                t0 = time.monotonic()
                e = {"id": d["id"]}
                try:
                    self.idents.pop(d["id"], None)
                    ep, ident = await self._prepare(config, d, cache)
                    got = await self.read_device(d, ep, ident, [{"variable": "pv"}])
                    v, unit, _, _ = got.get("pv", (None, None, 0, []))
                    e.update(ok=True, info={**self._ident_info(ident), "pv": v, "pv_unit": H.unit_name(unit) if unit is not None else None,
                                            "loop_current_ma": got.get("loop_current", (None,))[0],
                                            "status": [t for b, t in H.FIELD_STATUS.items() if got["_status"] & b]})
                except ConnectorError as exc:
                    e.update(ok=False, error=exc.as_dict())
                e["latency_ms"] = round((time.monotonic() - t0) * 1000, 1)
                out.append(e)
            return out
        return {"devices": await self._with(config, run)}

    async def browse(self, args: dict) -> dict:
        """"" -> configured devices, sub-device lists of gateways, serial-loop searches;
        "subdevices:<gateway>" -> instruments behind it (to add); "scan:<serial device>" -> polling addresses 0-15;
        "<device>" -> its variables with units and sample values."""
        cfg = args.get("config") or self.config
        path = args.get("path") or ""
        devs = cfg["connection"]["devices"]
        if not path:
            items = [{"path": d["id"], "name": d.get("name") or d["id"], "kind": "folder", "has_children": True,
                      "info": {k: d[k] for k in ("host", "polling_address", "via", "unique_id") if k in d}} for d in devs]
            for d in devs:
                if not d.get("via") and d.get("transport") != "serial":
                    items.append({"path": f"subdevices:{d['id']}", "name": f"Instruments behind {d.get('name') or d['id']} (gateway / multiplexer)",
                                  "kind": "folder", "has_children": True})
                elif d.get("transport") == "serial":
                    items.append({"path": f"scan:{d['id']}", "name": f"Search the loop of {d.get('name') or d['id']} (polling addresses 0-15)",
                                  "kind": "folder", "has_children": True})
            return {"items": items}
        if path.startswith("subdevices:"):
            gw = next((x for x in devs if x["id"] == path.split(":", 1)[1]), None)
            if gw is None:
                raise ConnectorError("ADDR_INVALID", f"unknown device '{path}'")

            async def subs(cache):
                ep, ident = await self._prepare(cfg, gw, cache)
                try:
                    caps = (await ep.link.command(H.long_address(ident.unique), 74)).data
                    n = int.from_bytes(caps[3:5], "big") if len(caps) >= 5 else 0
                except ConnectorError as exc:
                    if exc.code == "OP_UNSUPPORTED":
                        raise ConnectorError("OP_UNSUPPORTED", f"{gw['id']} is not a gateway or multiplexer (no command 74)") from None
                    raise
                found = []
                for i in range(1, n + 1):
                    try:
                        s = H.parse_cmd84((await ep.link.command(H.long_address(ident.unique), 84, i.to_bytes(2, "big"))).data)
                    except ConnectorError:
                        continue
                    found.append(s)
                return found
            found = await self._with(cfg, subs)
            known = {(d.get("via"), (d.get("unique_id") or "").upper()) for d in devs}
            items = []
            for s in found:
                uid = s["unique"].hex().upper()
                name = s["long_tag"] or f"device {s['device_id']:06X}"
                entry = {"id": (s["long_tag"].split()[0].lower() if s["long_tag"] else f"dev-{uid[-6:].lower()}"), "name": name,
                         "via": gw["id"], "unique_id": uid, "card": s["card"], "channel": s["channel"]}
                items.append({"path": f"{path}/{uid}", "name": name, "kind": "folder", "has_children": False, "device_entry": entry,
                              "info": {"found": True, "known": (gw["id"], uid) in known, "card": s["card"], "channel": s["channel"],
                                       "unique_id": uid, "manufacturer": H.MANUFACTURERS.get(s["manufacturer"], f"0x{s['manufacturer']:04X}"),
                                       "hart_revision": s["universal_rev"]}})
            return {"items": items}
        if path.startswith("scan:"):
            line = next((x for x in devs if x["id"] == path.split(":", 1)[1]), None)
            if line is None:
                raise ConnectorError("ADDR_INVALID", f"unknown device '{path}'")

            async def scan(cache):
                found = []
                ep = await self._open(cfg, line, cache)
                keep = getattr(ep.link, "timeout", None)
                if keep:                                   # an empty address only costs one short wait (HART STO is ~0.3 s)
                    ep.link.timeout = min(keep, 0.8)
                try:
                    for pa in range(args.get("first", 0), args.get("last", 15) + 1):
                        try:
                            ident = await H.identify(ep.link, polling_address=pa, retries=0)
                        except ConnectorError:
                            continue
                        ep.link.timeout = keep or ep.link.timeout
                        try:
                            await H.read_tags(ep.link, ident)
                        except ConnectorError:
                            pass
                        found.append(ident)
                        if keep:
                            ep.link.timeout = min(keep, 0.8)
                finally:
                    if keep:
                        ep.link.timeout = keep
                return found
            found = await self._with(cfg, scan)
            items = []
            for ident in found:
                tag = (ident.long_tag or ident.tag or f"addr-{ident.polling_address}")
                entry = {"id": tag.split()[0].lower(), "name": ident.long_tag or ident.tag, "transport": "serial",
                         "serial": dict(line["serial"]), "polling_address": ident.polling_address, "unique_id": ident.unique_hex}
                items.append({"path": f"{path}/{ident.polling_address}", "name": f"{tag} at polling address {ident.polling_address}",
                              "kind": "folder", "has_children": False, "device_entry": entry,
                              "info": {"found": True, "known": any(x.get("polling_address", 0) == ident.polling_address and x.get("serial") == line.get("serial") for x in devs),
                                       **self._ident_info(ident), "polling_address": ident.polling_address}})
            return {"items": items}
        d = next((x for x in devs if x["id"] == path), None)
        if d is None:
            raise ConnectorError("ADDR_INVALID", f"unknown device '{path}'")

        async def variables(cache):
            self.idents.pop(d["id"], None)
            ep, ident = await self._prepare(cfg, d, cache)
            want = [{"variable": v} for v in (*DYNAMIC, "loop_current", "percent_range")]
            codes = list(range(min(ident.max_device_vars or 0, 16))) if ident.universal_rev >= 6 else []
            want += [{"variable": "device_variable", "code": c} for c in codes]
            got = await self.read_device(d, ep, ident, want)
            return ident, got, codes
        ident, got, codes = await self._with(cfg, variables)
        names = {"pv": "PV (primary variable)", "sv": "SV (secondary variable)", "tv": "TV (tertiary variable)",
                 "qv": "QV (quaternary variable)", "loop_current": "Loop current", "percent_range": "Percent of range"}
        items = []
        for k, label in names.items():
            if k in got and got[k][0] is not None:
                v, unit, q, _ = got[k]
                items.append({"path": f"{path}/{k}", "name": label, "kind": "variable", "has_children": False, "data_type": "float",
                              "address": {"device": path, "variable": k}, "info": {"unit": H.unit_name(unit), "sample": round(v, 4), "quality": q}})
        for c in codes:
            v, unit, q, f = got.get(f"dv{c}", (None, None, 0, []))
            if v is None:
                continue
            items.append({"path": f"{path}/dv{c}", "name": f"Device variable {c}", "kind": "variable", "has_children": False, "data_type": "float",
                          "address": {"device": path, "variable": "device_variable", "code": c},
                          "info": {"unit": H.unit_name(unit), "sample": round(v, 4), "quality": q}})
        items.append({"path": f"{path}/device_status", "name": "Field device status (byte)", "kind": "variable", "has_children": False,
                      "data_type": "int", "address": {"device": path, "variable": "device_status"},
                      "info": {"sample": got.get("_status", 0), "status": [t for b, t in H.FIELD_STATUS.items() if got.get("_status", 0) & b]}})
        return {"items": items, "device": self._ident_info(ident)}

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

        async def run(cache):
            out = []
            for t, a, dt in wanted:
                try:
                    d = next(x for x in cfg["connection"]["devices"] if x["id"] == a["device"])
                    ep, ident = await self._prepare(cfg, d, cache)
                    v, q, f = self.value_of(await self.read_device(d, ep, ident, [a]), a, dt)
                except (ConnectorError, StopIteration):
                    v, q, f = None, Q.BAD_COMM_FAILURE, []
                out.append({"v": v, "q": q, "ts": now_iso(), **({"f": f} if f else {}), **({"t": t} if t else {"address": a})})
            return out
        return {"values": await self._with(cfg, run)}

    async def diagnostics(self) -> dict:
        links = {k: {**ep.link.stats} for k, ep in self.endpoints.items()}
        return {**self.stats, "endpoints": links,
                "devices": {k: {"state": self.states.get(k), **self._ident_info(v)} for k, v in self.idents.items()}}
