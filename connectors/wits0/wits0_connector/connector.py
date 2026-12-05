"""WITS level 0 connector (spec OSS-DAQ-CON-001 section 15.33), built on opcare_connector_sdk and Opcare's own WITS
code (wits.py).

Receives the WITS0 feed of a rig's electronic drilling recorder or mud-logging unit: on a serial line, by connecting
to the EDR's TCP port, or by listening for the EDR to connect. Each block's items become values; points name the
four-digit item code (record + item, e.g. 0108 bit depth). Time stamps are the reception time, or the block's own
date and time items (0105/0106) when `use_block_time` is set.

Read-only (spec 12 and 15.33): receives only. The single thing it may send is the empty WITS block some EDRs need as a
heartbeat (`heartbeat_s`), which carries no data and changes nothing on the rig.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import random
import time

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso
from opcare_connector_sdk.lines import open_stream

from . import wits as W

DEVICE = "feed"


def iso(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{t.microsecond // 1000:03d}Z"


def block_time(items: dict, tz: str | None) -> str | None:
    d, t = items.get("0105", "").strip(), items.get("0106", "").strip()
    try:
        d = str(int(float(d))).zfill(6)
        t = str(int(float(t))).zfill(6)
        naive = dt.datetime(2000 + int(d[0:2]), int(d[2:4]), int(d[4:6]), int(t[0:2]), int(t[2:4]), int(t[4:6]))
    except (ValueError, IndexError):
        return None
    try:
        from zoneinfo import ZoneInfo
        zone = ZoneInfo(tz) if tz else dt.timezone.utc
    except Exception:                                  # noqa: BLE001
        zone = dt.timezone.utc
    return iso(naive.replace(tzinfo=zone))


class Feed:
    """The open connection: a stream (serial or TCP client) or the accepted connection of a listener."""

    def __init__(self, conn: dict, guard: ReadOnlyGuard, timeout: float):
        self.conn, self.guard, self.timeout = conn, guard, timeout
        self.stream = None
        self.server = None
        self.accepted: asyncio.Queue = asyncio.Queue()
        self.peer = None
        self.rejected: dict[str, int] = {}

    async def open(self) -> None:
        c = self.conn
        mode = c.get("mode", "client")
        self.guard.check("CONNECT")
        if mode == "listen":
            if self.server is None:
                try:
                    self.server = await asyncio.start_server(self._accept, c.get("bind_address", "0.0.0.0"), c["bind_port"])
                except OSError as exc:
                    raise ConnectorError("CONN_REFUSED", f"cannot listen on port {c['bind_port']}: {exc.strerror or exc}") from None
            r, w = await self.accepted.get()
            self.stream = _Accepted(r, w)
            self.peer = w.get_extra_info("peername")
        elif mode == "serial":
            self.stream = await open_stream({"transport": "serial", "serial": {"baud": 9600, **c["serial"]}}, self.timeout)
        else:
            self.stream = await open_stream({"transport": "tcp", "host": c["host"], "port": c["port"]}, self.timeout)

    async def _accept(self, r, w) -> None:
        peer = (w.get_extra_info("peername") or ("?",))[0]
        if peer not in (self.conn.get("allowed_senders") or []):   # spec 2 rule 4: configured senders only
            self.rejected[peer] = self.rejected.get(peer, 0) + 1
            w.close()
            return
        if self.stream is not None and not getattr(self.stream, "closed", False):
            w.close()                                   # one rig feed at a time
            return
        await self.accepted.put((r, w))

    async def read(self) -> bytes:
        self.guard.check("RECEIVE")
        return await self.stream.read(4096)

    async def heartbeat(self) -> None:
        self.guard.check("HEARTBEAT")
        await self.stream.write(W.heartbeat())

    async def close_stream(self) -> None:
        if self.stream:
            await self.stream.close()
        self.stream = None

    async def close(self) -> None:
        await self.close_stream()
        if self.server:
            self.server.close()
            self.server = None


class _Accepted:
    def __init__(self, r, w):
        self.r, self.w, self.closed = r, w, False

    async def read(self, n=4096) -> bytes:
        try:
            d = await self.r.read(n)
        except (ConnectionError, OSError):
            d = b""
        if not d:
            self.closed = True
        return d

    async def write(self, data: bytes) -> None:
        try:
            self.w.write(data)
            await self.w.drain()
        except (ConnectionError, OSError) as exc:
            raise ConnectorError("CONN_CLOSED", str(exc)) from None

    async def close(self) -> None:
        self.closed = True
        try:
            self.w.close()
        except OSError:
            pass


class Wits0Connector(Connector):
    type = "wits0"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": False}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.task: asyncio.Task | None = None
        self.state = None
        self.last: dict[str, tuple[str, float]] = {}            # item -> (raw value, monotonic time)
        self.feed: Feed | None = None
        self.stats = {"blocks": 0, "items": 0, "bad_lines": 0, "heartbeats": 0, "connections": 0}

    def devices(self, config: dict) -> list[str]:
        return [DEVICE]

    def device_of(self, address: dict) -> str:
        return DEVICE

    async def validate(self, config: dict) -> list[str]:
        errs, seen = [], {}
        c = config["connection"]
        if c.get("mode", "client") == "client" and not (c.get("host") and c.get("port")):
            errs.append("connecting to the EDR needs its host and port")
        if c.get("mode") == "listen" and not c.get("bind_port"):
            errs.append("listening for the EDR needs bind_port")
        if c.get("mode") == "listen" and not c.get("allowed_senders"):
            errs.append("listening for the EDR needs allowed_senders (the EDR's IP addresses)")
        for p in config["points"]:
            code = p["address"]["item"]
            if (code, p["data_type"]) in seen:
                errs.append(f"{p['tag_id']}: item {code} is also {seen[(code, p['data_type'])]}")
            seen[(code, p["data_type"])] = p["tag_id"]
        return errs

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
        if self.feed:
            await self.feed.close()

    def _blocked(self, request: str) -> None:
        if self.sink:
            self.sink.event("guard.blocked", "critical", f"Blocked WITS {request}", attrs={"request": request})

    def _set(self, state: str, exc=None) -> None:
        if self.state != state:
            self.state = state
            self.sink.device_state(DEVICE, state, exc)

    async def _loop(self) -> None:
        conn = self.config["connection"]
        timeout = (self.config.get("acquisition") or {}).get("request_timeout_ms", 10000) / 1000
        self.feed = Feed(conn, ReadOnlyGuard("wits0", ALLOW["wits0"], on_block=self._blocked), timeout)
        delay = 1.0
        while True:
            try:
                await self.feed.open()
                self.stats["connections"] += 1
                await self._receive()
                delay = 1.0
                raise ConnectorError("CONN_CLOSED", "the WITS feed closed the connection")
            except ConnectorError as exc:
                await self.feed.close_stream()
                self._set("unreachable", exc)
                await asyncio.sleep(delay * random.uniform(0.8, 1.2))
                delay = min(delay * 2, 30.0)

    async def _receive(self) -> None:
        conn = self.config["connection"]
        parser = W.Parser()
        silence = conn.get("silence_s", 60)
        hb = conn.get("heartbeat_s", 0)
        last_hb = time.monotonic()
        last_data = time.monotonic()
        while True:
            wait = min(silence, hb or silence, 5.0)
            try:
                data = await asyncio.wait_for(self.feed.read(), wait)
            except asyncio.TimeoutError:
                data = None
            if data == b"":
                return
            now = time.monotonic()
            if hb and now - last_hb >= hb:
                await self.feed.heartbeat()
                self.stats["heartbeats"] += 1
                last_hb = now
            if data is None:
                if now - last_data > silence:
                    self._set("unreachable", ConnectorError("TIMEOUT", f"no WITS data for {silence} s"))
                continue
            last_data = now
            for block in parser.feed(data):
                self._set("connected")
                self.sink.device_ok(DEVICE)
                self._publish(block)
            self.stats["bad_lines"] = parser.bad_lines

    def _publish(self, block: W.Block) -> None:
        self.stats["blocks"] += 1
        self.stats["items"] += len(block.items)
        now = time.monotonic()
        for code, raw in block.items.items():
            self.last[code] = (raw, now)
        conn = self.config["connection"]
        ts = (block_time(block.items, conn.get("time_zone")) if conn.get("use_block_time") else None) or now_iso()
        for p in self.table.by_device(DEVICE):
            code = p.address["item"]
            if p.enabled and code in block.items:
                try:
                    v = W.value_of(block.items[code], p.data_type)
                except ValueError:
                    self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, ts=ts, flags=["TYPE_MISMATCH"])
                    continue
                if v is None:
                    self.sink.value(p.tag_id, None, Q.BAD, ts=ts, flags=["NO_VALUE"])
                else:
                    self.sink.value(p.tag_id, v, Q.GOOD, ts=ts)

    # ---------------------------------------------------------------- admin operations
    async def _listen_once(self, config: dict, seconds: float) -> tuple[list[W.Block], dict]:
        """Open the feed (or reuse the running one's last values) and collect blocks for a few seconds."""
        if self.config and config["connection"] == self.config.get("connection") and self.last:
            return [], {}
        feed = Feed(config["connection"], ReadOnlyGuard("wits0", ALLOW["wits0"], on_block=self._blocked), 10)
        blocks: list[W.Block] = []
        parser = W.Parser()
        t0 = time.monotonic()
        try:
            await asyncio.wait_for(feed.open(), seconds)
            end = time.monotonic() + seconds
            while time.monotonic() < end and len(blocks) < 50:
                try:
                    data = await asyncio.wait_for(feed.read(), max(0.05, end - time.monotonic()))
                except asyncio.TimeoutError:
                    break
                if not data:
                    break
                blocks += parser.feed(data)
                if blocks and time.monotonic() - t0 > 2.5:
                    break
        except asyncio.TimeoutError:
            raise ConnectorError("TIMEOUT", "the rig did not connect" if config["connection"].get("mode") == "listen"
                                 else "no connection to the WITS feed") from None
        finally:
            await feed.close()
        return blocks, {"latency_ms": round((time.monotonic() - t0) * 1000, 1), "bad_lines": parser.bad_lines}

    async def test_connection(self, config: dict) -> dict:
        t0 = time.monotonic()
        try:
            blocks, info = await self._listen_once(config, (config.get("acquisition") or {}).get("test_listen_s", 8))
            if not blocks and not self.last:
                return {"devices": [{"id": DEVICE, "ok": False, "latency_ms": round((time.monotonic() - t0) * 1000, 1),
                                     "error": {"code": "TIMEOUT", "message": "connected, but no WITS block arrived"}}]}
            items = {k for b in blocks for k in b.items} or set(self.last)
            return {"devices": [{"id": DEVICE, "ok": True, "latency_ms": info.get("latency_ms", 0),
                                 "info": {"blocks": len(blocks), "items": len(items), "records": sorted({k[:2] for k in items}),
                                          "bad_lines": info.get("bad_lines", 0), "sample": {k: v for b in blocks[-1:] for k, v in list(b.items.items())[:6]}}}]}
        except ConnectorError as exc:
            return {"devices": [{"id": DEVICE, "ok": False, "error": exc.as_dict(), "latency_ms": round((time.monotonic() - t0) * 1000, 1)}]}

    async def browse(self, args: dict) -> dict:
        """The items heard on the feed (the running source's, or a few seconds of listening) with their WITS names."""
        cfg = args.get("config") or self.config
        blocks, _ = await self._listen_once(cfg, args.get("listen_s", 8))
        seen: dict[str, str] = {k: v for k, (v, _) in self.last.items()} if not blocks else {}
        for b in blocks:
            seen.update(b.items)
        items = []
        for code in sorted(seen):
            name, unit = W.item_name(code)
            raw = seen[code]
            try:
                float(raw)
                dtype = "float"
            except ValueError:
                dtype = "string"
            items.append({"path": code, "name": f"{code} · {name}", "kind": "variable", "has_children": False, "data_type": dtype,
                          "address": {"item": code}, "info": {"sample": raw, "record": code[:2], **({"unit": unit} if unit else {})}})
        return {"items": items}

    async def diagnostics(self) -> dict:
        return {**self.stats, "state": self.state, "items_seen": len(self.last),
                "peer": str(self.feed.peer) if self.feed and self.feed.peer else None,
                "rejected_senders": dict(self.feed.rejected) if self.feed else {}}
