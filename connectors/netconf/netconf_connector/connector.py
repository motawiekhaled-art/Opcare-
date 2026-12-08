"""NETCONF connector (spec OSS-DAQ-CON-001 section 15.54): routers, switches, optical transport and other telecom
equipment over NETCONF 1.0 / 1.1 (RFC 6241) on SSH (RFC 6242).

A tag is a YANG schema-node path (module-qualified, list entries by key) read with <get> (operational state and
configuration) or <get-config> on the running datastore; all tags of a device are read with one subtree-filtered
request per cycle. Counters can be turned into rates. Optional: an RFC 5277 subscription whose notifications become
events. Read-only (spec 12 rule 16): the guard lets only hello, get, get-config, get-schema, create-subscription and
close-session out — never edit-config, copy-config, delete-config, lock, commit or any other RPC.
"""
from __future__ import annotations

import asyncio
import itertools
import re
import random
import statistics
import time
import xml.etree.ElementTree as ET

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso
from opcare_connector_sdk.records import coerce

from . import proto as P

MY_CAPS = [P.BASE10, P.BASE11]
AGG = {"sum": sum, "mean": statistics.fmean, "min": min, "max": max}
ALARM_SEV = {"critical": "critical", "major": "high", "minor": "medium", "warning": "low", "indeterminate": "low", "cleared": "info"}


def _err(e: Exception) -> ConnectorError:
    if isinstance(e, ConnectorError):
        return e
    if isinstance(e, P.NetconfError):
        return ConnectorError(e.code, str(e))
    return ConnectorError("INTERNAL", f"{type(e).__name__}: {e}")


class NcSession:
    """One NETCONF session over SSH."""

    def __init__(self, owner: "NetconfConnector", c: dict, dev: dict):
        self.o, self.c, self.dev = owner, c, dev
        self.conn = None
        self.w = self.r = None
        self.framer = P.Framer(c.get("max_bytes", 32 * 2 ** 20))
        self.pending: list[bytes] = []
        self.caps: list[str] = []
        self.session_id = None
        self.modules: dict = {}
        self.ids = itertools.count(1)
        self.fingerprint = None
        self.lock = asyncio.Lock()
        self.timeout = c.get("timeout_ms", 30000) / 1000

    async def open(self) -> None:
        import asyncssh
        g = self.o.guard
        g.check("CONNECT")
        user = self.dev.get("username") or self.c.get("username")
        pref = self.dev.get("password_ref") or self.c.get("password_ref")
        kref = self.dev.get("private_key_ref") or self.c.get("private_key_ref")
        if not user or not (pref or kref):
            raise ConnectorError("CFG_INVALID", f"{self.dev['id']}: needs a username and a password_ref or private_key_ref")
        keys = [asyncssh.import_private_key(self.o.secret(kref))] if kref else None
        host, port = self.dev["host"], self.dev.get("port", 830)
        try:
            self.conn = await asyncio.wait_for(asyncssh.connect(
                host, port, username=user, password=self.o.secret(pref) if pref else None, client_keys=keys, known_hosts=None,
                agent_path=None, connect_timeout=self.timeout, preferred_auth=("publickey", "password", "keyboard-interactive") if keys
                else ("password", "keyboard-interactive")), self.timeout + 2)
        except asyncssh.PermissionDenied:
            raise ConnectorError("AUTH_FAILED", f"{self.dev['id']}: SSH login refused for {user}") from None
        except (asyncio.TimeoutError, TimeoutError):
            raise ConnectorError("CONN_TIMEOUT", f"no answer from {host}:{port}") from None
        except ConnectionRefusedError:
            raise ConnectorError("CONN_REFUSED", f"{host}:{port} refused the connection") from None
        except (OSError, asyncssh.Error) as e:
            raise ConnectorError("CONN_CLOSED", f"{host}:{port}: {e}"[:200]) from None
        key = self.conn.get_server_host_key()
        self.fingerprint = key.get_fingerprint("sha256") if key else None
        pinned = self.dev.get("host_key_fingerprint")
        if pinned and (self.fingerprint or "").rstrip("=") != pinned.rstrip("="):
            await self.close(rpc=False)
            raise ConnectorError("TLS_FAILED", f"SSH host key {self.fingerprint} does not match the pinned {pinned}")
        try:
            self.w, self.r, _ = await self.conn.open_session(subsystem="netconf", encoding=None)
        except asyncssh.Error as e:
            await self.close(rpc=False)
            raise ConnectorError("PROTOCOL_ERROR", f"{self.dev['id']}: no NETCONF subsystem: {e}"[:200]) from None
        g.check("HELLO")
        self.w.write(P.frame(P.hello(MY_CAPS), False))
        self.caps, self.session_id = P.parse_hello(await self._recv())
        if P.BASE11 in self.caps:
            self.framer.chunked = True
            self.pending += self.framer.feed(b"")                       # anything after the hello in the same read
        elif P.BASE10 not in self.caps:
            raise ConnectorError("PROTOCOL_ERROR", "the device offers neither base:1.0 nor base:1.1")
        self.modules = P.modules(self.caps)

    async def _recv(self) -> bytes:
        while not self.pending:
            data = await asyncio.wait_for(self.r.read(1 << 16), self.timeout)
            if not data:
                raise ConnectorError("CONN_CLOSED", f"{self.dev['id']}: the device closed the NETCONF session")
            self.pending += self.framer.feed(data)
        return self.pending.pop(0)

    async def rpc(self, op: str, body: str) -> ET.Element:
        self.o.guard.check(op)
        async with self.lock:
            mid = next(self.ids)
            self.w.write(P.frame(P.rpc(mid, body), self.framer.chunked))
            while True:
                msg = await self._recv()
                root = P.safe_xml(msg)
                if P.local(root.tag) == "rpc-reply" and root.get("message-id") == str(mid):
                    return P.rpc_reply(msg)

    def resolve(self, prefix: str) -> str:
        ns = (self.c.get("namespaces") or {}).get(prefix)
        if ns:
            return ns
        m = self.modules.get(prefix)
        if m:
            return m[0]
        raise P.NetconfError("ADDR_INVALID", f"module '{prefix}' is not advertised by {self.dev['id']} (and not in the connection's namespaces)")

    async def get(self, datastore: str, filter_body: str | None) -> ET.Element:
        flt = f'<filter type="subtree">{filter_body}</filter>' if filter_body else ""
        if datastore == "running":
            root = await self.rpc("get-config", f"<get-config><source><running/></source>{flt}</get-config>")
        else:
            root = await self.rpc("get", f"<get>{flt}</get>")
        data = root.find(f"{{{P.NC}}}data")
        return data if data is not None else ET.Element(f"{{{P.NC}}}data")

    async def close(self, rpc: bool = True) -> None:
        try:
            if rpc and self.w is not None:
                await asyncio.wait_for(self.rpc("close-session", "<close-session/>"), 3)
        except Exception:                                               # noqa: BLE001
            pass
        if self.conn is not None:
            self.conn.close()
            try:
                await asyncio.wait_for(self.conn.wait_closed(), 3)
            except Exception:                                           # noqa: BLE001
                pass
        self.conn = self.w = self.r = None


class Device:
    def __init__(self, owner: "NetconfConnector", c: dict, dev: dict):
        self.o, self.c, self.dev = owner, c, dev
        self.s: NcSession | None = None
        self.data: dict[str, ET.Element] = {}          # datastore -> last <data>
        self.read_at: float | None = None
        self.prev: dict[str, tuple[float, float]] = {}
        self.steps: dict[str, list] = {}               # path -> parsed steps (per session)


class NetconfConnector(Connector):
    type = "netconf"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.tasks: list[asyncio.Task] = []
        self.devs: dict[str, Device] = {}
        self.state: dict[str, str] = {}
        self.sent: dict[str, tuple] = {}
        self.stats = {"polls": 0, "errors": 0, "values": 0, "events": 0, "rpcs": 0}
        self.guard = ReadOnlyGuard("netconf", ALLOW["netconf"])
        self._browse_cache: dict = {}

    def devices(self, config: dict) -> list[str]:
        return [d["id"] for d in config["connection"]["devices"]]

    async def validate(self, config: dict) -> list[str]:
        c, errs = config["connection"], []
        ids = [d["id"] for d in c["devices"]]
        if len(set(ids)) != len(ids):
            errs.append("connection/devices: two devices with the same id")
        for d in c["devices"]:
            if not (d.get("username") or c.get("username")) or not (d.get("password_ref") or c.get("password_ref") or d.get("private_key_ref") or c.get("private_key_ref")):
                errs.append(f"connection/devices/{d['id']}: needs a username and a password_ref or private_key_ref")
        for p in config["points"]:
            if p["address"]["device"] not in ids:
                errs.append(f"{p['tag_id']}: unknown device '{p['address']['device']}'")
            try:
                P.parse_path(p["address"]["path"], lambda x: "urn:check")
            except P.NetconfError as e:
                errs.append(f"{p['tag_id']}: {e}")
        return errs

    # ---------------------------------------------------------------- lifecycle
    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        self.guard = ReadOnlyGuard("netconf", ALLOW["netconf"], on_block=lambda r: sink.event(
            "guard.blocked", "critical", f"Blocked NETCONF {r}", attrs={"request": r}))
        c = config["connection"]
        self.devs = {d["id"]: Device(self, c, d) for d in c["devices"]}
        self.tasks = [asyncio.create_task(self._run(d)) for d in self.devs.values()]
        if c.get("notifications"):
            self.tasks += [asyncio.create_task(self._notifications(d)) for d in self.devs.values()]

    async def stop(self) -> None:
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.tasks = []
        await asyncio.gather(*(asyncio.wait_for(d.s.close(), 4) for d in self.devs.values() if d.s), return_exceptions=True)

    def _points(self, did: str) -> list:
        return [p for p in self.table.points.values() if p.address["device"] == did]

    def _period(self, did: str) -> float:
        ms = min([p.scan_ms for p in self._points(did)] or [self.config["acquisition"].get("default_scan_ms", 30000)])
        return max(ms, 1000) / 1000

    def _set_state(self, did: str, state: str, exc=None) -> None:
        if self.state.get(did) != state:
            self.state[did] = state
            self.sink.device_state(did, state, exc)
        elif state == "connected":
            self.sink.device_ok(did)

    async def read(self, d: Device, addresses: list[dict]) -> None:
        """One filtered request per datastore for all addresses."""
        by_ds: dict[str, list] = {}
        for a in addresses:
            try:
                st = d.steps.get(a["path"]) or P.parse_path(a["path"], d.s.resolve)
                d.steps[a["path"]] = st
                by_ds.setdefault(a.get("datastore", "operational"), []).append(st)
            except P.NetconfError:
                d.steps[a["path"]] = None
        for ds, paths in by_ds.items():
            d.data[ds] = await d.s.get(ds, P.filter_xml(paths))
            self.stats["rpcs"] += 1
        d.read_at = time.time()

    async def _run(self, d: Device) -> None:
        delay = 2.0
        while True:
            start = time.monotonic()
            try:
                if d.s is None:
                    d.s, d.steps = NcSession(self, self.config["connection"], d.dev), {}
                    try:
                        await d.s.open()
                    except BaseException:
                        d.s = None
                        raise
                pts = self._points(d.dev["id"])
                await self.read(d, [p.address for p in pts])
                self.stats["polls"] += 1
                self._set_state(d.dev["id"], "connected")
                for p in pts:
                    v, q, f = self.value_of(d, p.address, p.data_type, p.tag_id)
                    self._emit(p, v, q, f)
                delay = 2.0
                await asyncio.sleep(max(0.2, self._period(d.dev["id"]) - (time.monotonic() - start)) * random.uniform(0.98, 1.02))
            except asyncio.CancelledError:
                raise
            except Exception as exc:                                    # noqa: BLE001
                exc = _err(exc)
                self.stats["errors"] += 1
                if d.s is not None and exc.code not in ("ADDR_INVALID", "OP_UNSUPPORTED"):
                    await d.s.close(rpc=False)
                    d.s = None
                self._set_state(d.dev["id"], "unreachable", exc)
                await asyncio.sleep(min(delay, self._period(d.dev["id"])) * random.uniform(0.8, 1.2))
                delay = min(delay * 2, 300.0)

    async def _notifications(self, d: Device) -> None:
        delay = 2.0
        c = self.config["connection"]
        while True:
            s = NcSession(self, c, d.dev)
            try:
                await s.open()
                await s.rpc("create-subscription", f'<create-subscription xmlns="{P.NOTIF}"><stream>{c.get("stream", "NETCONF")}</stream></create-subscription>')
                delay = 2.0
                while True:
                    s.timeout = 3600 * 24
                    msg = await s._recv()
                    root = P.safe_xml(msg)
                    if P.local(root.tag) == "notification":
                        self._notification_event(d, root)
            except asyncio.CancelledError:
                await s.close()
                raise
            except Exception as exc:                                    # noqa: BLE001
                await s.close(rpc=False)
                self.sink.event("netconf.subscription", "low", f"{d.dev['id']}: notification subscription lost: {_err(exc)}"[:300], device=d.dev["id"])
                await asyncio.sleep(delay * random.uniform(0.8, 1.2))
                delay = min(delay * 2, 300.0)

    def _notification_event(self, d: Device, root: ET.Element) -> None:
        when = root.findtext(f"{{{P.NOTIF}}}eventTime")
        body = next((e for e in root if P.local(e.tag) != "eventTime"), None)
        if body is None:
            return
        name = P.local(body.tag)
        leaves = [(P.local(e.tag), (e.text or "").strip()) for e in body.iter() if not len(e) and (e.text or "").strip()][:12]
        sev = next((ALARM_SEV.get(v) for k, v in leaves if k in ("perceived-severity", "severity") and v in ALARM_SEV), "info")
        msg = f"{name}: " + ", ".join(f"{k}={v}" for k, v in leaves) if leaves else name
        self.sink.event("netconf.notification", sev, msg[:1000], device=d.dev["id"],
                        attrs={"notification": name, "namespace": P.ns_of(body.tag), "event_time": when, **{k: v for k, v in leaves[:10]}})
        self.stats["events"] += 1

    def _emit(self, p, v, q, flags) -> None:
        key = (v, q, tuple(flags))
        if self.sent.get(p.tag_id) == key:
            return
        self.sent[p.tag_id] = key
        self.stats["values"] += 1
        self.sink.value(p.tag_id, v, q, flags=flags)

    # ---------------------------------------------------------------- values
    def value_of(self, d: Device, a: dict, data_type: str, tag: str | None = None) -> tuple:
        steps = d.steps.get(a["path"])
        if steps is None:
            try:
                steps = P.parse_path(a["path"], d.s.resolve) if d.s else None
            except P.NetconfError:
                return None, Q.BAD_CONFIG_ERROR, ["UNKNOWN_MODULE"]
            if steps is None:
                return None, Q.BAD_COMM_FAILURE, ["NOT_READ"]
        data = d.data.get(a.get("datastore", "operational"))
        if data is None:
            return None, Q.BAD_COMM_FAILURE, ["NOT_READ"]
        nodes = P.select(data, steps)
        if not nodes:
            return None, Q.BAD_CONFIG_ERROR, ["NODE_NOT_FOUND"]
        agg = a.get("aggregate")
        if agg == "count":
            return coerce(len(nodes), data_type), Q.GOOD, []
        texts = []
        for n in nodes:
            if len(n):
                return None, Q.BAD_CONFIG_ERROR, ["NOT_A_LEAF"]
            texts.append((n.text or "").strip())
        if len(texts) > 1 and not agg:
            return None, Q.BAD_CONFIG_ERROR, [f"AMBIGUOUS_{len(texts)}_NODES"]
        try:
            if agg and agg != "first":
                raw = AGG[agg]([float(x) for x in texts])
            else:
                raw = texts[0]
                if data_type in ("int", "float") and raw not in ("",):
                    raw = float(raw) if data_type == "float" or "." in raw or "e" in raw.lower() else int(raw)
                elif data_type == "bool":
                    raw = {"true": True, "false": False, "up": True, "down": False, "enabled": True, "disabled": False}.get(raw.lower(), raw)
            if a.get("rate"):
                if tag is None:
                    return None, Q.UNCERTAIN, ["RATE_NEEDS_TWO_READS"]
                now = d.read_at or time.time()
                prev = d.prev.get(tag)
                d.prev[tag] = (float(raw), now)
                if prev is None or now <= prev[1]:
                    return None, Q.UNCERTAIN, ["RATE_NEEDS_TWO_READS"]
                inc = float(raw) - prev[0] if float(raw) >= prev[0] else float(raw)
                raw = round(inc / (now - prev[1]), 6)
            return coerce(raw, data_type), Q.GOOD, []
        except (TypeError, ValueError):
            return None, Q.BAD_CONFIG_ERROR, ["TYPE_MISMATCH"]

    # ---------------------------------------------------------------- admin
    async def _tmp(self, config: dict, did: str) -> tuple[Device, bool]:
        own = config.get("connection") == self.config.get("connection")
        d = self.devs.get(did) if own else None
        if d is not None and d.s is not None:
            return d, False
        spec = next((x for x in config["connection"]["devices"] if x["id"] == did), None)
        if spec is None:
            raise ConnectorError("ADDR_INVALID", f"unknown device '{did}'")
        d = Device(self, config["connection"], spec)
        d.s = NcSession(self, config["connection"], spec)
        try:
            await d.s.open()
        except Exception as e:                                          # noqa: BLE001
            await d.s.close(rpc=False)
            raise _err(e) from None
        return d, True

    async def test_connection(self, config: dict) -> dict:
        out = []
        for spec in config["connection"]["devices"]:
            t0 = time.monotonic()
            d = Device(self, config["connection"], spec)
            d.s = NcSession(self, config["connection"], spec)
            try:
                await d.s.open()
                pts = [p for p in config["points"] if p["address"]["device"] == spec["id"]]
                if pts:
                    await self.read(d, [p["address"] for p in pts])
                info = {"session_id": d.s.session_id, "netconf": "1.1" if d.s.framer.chunked else "1.0", "modules": len(d.s.modules),
                        "notifications": any("notification:1.0" in c for c in d.s.caps), "host_key": d.s.fingerprint,
                        "capabilities": len(d.s.caps)}
                if pts:
                    info["points_found"] = f"{sum(1 for p in pts if self.value_of(d, p['address'], p['data_type'])[1] != Q.BAD_CONFIG_ERROR)} of {len(pts)}"
                out.append({"id": spec["id"], "ok": True, "latency_ms": round((time.monotonic() - t0) * 1000, 1), "info": info})
            except Exception as e:                                      # noqa: BLE001
                out.append({"id": spec["id"], "ok": False, "latency_ms": round((time.monotonic() - t0) * 1000, 1), "error": _err(e).as_dict()})
            finally:
                await d.s.close()
        return {"devices": out}

    async def read_now(self, args: dict) -> dict:
        out = []
        for tag in args.get("tag_ids", []):
            p = self.table.points.get(tag) if self.table else None
            if p is None:
                raise ConnectorError("POINT_NOT_FOUND", f"unknown tag {tag}")
            d = self.devs.get(p.address["device"])
            v, q, _ = self.value_of(d, p.address, p.data_type) if d else (None, Q.BAD_COMM_FAILURE, [])
            out.append({"t": tag, "v": v, "q": q, "ts": now_iso()})
        for item in args.get("addresses", []):
            a = {k: v for k, v in item["address"].items() if k != "rate"}
            d, tmp = await self._tmp(self.config, a["device"])
            try:
                await self.read(d, [a])
                v, q, _ = self.value_of(d, a, item["data_type"])
            except Exception as e:                                      # noqa: BLE001
                raise _err(e) from None
            finally:
                if tmp:
                    await d.s.close()
            out.append({"address": item["address"], "v": v, "q": q, "ts": now_iso()})
        return {"values": out}

    async def browse(self, args: dict) -> dict:
        """dev -> modules (from the hello) -> the module's data, walked from one <get> (cached 30 s) by path."""
        cfg = args.get("config") or self.config
        path = args.get("path") or ""
        if not path:
            return {"items": [{"path": x["id"], "name": x.get("name") or x["id"], "kind": "folder", "has_children": True,
                               "info": {"host": x["host"]}} for x in cfg["connection"]["devices"]]}
        did, _, sub = path.partition("|")
        key = (did, repr(cfg["connection"].get("devices")))
        cached = self._browse_cache.get(key)
        if cached is None or time.monotonic() - cached[0] > 30:
            d, tmp = await self._tmp(cfg, did)
            try:
                data = await d.s.get("operational", None)
                mods = dict(d.s.modules)
            finally:
                if tmp:
                    await d.s.close()
            cached = (time.monotonic(), data, mods)
            self._browse_cache = {key: cached}
        _, data, mods = cached
        prefix_of = {ns: m for m, (ns, _) in mods.items()}
        for p, ns in (cfg["connection"].get("namespaces") or {}).items():
            prefix_of.setdefault(ns, p)
        if not sub:
            present = {P.ns_of(e.tag) for e in data}
            items = [{"path": f"{did}|/{prefix_of.get(ns, ns)}", "name": prefix_of.get(ns, ns), "kind": "folder", "has_children": True,
                      "info": {"namespace": ns, "revision": next((r for m, (n, r) in mods.items() if n == ns), None),
                               "top_nodes": ", ".join(sorted({P.local(e.tag) for e in data if P.ns_of(e.tag) == ns}))[:200]}}
                     for ns in sorted(present, key=lambda n: prefix_of.get(n, n))]
            return {"items": items, "note": f"{len(mods)} modules advertised; those with data are listed"}
        def resolve(pfx: str) -> str:
            ns = next((n for n, m in prefix_of.items() if m == pfx), None)
            if ns is None:
                raise P.NetconfError("ADDR_INVALID", f"unknown module {pfx}")
            return ns
        if re.fullmatch(r"/[A-Za-z_][A-Za-z0-9_.-]*", sub):                  # a module: its top-level nodes
            ns = resolve(sub[1:])
            nodes, base, parent_ns = [e for e in data if P.ns_of(e.tag) == ns], "", None
        else:
            steps = P.parse_path(sub, resolve)
            nodes = P.select(data, steps)
            if len(nodes) != 1:
                raise ConnectorError("ADDR_INVALID", f"{sub} selects {len(nodes)} nodes")
            nodes, base, parent_ns = list(nodes[0]), sub, steps[-1].ns
        items, seen = [], set()
        limit = args.get("max_items", 2000)
        for e in nodes[:limit]:
            ns, name = P.ns_of(e.tag), P.local(e.tag)
            q = f"{prefix_of.get(ns, ns)}:{name}" if ns != parent_ns else name
            if len(e):
                kg = P.key_guess(e)
                siblings = [x for x in nodes if x.tag == e.tag]
                if len(siblings) > 1 and kg:
                    step = f"{q}[{kg[0]}='{kg[1]}']"
                    label = f"{name} {kg[1]}"
                else:
                    step, label = q, name
                if step in seen:
                    continue
                seen.add(step)
                items.append({"path": f"{did}|{base}/{step}", "name": label, "kind": "folder", "has_children": True,
                              "info": {"children": len(e)}})
            else:
                if q in seen:
                    continue
                seen.add(q)
                text = (e.text or "").strip()
                num = text.lstrip("-").replace(".", "", 1).isdigit()
                addr = {"device": did, "path": f"{base}/{q}"}
                items.append({"path": f"{did}|{base}/{q}", "name": name, "kind": "variable", "has_children": False,
                              "data_type": "float" if num else "string", "address": addr, "info": {"sample": text[:120]}})
                if num and any(w in name for w in ("octets", "pkts", "packets", "errors", "discards", "drops", "count")):
                    items.append({"path": f"{did}|{base}/{q}#rate", "name": f"{name} (rate /s)", "kind": "variable", "has_children": False,
                                  "data_type": "float", "address": {**addr, "rate": True}, "info": {"counter": True}})
        return {"items": items}

    async def diagnostics(self) -> dict:
        return {**self.stats, "devices": {k: {"session": d.s.session_id if d.s else None, "netconf": ("1.1" if d.s.framer.chunked else "1.0") if d.s else None,
                                              "modules": len(d.s.modules) if d.s else 0} for k, d in self.devs.items()}}
