"""Wireless M-Bus connector (spec OSS-DAQ-CON-001 section 15.31), built on opcare_connector_sdk and Opcare's own
wM-Bus code (receivers.py, opcare_connector_sdk/mbus.py).

Listens to water, heat, gas and electricity meters and heat cost allocators that transmit wireless M-Bus
(EN 13757-4, OMS; modes T1, C1, S1) through a receiver: an IMST iM871A / iU891A or Amber AMB8465 USB stick (local
or shared over TCP), or any gateway that forwards telegrams as hex lines. Encrypted telegrams are read with the
meter's AES-128 key (security modes 5 and 7). Meters heard but not configured are listed in browse.

Read-only (spec 12 and 15.31): it only receives. The receiver's link mode is set when configured to; nothing is
transmitted to meters.
"""
from __future__ import annotations

import asyncio
import random
import time

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso
from opcare_connector_sdk import mbus as M
from opcare_connector_sdk.lines import open_stream

from .receivers import Receiver


def to_type(v, data_type: str):
    if v is None:
        raise TypeError
    if data_type == "string":
        return str(v)
    if data_type == "bool":
        if isinstance(v, (int, float)) and v in (0, 1):
            return bool(v)
        raise TypeError
    if isinstance(v, str):
        raise TypeError
    if data_type in ("int", "enum"):
        if isinstance(v, float) and not v.is_integer():
            raise TypeError
        return int(v)
    return float(v)


def _key(text: str) -> bytes:
    k = bytes.fromhex(text.strip().replace(" ", ""))
    if len(k) != 16:
        raise ValueError
    return k


class WmbusConnector(Connector):
    type = "wmbus"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": False}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.task: asyncio.Task | None = None
        self.watch: asyncio.Task | None = None
        self.states: dict[str, str] = {}
        self.by_id: dict[str, dict] = {}                 # meter number -> device
        self.keys: dict[str, bytes] = {}
        self.heard: dict[str, dict] = {}                 # every meter heard: id -> summary
        self.last_records: dict[str, list] = {}
        self.last_seen: dict[str, float] = {}
        self.recent: dict[tuple, float] = {}
        self.receiver: Receiver | None = None
        self.stats = {"telegrams": 0, "decoded": 0, "duplicates": 0, "undecodable": 0, "reconnects": 0}

    def devices(self, config: dict) -> list[str]:
        return [d["id"] for d in config["connection"]["devices"]]

    def device_of(self, address: dict) -> str:
        return address["device"]

    async def validate(self, config: dict) -> list[str]:
        errs, seen = [], {}
        if config["connection"].get("transport", "tcp") == "tcp" and not config["connection"].get("port"):
            errs.append("a TCP gateway needs its port")
        for d in config["connection"]["devices"]:
            if d["meter_id"] in seen:
                errs.append(f"{d['id']}: meter {d['meter_id']} is also {seen[d['meter_id']]}")
            seen[d["meter_id"]] = d["id"]
        ids = {d["id"] for d in config["connection"]["devices"]}
        for p in config["points"]:
            a = p["address"]
            if a["device"] not in ids:
                errs.append(f"{p['tag_id']}: unknown device '{a['device']}'")
            if (a.get("record") is None) == (a.get("quantity") is None):
                errs.append(f"{p['tag_id']}: give either record (position) or quantity")
        return errs

    def _load(self, config: dict) -> None:
        self.by_id = {d["meter_id"]: d for d in config["connection"]["devices"]}
        self.keys = {}
        for d in config["connection"]["devices"]:
            if d.get("key_ref"):
                try:
                    self.keys[d["meter_id"]] = _key(self.secret(d["key_ref"]))
                except ValueError:
                    raise ConnectorError("CFG_INVALID", f"{d['id']}: the AES key has 16 bytes (32 hex digits)") from None

    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        self._load(config)
        self.task = asyncio.create_task(self._run())
        self.watch = asyncio.create_task(self._watchdog())

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        if config["connection"] != self.config.get("connection"):
            return False
        self.config, self.table = config, table
        return True

    async def stop(self) -> None:
        for t in (self.task, self.watch):
            if t:
                t.cancel()
        await asyncio.gather(*[t for t in (self.task, self.watch) if t], return_exceptions=True)

    def _blocked(self, request: str) -> None:
        if self.sink:
            self.sink.event("guard.blocked", "critical", f"Blocked wM-Bus {request}", attrs={"request": request})

    async def _open(self, config: dict) -> tuple:
        conn = config["connection"]
        kind = conn.get("receiver", "imst")
        default_baud = {"imst": 57600, "amber": 9600, "raw": 9600}[kind]
        line = {"transport": conn.get("transport", "tcp"), "host": conn.get("host"), "port": conn.get("port"),
                "serial": {"baud": default_baud, **(conn.get("serial") or {})} if conn.get("transport") == "serial" else None}
        stream = await open_stream(line, 10)
        rx = Receiver(stream, ReadOnlyGuard("wmbus", ALLOW["wmbus"], on_block=self._blocked), kind, conn.get("link_mode", "T1"))
        try:
            await rx.setup(conn.get("configure_receiver", True))
        except ConnectorError:
            await stream.close()
            raise
        return stream, rx

    async def _run(self) -> None:
        delay = 1.0
        while True:
            stream = None
            try:
                stream, self.receiver = await self._open(self.config)
                self.sink.event("wmbus.listening", "info", f"Listening with the {self.receiver.kind} receiver",
                                attrs={"link_mode": self.config["connection"].get("link_mode", "T1")})
                delay = 1.0
                while True:
                    tel, rssi = await self.receiver.telegram()
                    self.handle(tel, rssi)
            except ConnectorError as exc:
                self.stats["reconnects"] += 1
                self.sink.event("wmbus.receiver_lost", "medium", f"Receiver unavailable: {exc.message}", attrs={"error": exc.code})
            finally:
                if stream:
                    await stream.close()
            await asyncio.sleep(delay * random.uniform(0.8, 1.2))
            delay = min(delay * 2, 60.0)

    def decode(self, raw: bytes) -> tuple[M.Frame, M.Telegram | None, str | None]:
        f = M.parse_frame(raw)
        try:
            return f, M.decode_wireless(f, self.keys.get(f.id)), None
        except M.MbusError as exc:
            return f, None, str(exc)

    def handle(self, raw: bytes, rssi: int | None = None) -> None:
        self.stats["telegrams"] += 1
        try:
            f, t, err = self.decode(raw)
        except (M.MbusError, IndexError, ValueError):
            self.stats["undecodable"] += 1
            return
        now = time.monotonic()
        dup = (f.id, f.raw[11:16])
        if now - self.recent.get(dup, -99) < 10:
            self.stats["duplicates"] += 1                          # the same telegram through a repeater
            return
        self.recent = {k: v for k, v in self.recent.items() if now - v < 10}
        self.recent[dup] = now
        h = self.heard.setdefault(f.id, {"meter_id": f.id, "manufacturer": f.manufacturer, "medium": f.medium, "count": 0})
        h.update(count=h["count"] + 1, rssi_dbm=rssi, last=now_iso(), version=f.version,
                 encrypted=bool(t.encrypted) if t else True, security_mode=t.security_mode if t else None, error=err)
        if len(self.heard) > 1000:
            self.heard.pop(next(iter(self.heard)))
        d = self.by_id.get(f.id)
        if d is None:
            return
        dev = d["id"]
        self.last_seen[dev] = time.monotonic()
        if t is None:
            self.stats["undecodable"] += 1
            exc = ConnectorError("AUTH_FAILED" if err and err.startswith("key") else "PROTOCOL_ERROR", f"meter {f.id}: {err}")
            if self.states.get(dev) != "unreachable" or self.states.get(dev + ":err") != err:
                self.states[dev + ":err"] = err
                self._state(dev, "unreachable", exc, force=True)
            return
        self.stats["decoded"] += 1
        self._state(dev, "connected")
        self.sink.device_ok(dev)
        for k, r in enumerate(t.records):
            r.index = k
        self.last_records[dev] = t.records
        ts = now_iso()
        for p in self.table.by_device(dev):
            if not p.enabled:
                continue
            r = M.find_record(t.records, p.address)
            if r is None:
                self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, ts=ts, flags=["NOT_FOUND"])
                continue
            try:
                self.sink.value(p.tag_id, to_type(r.value, p.data_type), Q.GOOD, ts=ts)
            except (TypeError, ValueError):
                self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, ts=ts, flags=["TYPE_MISMATCH"])

    def _state(self, dev: str, state: str, exc=None, force: bool = False) -> None:
        if self.states.get(dev) != state or force:
            prev = self.states.get(dev)
            self.states[dev] = state
            if prev != state:
                self.sink.device_state(dev, state, exc)
            elif exc is not None:
                self.sink.event("wmbus.decode_failed", "high" if exc.code == "AUTH_FAILED" else "medium", exc.message, device=dev)

    async def _watchdog(self) -> None:
        """A meter that has not been heard for its silence limit is unreachable (its points go to 24)."""
        started = time.monotonic()
        while True:
            await asyncio.sleep(1)
            for d in self.config["connection"]["devices"]:
                limit = d.get("silence_s", 900)
                seen = self.last_seen.get(d["id"], started)
                if time.monotonic() - seen > limit and self.states.get(d["id"]) != "unreachable":
                    self._state(d["id"], "unreachable", ConnectorError("TIMEOUT", f"meter {d['meter_id']} not heard for {limit} s"))

    # ---------------------------------------------------------------- admin operations
    async def test_connection(self, config: dict) -> dict:
        """Opens the receiver, sets its link mode and listens a few seconds; reports which configured meters were heard."""
        t0 = time.monotonic()
        listen = 8
        heard = {}
        stream = None
        try:
            saved = self.keys
            self._load(config)
            stream, rx = await self._open(config)
            end = time.monotonic() + listen
            while time.monotonic() < end:
                try:
                    raw, rssi = await asyncio.wait_for(rx.telegram(), max(0.1, end - time.monotonic()))
                except asyncio.TimeoutError:
                    break
                try:
                    f, t, err = self.decode(raw)
                except (M.MbusError, IndexError, ValueError):
                    continue
                heard[f.id] = (f, t, err, rssi)
            self.keys = saved if self.task else self.keys
        except ConnectorError as exc:
            return {"devices": [{"id": d["id"], "ok": False, "error": exc.as_dict(), "latency_ms": round((time.monotonic() - t0) * 1000, 1)}
                                for d in config["connection"]["devices"]]}
        finally:
            if stream:
                await stream.close()
        out = []
        for d in config["connection"]["devices"]:
            e = {"id": d["id"], "latency_ms": round((time.monotonic() - t0) * 1000, 1)}
            if d["meter_id"] not in heard:
                e.update(ok=False, error={"code": "TIMEOUT", "message": f"meter {d['meter_id']} not heard in {listen} s "
                                          "(meters often send every 15 s to a few minutes; the receiver works if others are heard)"},
                         info={"heard_meters": len(heard)})
            else:
                f, t, err, rssi = heard[d["meter_id"]]
                if t is None:
                    e.update(ok=False, error={"code": "AUTH_FAILED" if err.startswith("key") else "PROTOCOL_ERROR", "message": err})
                else:
                    e.update(ok=True, info={"manufacturer": f.manufacturer, "medium": f.medium, "security_mode": t.security_mode,
                                            "records": len(t.records), "rssi_dbm": rssi, "heard_meters": len(heard)})
            out.append(e)
        return {"devices": out}

    async def browse(self, args: dict) -> dict:
        """"" -> configured meters and meters heard but not configured; "<device>" -> the records of its last telegram."""
        cfg = args.get("config") or self.config
        path = args.get("path") or ""
        devs = cfg["connection"]["devices"]
        if not path:
            if not self.task:
                await self._listen_for_browse(cfg, args.get("listen_s", 10))
            items = []
            for d in devs:
                h = self.heard.get(d["meter_id"], {})
                items.append({"path": d["id"], "name": d.get("name") or d["id"], "kind": "folder", "has_children": True,
                              "info": {"meter_id": d["meter_id"], "heard": bool(h), **{k: h[k] for k in ("manufacturer", "medium", "rssi_dbm", "last", "error") if h.get(k) is not None}}})
            known = {d["meter_id"] for d in devs}
            for mid, h in sorted(self.heard.items()):
                if mid in known:
                    continue
                items.append({"path": f"heard:{mid}", "name": f"{h['manufacturer']} {h['medium']} {mid}", "kind": "folder", "has_children": False,
                              "info": {"found": True, **{k: h[k] for k in ("rssi_dbm", "count", "encrypted", "security_mode", "last") if h.get(k) is not None}},
                              "device_entry": {"id": f"m-{mid}", "meter_id": mid, "name": f"{h['medium'].capitalize()} meter {mid}"}})
            return {"items": items}
        d = next((x for x in devs if x["id"] == path), None)
        if d is None:
            raise ConnectorError("ADDR_INVALID", f"unknown device '{path}'")
        recs = self.last_records.get(path)
        if recs is None:
            await self._listen_for_browse(cfg, args.get("listen_s", 20), until=d["meter_id"])
            recs = self.last_records.get(path)
        if recs is None:
            h = self.heard.get(d["meter_id"])
            if h and h.get("error"):
                raise ConnectorError("AUTH_FAILED" if h["error"].startswith("key") else "PROTOCOL_ERROR", h["error"])
            raise ConnectorError("TIMEOUT", f"meter {d['meter_id']} not heard yet")
        return {"items": M.record_items(path, recs)}

    async def _listen_for_browse(self, cfg: dict, seconds: float, until: str | None = None) -> None:
        stream = None
        try:
            self._load(cfg)
            self.by_id = {d["meter_id"]: d for d in cfg["connection"]["devices"]}
            stream, rx = await self._open(cfg)
            end = time.monotonic() + min(60, seconds)
            while time.monotonic() < end:
                try:
                    raw, rssi = await asyncio.wait_for(rx.telegram(), max(0.1, end - time.monotonic()))
                except asyncio.TimeoutError:
                    break
                self._browse_handle(raw, rssi)
                if until and any(d["meter_id"] == until and d["id"] in self.last_records for d in cfg["connection"]["devices"]):
                    break
        finally:
            if stream:
                await stream.close()

    def _browse_handle(self, raw: bytes, rssi) -> None:
        try:
            f, t, err = self.decode(raw)
        except (M.MbusError, IndexError, ValueError):
            return
        h = self.heard.setdefault(f.id, {"meter_id": f.id, "manufacturer": f.manufacturer, "medium": f.medium, "count": 0})
        h.update(count=h["count"] + 1, rssi_dbm=rssi, last=now_iso(), encrypted=bool(t.encrypted) if t else True,
                 security_mode=t.security_mode if t else None, error=err)
        d = self.by_id.get(f.id)
        if d and t:
            for k, r in enumerate(t.records):
                r.index = k
            self.last_records[d["id"]] = t.records

    async def diagnostics(self) -> dict:
        return {**self.stats, "receiver": {"kind": self.receiver.kind, **self.receiver.stats} if self.receiver else None,
                "devices": {k: v for k, v in self.states.items() if ":" not in k}, "heard": list(self.heard.values())[:100]}
