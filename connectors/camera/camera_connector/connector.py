"""IP camera connector (spec OSS-DAQ-CON-001 section 15.7), built on opcare_connector_sdk and our own ONVIF, RTSP and
H.264 / H.265 code: no third-party camera or video library.

Registers a camera and watches its health; it does not analyse video. With ONVIF it reads the device information,
media profiles and stream URI, and receives events (motion, tampering, digital inputs, analytics rules ...) by
pull-point subscription; for every camera it checks the stream at an interval by playing it for a few seconds over
RTSP and measuring frames per second, bitrate, resolution and codec.

Read-only (spec 12 and 15.7): only the ONVIF operations and RTSP methods of the allow-list are built; nothing
changes the camera's configuration, moves it, opens relays or reboots it.
"""
from __future__ import annotations

import asyncio
import random
import time
from datetime import datetime, timezone

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso

from . import discovery
from .http import tls_context
from .onvif import OnvifClient, OnvifFault, Profile
from .rtsp import RtspClient, StreamStats, sps_from_fmtp, strip_credentials

DEVICE = "camera"
FRESH_S = 10                 # read_now reuses a stream check younger than this instead of opening a second RTSP session
METRIC_TYPES = {"online": ("bool", "int", "string"), "fps": ("float", "int"), "bitrate_kbps": ("float", "int"),
                "resolution": ("string",), "codec": ("string",), "onvif_event": ("bool", "int", "string")}
DEFAULT_TYPE = {"online": "bool", "fps": "float", "bitrate_kbps": "float", "resolution": "string", "codec": "string",
                "onvif_event": "bool"}


def iso(s: str | None) -> str | None:
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def convert(value, data_type: str):
    if value is None:
        raise TypeError("no value")
    if data_type == "string":
        return str(value).lower() if isinstance(value, bool) else str(value)
    if data_type == "bool":
        if isinstance(value, bool):
            return value
        raise TypeError("not on/off")
    if data_type == "int":
        if isinstance(value, bool):
            return int(value)
        if isinstance(value, (int, float)):
            return int(round(value))
        raise TypeError("not a number")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    raise TypeError("not a number")


class CameraConnector(Connector):
    type = "camera"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.task: asyncio.Task | None = None
        self.state = "connecting"
        self.onvif: OnvifClient | None = None
        self.rtsp_url: str | None = None
        self.profile: Profile | None = None
        self.last: StreamStats | None = None
        self.last_at = 0.0
        self.event_state: dict[str, tuple] = {}              # topic -> (value, ts)
        self.discovery_target = discovery.TARGET             # tests point this at a simulated camera
        self.stats = {"checks": 0, "failed_checks": 0, "events": 0, "pull_points": 0, "auth_errors": 0}
        self._wake = asyncio.Event()

    # ---------------------------------------------------------------- configuration
    def device_of(self, address: dict) -> str:
        return DEVICE

    def devices(self, config: dict) -> list[str]:
        return [DEVICE]

    async def validate(self, config: dict) -> list[str]:
        errs = []
        conn = config["connection"]
        if conn.get("rtsp_transport", "tcp") == "udp":
            errs.append("connection/rtsp_transport: 'udp' is not supported by camera connector 1.0 (use 'tcp': RTP "
                        "inside the RTSP connection, no extra ports)")
        if conn.get("username") and not conn.get("password_ref"):
            errs.append("connection: a user name needs password_ref")
        seen = {}
        for p in config["points"]:
            a = p["address"]
            if p["data_type"] not in METRIC_TYPES[a["metric"]]:
                errs.append(f"{p['tag_id']}: '{a['metric']}' cannot be '{p['data_type']}' (use "
                            f"{' or '.join(METRIC_TYPES[a['metric']])})")
            if a["metric"] == "onvif_event" and not conn.get("onvif"):
                errs.append(f"{p['tag_id']}: ONVIF events need connection.onvif = true")
            key = (a["metric"], a.get("topic"), p["data_type"])
            if key in seen:
                errs.append(f"{p['tag_id']}: the same metric is already tag {seen[key]}")
            seen[key] = p["tag_id"]
        return errs

    def _acq(self, config: dict | None = None) -> dict:
        return (config or self.config).get("acquisition") or {}

    def _blocked(self, request: str) -> None:
        if self.sink:
            self.sink.event("guard.blocked", "critical", f"Blocked camera request {request}", attrs={"request": request})

    def _guard(self) -> ReadOnlyGuard:
        return ReadOnlyGuard("camera", ALLOW["camera"], on_block=self._blocked)

    def _credentials(self, config: dict) -> tuple[str | None, str | None]:
        c = config["connection"]
        return c.get("username"), (self.secret(c["password_ref"]) if c.get("password_ref") else None)

    def _onvif(self, config: dict, host: str | None = None, port: int | None = None) -> OnvifClient:
        c = config["connection"]
        user, pw = self._credentials(config)
        tls = c.get("tls") or {}
        ctx = tls_context(self.secret(tls["ca_cert_ref"]) if tls.get("ca_cert_ref") else None) if tls.get("enabled") else None
        return OnvifClient(host or c["host"], port or c.get("onvif_port", 80), self._guard(), username=user, password=pw,
                           secure=bool(tls.get("enabled")), ssl_ctx=ctx,
                           timeout=self._acq(config).get("request_timeout_ms", 10000) / 1000)

    def _rtsp(self, config: dict, url: str) -> RtspClient:
        user, pw = self._credentials(config)
        return RtspClient(url, self._guard(), username=user, password=pw,
                          timeout=self._acq(config).get("request_timeout_ms", 10000) / 1000)

    @staticmethod
    def _pick(profiles: list[Profile], token: str | None) -> Profile:
        if token:
            for p in profiles:
                if p.token == token:
                    return p
            raise ConnectorError("ADDR_INVALID", f"the camera has no media profile '{token}' "
                                                 f"(it has {', '.join(p.token for p in profiles) or 'none'})")
        for p in profiles:
            if p.encoding.upper() in ("H264", "H265", "HEVC"):
                return p
        if not profiles:
            raise ConnectorError("ADDR_INVALID", "the camera has no media profiles")
        return profiles[0]

    async def _resolve(self, config: dict) -> tuple[str, OnvifClient | None, Profile | None, dict]:
        """-> (stream URL, ONVIF client, profile, device info)"""
        c = config["connection"]
        if not c.get("onvif"):
            return c["rtsp_url"], None, None, {}
        cli = self._onvif(config)
        info = await cli.connect()
        prof = self._pick(await cli.profiles(), c.get("profile_token"))
        prof.stream_uri = await cli.stream_uri(prof.token)
        return prof.stream_uri, cli, prof, info

    # ---------------------------------------------------------------- lifecycle
    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        self.task = asyncio.create_task(self._run())

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        if config.get("connection") != self.config.get("connection") or self._acq(config) != self._acq():
            return False
        self.config, self.table = config, table
        self._wake.set()
        return True

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None

    def _points(self, metric: str | None = None) -> list:
        return [p for p in self.table.points.values() if metric is None or p.address["metric"] == metric]

    def _set_state(self, state: str, exc: ConnectorError | None = None) -> None:
        if state != self.state:
            self.state = state
            self.sink.device_state(DEVICE, state, exc)

    async def _run(self) -> None:
        delay = 2.0
        while True:
            events = None
            try:
                self.rtsp_url, self.onvif, self.profile, _ = await self._resolve(self.config)
                if self.onvif and self._points("onvif_event"):
                    events = asyncio.create_task(self._events(self.onvif))
                await self._check_loop()
            except ConnectorError as exc:
                self.stats["failed_checks"] += 1
                if exc.code == "AUTH_FAILED":
                    self.stats["auth_errors"] += 1
                    self._set_state("unreachable", exc)
                    for p in self._points():                  # spec 15.7: authentication errors -> 0 with AUTH
                        self.sink.value(p.tag_id, None, Q.BAD, flags=["AUTH"])
                else:
                    self._set_state("unreachable", exc)
                    for p in self._points("online"):          # the camera is offline: online = false
                        self.sink.value(p.tag_id, convert(False, p.data_type), Q.GOOD)
            except OnvifFault as exc:
                self._set_state("unreachable", ConnectorError("PROTOCOL_ERROR", f"ONVIF fault {exc}"))
            finally:
                if events:
                    events.cancel()
                    await asyncio.gather(events, return_exceptions=True)
            await asyncio.sleep(delay * random.uniform(0.8, 1.2))
            delay = min(delay * 2, 60.0)

    async def _check_loop(self) -> None:
        while True:
            await self._check()
            self._set_state("connected")
            self.sink.device_ok(DEVICE)
            try:
                await asyncio.wait_for(self._wake.wait(), self._acq().get("default_scan_ms", 60000) / 1000)
                self._wake.clear()
            except asyncio.TimeoutError:
                pass

    async def _sample(self, config: dict, url: str, seconds: float) -> StreamStats:
        r = self._rtsp(config, url)
        await r.open()
        try:
            await r.describe()
            return await r.sample(seconds)
        finally:
            await r.close()

    async def _check(self) -> None:
        stats = await self._sample(self.config, self.rtsp_url, self._acq().get("stream_sample_s", 5))
        self.stats["checks"] += 1
        if self.profile and not stats.width and self.profile.width:
            stats.width, stats.height = self.profile.width, self.profile.height
        self.last, self.last_at = stats, time.monotonic()
        self._publish(stats)

    def _metric(self, stats: StreamStats, metric: str):
        return {"online": True, "fps": stats.fps, "bitrate_kbps": stats.bitrate_kbps, "resolution": stats.resolution,
                "codec": stats.codec or None}.get(metric)

    def _publish(self, stats: StreamStats) -> None:
        for p in self._points():
            m = p.address["metric"]
            if m == "onvif_event":
                continue
            v = self._metric(stats, m)
            if m == "fps" and not stats.frames:
                self.sink.value(p.tag_id, None, Q.BAD_COMM_FAILURE, flags=["NO_VIDEO"])
                continue
            try:
                self.sink.value(p.tag_id, convert(v, p.data_type), Q.GOOD)
            except TypeError:
                self.sink.value(p.tag_id, None, Q.UNCERTAIN, flags=["UNKNOWN"])

    # ---------------------------------------------------------------- ONVIF events
    async def _events(self, cli: OnvifClient) -> None:
        lifetime = 60
        while True:
            try:
                addr = await cli.create_pull_point(lifetime)
                self.stats["pull_points"] += 1
            except (OnvifFault, ConnectorError) as exc:
                self.sink.event("config.rejected", "medium", f"The camera does not deliver ONVIF events ({exc}): "
                                "event tags get no values", device=DEVICE)
                for p in self._points("onvif_event"):
                    self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, flags=["NO_EVENTS"])
                return
            renew_at = time.monotonic() + lifetime / 2
            try:
                while True:
                    for ev in await cli.pull(addr, wait_s=5):
                        self._on_event(ev)
                    if time.monotonic() >= renew_at:
                        await cli.renew(addr, lifetime)
                        renew_at = time.monotonic() + lifetime / 2
            except (OnvifFault, ConnectorError):
                await asyncio.sleep(2)                       # subscription lost: make a new one
            except asyncio.CancelledError:
                try:
                    await asyncio.wait_for(cli.unsubscribe(addr), 2)
                except (OnvifFault, ConnectorError, asyncio.TimeoutError):
                    pass
                raise

    def _on_event(self, ev) -> None:
        self.stats["events"] += 1
        if ev.operation == "Deleted":
            return
        ts = iso(ev.time)
        self.event_state[ev.topic] = (ev.value, ts)
        for p in self._points("onvif_event"):
            want = p.address.get("topic", "")
            if want and want.split(":", 1)[-1].lower() == ev.topic.split(":", 1)[-1].lower():
                try:
                    self.sink.value(p.tag_id, convert(ev.value, p.data_type), Q.GOOD, ts=ts)
                except TypeError:
                    self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, ts=ts, flags=["TYPE_MISMATCH"])

    # ---------------------------------------------------------------- admin operations
    async def test_connection(self, config: dict) -> dict:
        t0 = time.monotonic()
        entry: dict = {"id": DEVICE}
        try:
            url, cli, prof, info = await self._resolve(config)
            r = self._rtsp(config, url)
            await r.open()
            try:
                tracks = await r.describe()
            finally:
                await r.close()
            video = next((t for t in tracks if t.media == "video"), None)
            sps = sps_from_fmtp(video) if video else None
            out = {**{k: v for k, v in info.items() if v}, "stream_uri": strip_credentials(url)[0],
                   "codec": (sps or {}).get("codec") or (video.encoding if video else None),
                   "resolution": f"{sps['width']}x{sps['height']}" if sps else
                   (f"{prof.width}x{prof.height}" if prof and prof.width else None)}
            if cli:
                out["profile"] = f"{prof.name} ({prof.token})"
                out["profiles"] = len(await cli.profiles())
                try:
                    out["event_topics"] = len(await cli.event_topics())
                except (OnvifFault, ConnectorError):
                    out["event_topics"] = 0
            entry.update(ok=True, info={k: v for k, v in out.items() if v is not None})
        except ConnectorError as exc:
            entry.update(ok=False, error=exc.as_dict())
        except OnvifFault as exc:
            entry.update(ok=False, error={"code": "PROTOCOL_ERROR", "message": f"ONVIF fault {exc}"})
        entry["latency_ms"] = round((time.monotonic() - t0) * 1000, 1)
        return {"devices": [entry]}

    async def browse(self, args: dict) -> dict:
        cfg = args.get("config") or self.config
        path = str(args.get("path") or "")
        if not path:                                          # WS-Discovery: multicast, or one address where it is blocked
            target = self.discovery_target
            if args.get("address"):
                h_, _, p_ = str(args["address"]).strip().partition(":")
                target = (h_, int(p_) if p_.isdigit() else 3702)
            found = await discovery.probe(self._guard(), min(float(args.get("listen_s", 5)), 30), target)
            return {"items": [{"path": f"{f['host']}:{f['port']}", "name": f"{f.get('name') or f.get('hardware') or 'ONVIF camera'} ({f['host']})",
                               "kind": "folder", "has_children": True,
                               "info": {k: v for k, v in {"host": f["host"], "onvif_port": f["port"], "manufacturer": f.get("manufacturer"),
                                                          "model": f.get("hardware"), "location": f.get("location"),
                                                          "xaddr": f["xaddrs"][0] if f["xaddrs"] else None}.items() if v}}
                              for f in found]}
        if not cfg:
            raise ConnectorError("CFG_INVALID", "no configuration to browse")
        host, _, port = path.partition(":")
        conf = {**cfg, "connection": {**cfg["connection"], "host": host or cfg["connection"]["host"],
                                      "onvif_port": int(port) if port else cfg["connection"].get("onvif_port", 80)}}
        items = []
        prof = None
        if conf["connection"].get("onvif"):
            cli = self._onvif(conf)
            await cli.connect()
            profiles = await cli.profiles()
            for p in profiles:
                try:
                    p.stream_uri = strip_credentials(await cli.stream_uri(p.token))[0]
                except (OnvifFault, ConnectorError):
                    pass
            prof = self._pick(profiles, conf["connection"].get("profile_token")) if profiles else None
            for p in profiles:
                items.append({"path": f"{path}/profile/{p.token}", "name": f"Profile {p.name} ({p.token})", "kind": "object",
                              "has_children": False, "info": {k: v for k, v in {
                                  "encoding": p.encoding, "resolution": f"{p.width}x{p.height}" if p.width else None,
                                  "fps_limit": p.fps_limit, "bitrate_limit_kbps": p.bitrate_limit, "stream_uri": p.stream_uri,
                                  "used": p is prof}.items() if v is not None}})
            try:
                topics = await cli.event_topics()
            except (OnvifFault, ConnectorError):
                topics = []
            for t in topics:
                state = self.event_state.get(t)
                items.append({"path": f"{path}/event/{t}", "name": t.split(":", 1)[-1], "kind": "variable", "has_children": False,
                              "address": {"metric": "onvif_event", "topic": t}, "data_type": "bool",
                              "info": {"type": "ONVIF event", "sample": str(state[0]).lower() if state else "—"}})
        sample = self.last if self.last and time.monotonic() - self.last_at < 120 else None
        names = {"online": "Online", "fps": "Frames per second", "bitrate_kbps": "Bitrate (kbit/s)", "resolution": "Resolution",
                 "codec": "Codec"}
        metrics = []
        for m, name in names.items():
            v = self._metric(sample, m) if sample else None
            if m == "resolution" and not v and prof and prof.width:
                v = f"{prof.width}x{prof.height}"
            metrics.append({"path": f"{path}/{m}", "name": name, "kind": "variable", "has_children": False,
                            "address": {"metric": m}, "data_type": DEFAULT_TYPE[m],
                            "info": {"type": "stream health", "sample": "" if v is None else str(v).lower() if isinstance(v, bool) else str(v)}})
        items = metrics + items
        return {"items": items}

    async def read_now(self, args: dict) -> dict:
        wanted: list[tuple[str | None, dict, str]] = []
        for t in args.get("tag_ids") or []:
            p = self.table.points.get(t) if self.table else None
            if p is None:
                raise ConnectorError("POINT_NOT_FOUND", f"no point {t}")
            wanted.append((t, p.address, p.data_type))
        for a in args.get("addresses") or []:
            wanted.append((None, a["address"], a.get("data_type") or DEFAULT_TYPE[a["address"]["metric"]]))
        stats, err = None, None
        if any(a["metric"] != "onvif_event" for _, a, _ in wanted) and self.state == "connected" \
                and self.last is not None and time.monotonic() - self.last_at < FRESH_S:
            stats = self.last                       # a stream check finished moments ago: no second RTSP session
        elif any(a["metric"] != "onvif_event" for _, a, _ in wanted):
            try:
                url = self.rtsp_url or (await self._resolve(self.config))[0]
                stats = await self._sample(self.config, url, 2)
            except ConnectorError as exc:
                err = exc
        out = []
        for tag, a, dt in wanted:
            entry: dict = {"ts": now_iso()}
            if a["metric"] == "onvif_event":
                v, ts = self.event_state.get(a.get("topic", ""), (None, None))
                entry.update(v=convert(v, dt) if v is not None else None, q=Q.GOOD if v is not None else Q.UNCERTAIN)
                if ts:
                    entry["ts"] = ts
            elif err is not None:
                entry.update(v=convert(False, dt) if a["metric"] == "online" and err.code != "AUTH_FAILED" else None,
                             q=Q.GOOD if a["metric"] == "online" and err.code != "AUTH_FAILED" else
                             Q.BAD if err.code == "AUTH_FAILED" else Q.BAD_COMM_FAILURE)
            else:
                try:
                    entry.update(v=convert(self._metric(stats, a["metric"]), dt), q=Q.GOOD)
                except TypeError:
                    entry.update(v=None, q=Q.UNCERTAIN)
            entry.update({"t": tag} if tag else {"address": a})
            out.append(entry)
        return {"values": out}

    async def diagnostics(self) -> dict:
        s = self.last
        return {**self.stats, "state": self.state, "stream_uri": strip_credentials(self.rtsp_url)[0] if self.rtsp_url else None,
                "profile": self.profile.token if self.profile else None,
                "last_check": {"fps": s.fps, "bitrate_kbps": s.bitrate_kbps, "resolution": s.resolution, "codec": s.codec,
                               "frames": s.frames, "seconds": round(s.seconds, 2)} if s else None,
                "events_known": sorted(self.event_state)}
