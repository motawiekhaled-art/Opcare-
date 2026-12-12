"""SRT stream connector (spec OSS-DAQ-CON-001 section 15.55), built on opcare_connector_sdk and Opcare's own SRT and
MPEG-TS code: no libsrt, ffmpeg or GStreamer.

Watches SRT contribution and distribution streams (encoders, gateways, decoders' outputs, cloud ingest points): whether
the stream is up, its bitrate, packet loss, retransmissions, round-trip time and latency, and from the MPEG-TS it carries
the programmes, codec, picture size, frame rate, audio codec and continuity errors. No picture is decoded or stored.

Read-only (spec 12 rule 17): the connector is an SRT receiver. It sends the handshake, ACK, NAK, ACKACK-free control
traffic a receiver must send (keepalive, shutdown) and never a data packet.
"""
from __future__ import annotations

import asyncio
import random
import time

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso

from .srt import KM_STATE, Receiver, SrtError
from .ts import TsAnalyzer

METRICS = {
    "online": ("bool", "int", "string"), "bitrate_kbps": ("float", "int"), "packets_received": ("int", "float"),
    "packets_lost": ("int", "float"), "packets_dropped": ("int", "float"), "packets_retransmitted": ("int", "float"),
    "loss_pct": ("float",), "rtt_ms": ("float", "int"), "latency_ms": ("int", "float"), "codec": ("string",),
    "resolution": ("string",), "width": ("int",), "height": ("int",), "fps": ("float", "int"), "audio_codec": ("string",),
    "programs": ("int",), "cc_errors": ("int", "float"), "encrypted": ("bool", "int", "string"), "peer_version": ("string",),
    "stream_id": ("string",), "uptime_s": ("float", "int"),
}
DEFAULT_TYPE = {m: t[0] for m, t in METRICS.items()}
NAMES = {"online": "Online", "bitrate_kbps": "Bitrate (kbit/s)", "packets_received": "Packets received", "packets_lost": "Packets lost",
         "packets_dropped": "Packets dropped (not recovered)", "packets_retransmitted": "Packets retransmitted", "loss_pct": "Packet loss (%)",
         "rtt_ms": "Round-trip time (ms)", "latency_ms": "Negotiated latency (ms)", "codec": "Video codec", "resolution": "Resolution",
         "width": "Width", "height": "Height", "fps": "Frames per second", "audio_codec": "Audio codec", "programs": "Programmes",
         "cc_errors": "TS continuity errors", "encrypted": "Encrypted", "peer_version": "Peer SRT version", "stream_id": "Stream id",
         "uptime_s": "Connected for (s)"}
VIDEO_METRICS = {"codec", "resolution", "width", "height", "fps"}


def convert(value, data_type: str):
    if value is None:
        raise TypeError("no value")
    if data_type == "string":
        return str(value).lower() if isinstance(value, bool) else str(value)
    if data_type == "bool":
        if isinstance(value, bool):
            return value
        raise TypeError("not on/off")
    if isinstance(value, str):
        raise TypeError("not a number")
    return int(round(value)) if data_type == "int" else float(value)


def version_str(v: int | None) -> str | None:
    return f"{v >> 16}.{(v >> 8) & 0xFF}.{v & 0xFF}" if v else None


class Stream:
    """One configured stream: its receiver, its TS analysis and the counters at the last publication."""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.id = cfg["id"]
        self.rx: Receiver | None = None
        self.ts = TsAnalyzer()
        self.state = "connecting"
        self.mark = (time.monotonic(), 0, 0, 0)               # time, packets, lost, bytes at the last publication
        self.last: dict | None = None
        self.last_at = 0.0
        self.task: asyncio.Task | None = None
        self.error: ConnectorError | None = None


class SrtConnector(Connector):
    type = "srt"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.streams: dict[str, Stream] = {}
        self.stats = {"connections": 0, "failed_connections": 0, "auth_errors": 0, "refused_senders": 0, "checks": 0}

    # ---------------------------------------------------------------- configuration
    def device_of(self, address: dict) -> str:
        return address["stream"]

    def devices(self, config: dict) -> list[str]:
        return [s["id"] for s in config["connection"]["streams"]]

    async def validate(self, config: dict) -> list[str]:
        errs = []
        streams = {s["id"]: s for s in config["connection"]["streams"]}
        binds = {}
        for s in streams.values():
            if s.get("mode", "caller") == "listener":
                if s.get("monitor", "continuous") != "continuous":
                    errs.append(f"connection/streams/{s['id']}: a listener waits for the sender: monitor must be 'continuous'")
                key = (s.get("bind_host", "0.0.0.0"), s["port"])
                if key in binds:
                    errs.append(f"connection/streams/{s['id']}: port {s['port']} is already the listener of stream {binds[key]}")
                binds[key] = s["id"]
                if not s.get("allowed_senders"):
                    errs.append(f"connection/streams/{s['id']}: a listener needs allowed_senders (spec 2 rule 4)")
            elif not s.get("host"):
                errs.append(f"connection/streams/{s['id']}: a caller needs host")
        seen = {}
        for p in config["points"]:
            a = p["address"]
            if a["stream"] not in streams:
                errs.append(f"{p['tag_id']}: no stream '{a['stream']}' in the connection")
            if p["data_type"] not in METRICS[a["metric"]]:
                errs.append(f"{p['tag_id']}: '{a['metric']}' cannot be '{p['data_type']}' (use {' or '.join(METRICS[a['metric']])})")
            key = (a["stream"], a["metric"], p["data_type"])
            if key in seen:
                errs.append(f"{p['tag_id']}: the same metric is already tag {seen[key]}")
            seen[key] = p["tag_id"]
        return errs

    def _acq(self, config: dict | None = None) -> dict:
        return (config or self.config).get("acquisition") or {}

    def _blocked(self, request: str) -> None:
        if self.sink:
            self.sink.event("guard.blocked", "critical", f"Blocked SRT request {request}", attrs={"request": request})

    def _guard(self) -> ReadOnlyGuard:
        return ReadOnlyGuard("srt", ALLOW["srt"], on_block=self._blocked)

    def _receiver(self, s: dict, ts: TsAnalyzer) -> Receiver:
        pw = self.secret(s["passphrase_ref"]) if s.get("passphrase_ref") else None
        if pw is not None and not 10 <= len(pw) <= 79:
            raise ConnectorError("CFG_INVALID", f"stream {s['id']}: an SRT passphrase has 10 to 79 characters")
        return Receiver(ts.feed, passphrase=pw, keylen=s.get("key_length", 16), latency_ms=s.get("latency_ms", 120),
                        stream_id=s.get("stream_id"), guard=self._guard(), allowed_senders=s.get("allowed_senders"))

    async def _call(self, s: dict, ts: TsAnalyzer, timeout: float) -> Receiver:
        rx = self._receiver(s, ts)
        try:
            await rx.call(s["host"], s.get("port", 9000), timeout)
        except SrtError as e:
            rx.close()
            raise ConnectorError(e.code, f"{s['host']}:{s.get('port', 9000)}: {e}") from None
        except OSError as e:
            rx.close()
            raise ConnectorError("CONN_REFUSED", f"{s['host']}:{s.get('port', 9000)}: {e}") from None
        return rx

    # ---------------------------------------------------------------- lifecycle
    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        for s in config["connection"]["streams"]:
            st = self.streams[s["id"]] = Stream(s)
            st.task = asyncio.create_task(self._run(st))

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        if config.get("connection") != self.config.get("connection") or self._acq(config) != self._acq():
            return False
        self.config, self.table = config, table
        return True

    async def stop(self) -> None:
        tasks = [st.task for st in self.streams.values() if st.task]
        for st in self.streams.values():
            if st.task:
                st.task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for st in self.streams.values():
            if st.rx:
                st.rx.close()
        self.streams = {}

    def _points(self, stream: str) -> list:
        return [p for p in self.table.points.values() if p.address["stream"] == stream]

    def _set_state(self, st: Stream, state: str, exc: ConnectorError | None = None) -> None:
        if state != st.state:
            st.state = state
            self.sink.device_state(st.id, state, exc)

    def _scan(self) -> float:
        return self._acq().get("default_scan_ms", 10000) / 1000

    async def _run(self, st: Stream) -> None:
        s = st.cfg
        if s.get("mode", "caller") == "listener":
            await self._run_listener(st)
            return
        delay = 2.0
        timeout = self._acq().get("request_timeout_ms", 5000) / 1000
        while True:
            try:
                if s.get("monitor", "continuous") == "sample":
                    await self._sample_cycle(st, timeout)
                    delay = 2.0
                    await asyncio.sleep(self._scan())
                    continue
                st.ts = TsAnalyzer()
                st.rx = await self._call(s, st.ts, timeout)
                self.stats["connections"] += 1
                self._connected(st)
                delay = 2.0
                await self._publish_while_connected(st)
                raise ConnectorError("CONN_CLOSED", f"stream {st.id}: {st.rx.closed_reason or 'connection lost'}")
            except ConnectorError as exc:
                self._down(st, exc)
            finally:
                if st.rx:
                    st.rx.close()
                    st.rx = None
            await asyncio.sleep(delay * random.uniform(0.8, 1.2))
            delay = min(delay * 2, 60.0)

    async def _sample_cycle(self, st: Stream, timeout: float) -> None:
        st.ts = TsAnalyzer()
        st.rx = await self._call(st.cfg, st.ts, timeout)
        self.stats["connections"] += 1
        self._connected(st)
        try:
            await asyncio.sleep(self._acq().get("sample_s", 5))
            if st.rx.state != "connected" and not st.rx.stats.packets:
                raise ConnectorError("CONN_CLOSED", f"stream {st.id}: {st.rx.closed_reason or 'connection lost'}")
            self._publish(st)
        finally:
            st.rx.close()
            st.rx = None

    async def _run_listener(self, st: Stream) -> None:
        s = st.cfg
        st.rx = self._receiver(s, st.ts)
        try:
            await st.rx.listen(s.get("bind_host", "0.0.0.0"), s["port"])
        except OSError as e:
            self._down(st, ConnectorError("CONN_REFUSED", f"cannot bind UDP {s['port']}: {e}"))
            return
        self._set_state(st, "connecting")
        was = False
        try:
            while True:
                await asyncio.sleep(self._scan() if was else min(self._scan(), 1.0))
                rx = st.rx
                self.stats["refused_senders"] = sum(sum(x.rx.refused_senders.values()) for x in self.streams.values() if x.rx)
                if rx.state == "connected":
                    if not was:
                        st.ts = TsAnalyzer()
                        rx.on_payload = st.ts.feed
                        self.stats["connections"] += 1
                        self._connected(st)
                        was = True
                        continue
                    self._publish(st)
                elif was or st.state != "unreachable":
                    was = False
                    reason = rx.closed_reason or "no sender connected"
                    self._down(st, ConnectorError("AUTH_FAILED" if "passphrase" in reason else "CONN_CLOSED",
                                                  f"stream {st.id}: {reason}"))
        finally:
            st.rx.close()
            st.rx = None

    def _connected(self, st: Stream) -> None:
        st.mark = (time.monotonic(), 0, 0, 0)
        st.error = None
        self._set_state(st, "connected")
        self.sink.device_ok(st.id)

    def _down(self, st: Stream, exc: ConnectorError) -> None:
        self.stats["failed_connections"] += 1
        st.error = exc
        if exc.code == "AUTH_FAILED":
            self.stats["auth_errors"] += 1
        if st.state == "connected":
            self.sink.event("srt.stream_down", "high", f"SRT stream {st.id} is down: {exc}", device=st.id,
                            attrs={"stream": st.id, "reason": str(exc)})
        self._set_state(st, "unreachable", exc)
        for p in self._points(st.id):
            m = p.address["metric"]
            if m == "online" and exc.code != "AUTH_FAILED":
                self.sink.value(p.tag_id, convert(False, p.data_type), Q.GOOD)
            else:
                self.sink.value(p.tag_id, None, Q.BAD if exc.code == "AUTH_FAILED" else Q.BAD_COMM_FAILURE,
                                flags=["AUTH"] if exc.code == "AUTH_FAILED" else [])

    async def _publish_while_connected(self, st: Stream) -> None:
        await asyncio.sleep(min(self._scan(), 2.0))            # a first picture of the stream soon after connecting
        while st.rx.state == "connected":
            self._publish(st)
            await asyncio.sleep(self._scan())

    # ---------------------------------------------------------------- values
    def _measure(self, st: Stream) -> dict:
        rx, s = st.rx, st.rx.stats
        now = time.monotonic()
        t0, p0, l0, b0 = st.mark
        dt = max(now - t0, 1e-3)
        dp, dl = s.packets - p0, s.lost - l0
        st.mark = (now, s.packets, s.lost, s.bytes)
        ts = st.ts.summary()
        m = {"online": True, "bitrate_kbps": round((s.bytes - b0) * 8 / dt / 1000, 1), "packets_received": s.packets,
             "packets_lost": s.lost, "packets_dropped": s.dropped, "packets_retransmitted": s.retransmitted,
             "loss_pct": round(100 * dl / (dp + dl), 3) if dp + dl else 0.0, "rtt_ms": round(s.rtt_us / 1000, 3),
             "latency_ms": rx.peer_latency_ms or rx.latency_ms, "codec": ts["codec"],
             "resolution": f"{ts['width']}x{ts['height']}" if ts["width"] else None, "width": ts["width"], "height": ts["height"],
             "fps": ts["fps"], "audio_codec": ts["audio_codec"], "programs": ts["programs"], "cc_errors": ts["cc_errors"],
             "encrypted": rx.encrypted, "peer_version": version_str(rx.peer_version), "stream_id": rx.stream_id,
             "uptime_s": round(now - getattr(rx, "connected_at", now), 1), "_ts_packets": ts["ts_packets"],
             "_scrambled": ts["scrambled"], "_streams": ts["streams"], "_decrypt_errors": s.decrypt_errors}
        st.last, st.last_at = m, now
        self.stats["checks"] += 1
        return m

    def _publish(self, st: Stream) -> None:
        m = self._measure(st)
        no_ts = not m["_ts_packets"]
        for p in self._points(st.id):
            metric = p.address["metric"]
            v = m.get(metric)
            if metric in VIDEO_METRICS | {"audio_codec", "programs", "cc_errors"} and no_ts:
                self.sink.value(p.tag_id, None, Q.BAD_COMM_FAILURE, flags=["NO_TS"])
                continue
            if v is None and metric in ("audio_codec", "stream_id"):
                v = "none"
            try:
                self.sink.value(p.tag_id, convert(v, p.data_type), Q.GOOD)
            except TypeError:
                self.sink.value(p.tag_id, None, Q.UNCERTAIN, flags=["UNKNOWN"])

    # ---------------------------------------------------------------- admin operations
    async def test_connection(self, config: dict) -> dict:
        out = []
        timeout = self._acq(config).get("request_timeout_ms", 5000) / 1000
        for s in config["connection"]["streams"]:
            t0 = time.monotonic()
            entry: dict = {"id": s["id"]}
            run = self.streams.get(s["id"])
            try:
                if s.get("mode", "caller") == "listener":
                    if run and run.rx and run.rx.state == "connected":
                        m = self._measure(run)
                    else:
                        raise ConnectorError("CONN_TIMEOUT", f"no sender is connected to UDP {s['port']}"
                                             + (" (the source is running and waiting)" if run else ""))
                else:
                    ts = TsAnalyzer()
                    st = Stream(s)
                    st.ts, st.rx = ts, await self._call(s, ts, timeout)
                    try:
                        st.mark = (time.monotonic(), 0, 0, 0)
                        await asyncio.sleep(min(self._acq(config).get("sample_s", 5), 3))
                        m = self._measure(st)
                    finally:
                        st.rx.close()
                info = {k: m[k] for k in ("bitrate_kbps", "rtt_ms", "latency_ms", "codec", "resolution", "fps", "audio_codec",
                                         "encrypted", "peer_version", "stream_id") if m.get(k) not in (None, "")}
                info["streams"] = m["_streams"] or "no MPEG-TS seen"
                info["loss_pct"] = m["loss_pct"]
                if m["_scrambled"]:
                    info["scrambled_ts_packets"] = m["_scrambled"]
                entry.update(ok=True, info=info)
            except ConnectorError as exc:
                entry.update(ok=False, error=exc.as_dict())
            entry["latency_ms"] = round((time.monotonic() - t0) * 1000, 1)
            out.append(entry)
        return {"devices": out}

    async def browse(self, args: dict) -> dict:
        cfg = args.get("config") or self.config
        if not cfg:
            raise ConnectorError("CFG_INVALID", "no configuration to browse")
        path = str(args.get("path") or "")
        streams = {s["id"]: s for s in cfg["connection"]["streams"]}
        if not path:
            items = []
            for sid, s in streams.items():
                run = self.streams.get(sid)
                where = f"listener :{s['port']}" if s.get("mode") == "listener" else f"{s.get('host')}:{s.get('port', 9000)}"
                items.append({"path": sid, "name": f"{s.get('name') or sid} ({where})", "kind": "folder", "has_children": True,
                              "info": {"state": run.state if run else "not running", "mode": s.get("mode", "caller")}})
            return {"items": items}
        if path not in streams:
            raise ConnectorError("ADDR_INVALID", f"no stream '{path}'")
        run = self.streams.get(path)
        m = run.last if run and run.last and time.monotonic() - run.last_at < 120 else None
        if m is None and streams[path].get("mode", "caller") != "listener" and not run:
            try:
                res = await self.test_connection({**cfg, "connection": {**cfg["connection"], "streams": [streams[path]]}})
                m = res["devices"][0].get("info")
            except ConnectorError:
                m = None
        items = []
        for metric, name in NAMES.items():
            v = (m or {}).get(metric)
            items.append({"path": f"{path}/{metric}", "name": name, "kind": "variable", "has_children": False,
                          "address": {"stream": path, "metric": metric}, "data_type": DEFAULT_TYPE[metric],
                          "info": {"sample": "" if v is None else str(v).lower() if isinstance(v, bool) else str(v)}})
        return {"items": items}

    async def read_now(self, args: dict) -> dict:
        wanted = []
        for t in args.get("tag_ids") or []:
            p = self.table.points.get(t) if self.table else None
            if p is None:
                raise ConnectorError("POINT_NOT_FOUND", f"no point {t}")
            wanted.append((t, p.address, p.data_type))
        for a in args.get("addresses") or []:
            wanted.append((None, a["address"], a.get("data_type") or DEFAULT_TYPE[a["address"]["metric"]]))
        out = []
        for tag, a, dt in wanted:
            st = self.streams.get(a["stream"])
            entry: dict = {"ts": now_iso()}
            if st and st.rx and st.rx.state == "connected":
                m = st.last if st.last and time.monotonic() - st.last_at < 2 else self._measure(st)
                try:
                    entry.update(v=convert(m.get(a["metric"]), dt), q=Q.GOOD)
                except TypeError:
                    entry.update(v=None, q=Q.UNCERTAIN)
            elif st and st.last and a["metric"] != "online" and time.monotonic() - st.last_at < 30:
                try:
                    entry.update(v=convert(st.last.get(a["metric"]), dt), q=Q.UNCERTAIN, flags=["LAST_SAMPLE"])
                except TypeError:
                    entry.update(v=None, q=Q.UNCERTAIN)
            elif a["metric"] == "online" and not (st and st.error and st.error.code == "AUTH_FAILED"):
                entry.update(v=convert(False, dt), q=Q.GOOD)
            else:
                entry.update(v=None, q=Q.BAD_COMM_FAILURE)
            entry.update({"t": tag} if tag else {"address": a})
            out.append(entry)
        return {"values": out}

    async def diagnostics(self) -> dict:
        streams = {}
        for sid, st in self.streams.items():
            rx = st.rx
            d = {"state": st.state, "error": str(st.error) if st.error else None}
            if rx:
                d.update(srt_state=rx.state, nak_sent=rx.stats.nak_sent, decrypt_errors=rx.stats.decrypt_errors,
                         km_state=KM_STATE.get(rx.km_state) if rx.km_state is not None else None,
                         refused_senders=dict(rx.refused_senders))
            if st.last:
                d["last"] = {k: v for k, v in st.last.items() if not k.startswith("_")}
            streams[sid] = d
        return {**self.stats, "streams": streams}
