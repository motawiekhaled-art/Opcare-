"""ETP 1.2 connector (spec OSS-DAQ-CON-001 section 15.35), built on opcare_connector_sdk and Opcare's own ETP code
(etp.py, ws.py, avro.py).

Streams real-time drilling and production channels from an ETP 1.2 store (WITSML 2.0 / RESQML / PRODML stores,
rig-site aggregators, OSDU real-time services): each configured data object (a Log or ChannelSet URI) is a device;
points name the channel mnemonic. On (re)connection the connector subscribes from the last index it published (kept
in /data), so time-indexed data missed during an outage is back-filled (up to `backfill_h`) and published as records
with the channel's own time; depth-indexed channels stream their new rows.

Read-only (spec 12 and 15.35): Core session messages, Discovery GetResources and ChannelSubscribe (metadata,
subscribe, unsubscribe, ranges) only.
"""
from __future__ import annotations

import asyncio
import base64
import datetime as dt
import json
import random
import ssl
import time

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso

from . import etp as E

TIME_KINDS = ("DateTime",)


def to_type(v, data_type: str):
    if v is None:
        raise TypeError
    if isinstance(v, list):
        raise TypeError
    if data_type == "string":
        return str(v)
    if data_type == "bool":
        return bool(v)
    if isinstance(v, (bytes, str)):
        raise TypeError
    if data_type in ("int", "enum"):
        return int(v)
    return float(v)


class EtpConnector(Connector):
    type = "etp"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": False}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.task: asyncio.Task | None = None
        self.session: E.EtpSession | None = None
        self.states: dict[str, str] = {}
        self.marks: dict[str, int] = {}
        self.channels: dict[int, dict] = {}                     # channel id -> {device, mnemonic, uom, time}
        self.stats = {"sessions": 0, "data_messages": 0, "values": 0, "backfilled": 0, "unknown_channels": 0}

    # ---------------------------------------------------------------- configuration
    def devices(self, config: dict) -> list[str]:
        return [d["id"] for d in config["connection"]["devices"]]

    def device_of(self, address: dict) -> str:
        return address["device"]

    async def validate(self, config: dict) -> list[str]:
        errs, seen = [], {}
        c = config["connection"]
        if c.get("auth", "basic") == "basic" and not (c.get("username") and c.get("password_ref")):
            errs.append("Basic authentication needs username and password_ref")
        if c.get("auth") == "bearer" and not c.get("token_ref"):
            errs.append("Bearer authentication needs token_ref")
        ids = set()
        for d in c["devices"]:
            ids.add(d["id"])
            if d["uri"] in seen:
                errs.append(f"{d['id']}: the same data object as {seen[d['uri']]}")
            seen[d["uri"]] = d["id"]
        for p in config["points"]:
            if p["address"]["device"] not in ids:
                errs.append(f"{p['tag_id']}: unknown device '{p['address']['device']}'")
        return errs

    def _blocked(self, request: str) -> None:
        if self.sink:
            self.sink.event("guard.blocked", "critical", f"Blocked ETP {request}", attrs={"request": request})

    async def _open(self, config: dict) -> E.EtpSession:
        c = config["connection"]
        headers = {}
        auth = c.get("auth", "basic")
        if auth == "basic":
            tok = base64.b64encode(f"{c['username']}:{self.secret(c['password_ref'])}".encode()).decode()
            headers["Authorization"] = f"Basic {tok}"
        elif auth == "bearer":
            headers["Authorization"] = f"Bearer {self.secret(c['token_ref'])}"
        ctx = None
        if c["url"].startswith("wss"):
            ctx = ssl.create_default_context(cafile=str(self.secret_path(c["ca_ref"]))) if c.get("ca_ref") else ssl.create_default_context()
            if c.get("verify_tls", True) is False:
                ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        timeout = (config.get("acquisition") or {}).get("request_timeout_ms", 15000) / 1000
        return await E.EtpSession.open(c["url"], ReadOnlyGuard("etp", ALLOW["etp"], on_block=self._blocked), headers, ctx, timeout)

    async def channels_of(self, s: E.EtpSession, d: dict) -> tuple[list[dict], dict]:
        """The channel metadata records of a Log / ChannelSet (or of one Channel URI)."""
        if ".Channel(" in d["uri"] and "ChannelSet" not in d["uri"]:
            uris = [d["uri"]]
        else:
            res = await s.get_resources(d["uri"], ["witsml20.Channel"], 1, "targets")
            uris = [r["uri"] for r in res]
            if not uris:
                return [], {}
        return await s.get_channel_metadata(uris)

    # ---------------------------------------------------------------- lifecycle
    def _marks_file(self):
        return self.state_file(f"etp-{self.config.get('source_id', 'source')}.json")

    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        try:
            self.marks = {k: int(v) for k, v in json.loads(self._marks_file().read_text()).get("marks", {}).items()}
        except (OSError, ValueError):
            self.marks = {}
        self.task = asyncio.create_task(self._loop())

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        return False                                            # resubscribe for the new set of channels

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        if self.session:
            await self.session.close()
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
            try:
                self.session = await self._open(self.config)
                self.stats["sessions"] += 1
                await self._subscribe_all()
                delay = 1.0
                last_save = time.monotonic()
                while not self.session.closed:
                    await asyncio.sleep(0.5)
                    if time.monotonic() - last_save > 5:
                        self._save()
                        last_save = time.monotonic()
                raise E.EtpError("CONN_CLOSED", self.session.close_reason or "the ETP session ended")
            except ConnectorError as exc:
                if self.session:
                    await self.session.close(send=False)
                self._save()
                for d in self.config["connection"]["devices"]:
                    self._state(d["id"], "unreachable", exc)
                await asyncio.sleep(delay * random.uniform(0.8, 1.2))
                delay = min(delay * 2, 120.0)

    async def _subscribe_all(self) -> None:
        s = self.session
        s.on_unsolicited = self._on_message
        self.channels.clear()
        now_us = E.micros(time.time())
        for d in self.config["connection"]["devices"]:
            pts = [p for p in self.table.by_device(d["id"]) if p.enabled]
            want = {p.address["mnemonic"] for p in pts}
            try:
                meta, errors = await self.channels_of(s, d)
            except E.EtpError as exc:
                if exc.code in ("CONN_CLOSED", "TIMEOUT"):
                    raise
                self._state(d["id"], "unreachable", exc)
                continue
            by_name = {m["channelName"]: m for m in meta}
            start: dict[int, int | None] = {}
            for name in want:
                m = by_name.get(name)
                if m is None:
                    for p in pts:
                        if p.address["mnemonic"] == name:
                            self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, flags=["NOT_FOUND"])
                    continue
                kind = m["indexes"][0]["indexKind"] if m["indexes"] else "DateTime"
                self.channels[m["id"]] = {"device": d["id"], "mnemonic": name, "uom": m["uom"], "time": kind in TIME_KINDS}
                if kind in TIME_KINDS:
                    horizon = now_us - int(d.get("backfill_h", 24) * 3600e6)
                    mark = self.marks.get(d["id"])
                    start[m["id"]] = max(horizon, mark + 1) if mark else horizon
                else:
                    start[m["id"]] = None
            if not start:
                self._state(d["id"], "connected")
                continue
            timed = {k: v for k, v in start.items() if v is not None}
            untimed = [k for k, v in start.items() if v is None]
            errs = {}
            if timed:
                errs.update(await s.subscribe(timed, self._on_message))
            if untimed:
                errs.update(await s.subscribe({k: None for k in untimed}, self._on_message, latest=1))
            self._state(d["id"], "connected")
            self.sink.device_ok(d["id"])
            if errs:
                self.sink.event("etp.subscribe_refused", "medium", f"{d['id']}: the store refused {len(errs)} channel(s)",
                                attrs={"device": d["id"], "errors": list(errs.values())[:5]})

    def _on_message(self, name: str, body: dict) -> None:
        if name == "ChannelData":
            self.stats["data_messages"] += 1
            self._data(body["data"])
        elif name == "SubscriptionsStopped":
            self.sink.event("etp.subscription_stopped", "medium", f"The store stopped {len(body.get('channelIds') or {})} channel(s): {body.get('reason', '')}",
                            attrs={"reason": body.get("reason", "")})

    def _data(self, items: list[dict]) -> None:
        now_us = E.micros(time.time())
        for it in items:
            ch = self.channels.get(it["channelId"])
            if ch is None:
                self.stats["unknown_channels"] += 1
                continue
            idx = E.plain(it["indexes"][0]["item"]) if it["indexes"] else None
            if ch["time"] and isinstance(idx, int):
                ts, record = E.iso(idx), True
                if now_us - idx > 60e6:
                    self.stats["backfilled"] += 1
                if idx > self.marks.get(ch["device"], 0):
                    self.marks[ch["device"]] = idx
            else:
                ts, record = now_iso(), False
            raw = E.plain(it["value"]["item"])
            for p in self.table.by_device(ch["device"]):
                if not p.enabled or p.address["mnemonic"] != ch["mnemonic"]:
                    continue
                if raw is None:
                    self.sink.value(p.tag_id, None, Q.BAD, ts=ts, flags=["NO_VALUE"], record=record)
                    continue
                try:
                    self.sink.value(p.tag_id, to_type(raw, p.data_type), Q.GOOD, ts=ts, record=record)
                    self.stats["values"] += 1
                except (TypeError, ValueError):
                    self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, ts=ts, flags=["TYPE_MISMATCH"], record=record)

    # ---------------------------------------------------------------- admin operations
    async def test_connection(self, config: dict) -> dict:
        t0 = time.monotonic()
        try:
            s = await self._open(config)
        except ConnectorError as exc:
            return {"devices": [{"id": d["id"], "ok": False, "error": exc.as_dict(), "latency_ms": round((time.monotonic() - t0) * 1000, 1)}
                                for d in config["connection"]["devices"]]}
        out = []
        try:
            for d in config["connection"]["devices"]:
                t1 = time.monotonic()
                e = {"id": d["id"]}
                try:
                    meta, errors = await self.channels_of(s, d)
                    if not meta:
                        raise E.EtpError("POINT_NOT_FOUND", f"{d['uri']}: no channels (is the URI a Log or ChannelSet?)")
                    kinds = sorted({m["indexes"][0]["indexKind"] for m in meta if m["indexes"]})
                    e.update(ok=True, info={"server": s.server["application"], "server_version": s.server["version"],
                                            "protocols": s.server["protocols"], "channels": len(meta), "index_kinds": kinds,
                                            "active": sum(1 for m in meta if m["status"] == "Active"), "sample_channels": [m["channelName"] for m in meta[:8]]})
                except ConnectorError as exc:
                    e.update(ok=False, error=exc.as_dict())
                e["latency_ms"] = round((time.monotonic() - t1) * 1000, 1)
                out.append(e)
        finally:
            await s.close()
        return {"devices": out}

    async def browse(self, args: dict) -> dict:
        """"" -> configured data objects and the store's Logs / ChannelSets (to add); "<device>" -> its channels."""
        cfg = args.get("config") or self.config
        path = args.get("path") or ""
        devs = cfg["connection"]["devices"]
        s = await self._open(cfg)
        try:
            if not path:
                items = [{"path": d["id"], "name": d.get("name") or d["id"], "kind": "folder", "has_children": True, "info": {"uri": d["uri"]}}
                         for d in devs]
                root = cfg["connection"].get("dataspace_uri", "eml:///")
                known = {d["uri"] for d in devs}
                for r in await s.get_resources(root, ["witsml20.Log", "witsml20.ChannelSet"], 4, "targets"):
                    name = r["name"] or r["uri"]
                    entry = {"id": "".join(ch if ch.isalnum() else "-" for ch in name.lower()).strip("-")[:60] or "log", "name": name, "uri": r["uri"]}
                    items.append({"path": f"resource:{r['uri']}", "name": name, "kind": "folder", "has_children": False, "device_entry": entry,
                                  "info": {"found": True, "known": r["uri"] in known, "uri": r["uri"], "active": r["activeStatus"] == "Active",
                                           "last_changed": E.iso(r["lastChanged"]) if r.get("lastChanged") else None}})
                return {"items": items}
            d = next((x for x in devs if x["id"] == path), None)
            if d is None:
                raise ConnectorError("ADDR_INVALID", f"unknown device '{path}'")
            meta, _ = await self.channels_of(s, d)
            items = []
            for m in meta:
                kind = m["dataKind"]
                dtype = "string" if kind == "typeString" else "int" if kind in ("typeInt", "typeLong") else "bool" if kind == "typeBoolean" else "float"
                idx = m["indexes"][0] if m["indexes"] else {}
                items.append({"path": f"{path}/{m['channelName']}", "name": m["channelName"], "kind": "variable", "has_children": False,
                              "data_type": dtype, "address": {"device": path, "mnemonic": m["channelName"]},
                              "info": {**({"unit": m["uom"]} if m["uom"] else {}), "index": idx.get("indexKind"), "status": m["status"],
                                       "source": m["source"], "uri": m["uri"]}})
            return {"items": items}
        finally:
            await s.close()

    async def diagnostics(self) -> dict:
        return {**self.stats, "session": (self.session.server if self.session else {}),
                "session_stats": (self.session.stats if self.session else {}),
                "marks": {k: E.iso(v) for k, v in self.marks.items()}, "channels": len(self.channels)}
