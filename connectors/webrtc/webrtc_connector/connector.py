"""WebRTC stream connector by WHEP (spec OSS-DAQ-CON-001 section 15.58), built on opcare_connector_sdk and Opcare's own
WHEP, SDP, ICE, DTLS-SRTP and RTP code: no aiortc, libwebrtc, GStreamer or pion.

Low-latency live video is now often published by media servers (MediaMTX, Janus, Wowza, Millicast, Cloudflare Stream,
OvenMediaEngine …), camera gateways and encoders as WHEP endpoints. The connector watches such streams as a viewer:
whether a session can be opened and how fast (answer, ICE, DTLS, first media), the video codec, resolution, frame rate,
bitrate, packet loss, jitter and freezes, and the audio codec, bitrate and loss. No picture or sound is decoded.

Read-only (spec 12 rule 20): one HTTP POST of the offer and one DELETE of the session it created; on the media path only
STUN checks and answers and the DTLS handshake (and its close_notify). No RTP or RTCP is sent — not even receiver
reports, NACKs or picture loss indications.
"""
from __future__ import annotations

import asyncio
import random
import ssl as sslmod
import time

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso

from .session import WhepSession

METRICS = {
    "online": ("bool", "int", "string"), "receiving": ("bool", "int", "string"), "resolution": ("string",),
    "video_codec": ("string",), "video_width": ("int",), "video_height": ("int",), "video_fps": ("float", "int"),
    "video_bitrate_kbps": ("float", "int"), "video_packets_lost": ("int", "float"), "video_loss_pct": ("float",),
    "video_jitter_ms": ("float",), "video_freezes": ("int",), "audio_codec": ("string",), "audio_bitrate_kbps": ("float", "int"),
    "audio_packets_lost": ("int", "float"), "audio_loss_pct": ("float",), "audio_jitter_ms": ("float",),
    "connect_ms": ("float", "int"), "ice_ms": ("float", "int"), "dtls_ms": ("float", "int"), "uptime_s": ("float", "int"),
}
DEFAULT_TYPE = {m: t[0] for m, t in METRICS.items()}
NAMES = {"online": "Online", "receiving": "Receiving media", "resolution": "Resolution", "video_codec": "Video codec",
         "video_width": "Width", "video_height": "Height", "video_fps": "Frames per second", "video_bitrate_kbps": "Video bitrate (kbit/s)",
         "video_packets_lost": "Video packets lost", "video_loss_pct": "Video loss (%)", "video_jitter_ms": "Video jitter (ms)",
         "video_freezes": "Video freezes (> 0.5 s)", "audio_codec": "Audio codec", "audio_bitrate_kbps": "Audio bitrate (kbit/s)",
         "audio_packets_lost": "Audio packets lost", "audio_loss_pct": "Audio loss (%)", "audio_jitter_ms": "Audio jitter (ms)",
         "connect_ms": "Time to first media (ms)", "ice_ms": "Time to ICE connected (ms)", "dtls_ms": "Time to DTLS connected (ms)",
         "uptime_s": "Session open for (s)"}
VIDEO = {m for m in METRICS if m.startswith("video_")} | {"resolution"}
AUDIO = {m for m in METRICS if m.startswith("audio_")}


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


class Endpoint:
    def __init__(self, cfg: dict):
        self.cfg, self.id = cfg, cfg["id"]
        self.session: WhepSession | None = None
        self.state = "connecting"
        self.task: asyncio.Task | None = None
        self.last: dict | None = None
        self.last_at = 0.0
        self.opened_at = 0.0
        self.error: ConnectorError | None = None


class WebRtcConnector(Connector):
    type = "webrtc"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.endpoints: dict[str, Endpoint] = {}
        self.stats = {"sessions": 0, "failed_sessions": 0, "auth_errors": 0}

    # ---------------------------------------------------------------- configuration
    def device_of(self, address: dict) -> str:
        return address["endpoint"]

    def devices(self, config: dict) -> list[str]:
        return [e["id"] for e in config["connection"]["endpoints"]]

    async def validate(self, config: dict) -> list[str]:
        errs = []
        eps = {e["id"]: e for e in config["connection"]["endpoints"]}
        seen = {}
        for p in config["points"]:
            a = p["address"]
            e = eps.get(a["endpoint"])
            if e is None:
                errs.append(f"{p['tag_id']}: no endpoint '{a['endpoint']}' in the connection")
            elif (a["metric"] in VIDEO and e.get("video") is False) or (a["metric"] in AUDIO and e.get("audio") is False):
                errs.append(f"{p['tag_id']}: endpoint '{a['endpoint']}' does not receive {'video' if a['metric'] in VIDEO else 'audio'}")
            if p["data_type"] not in METRICS[a["metric"]]:
                errs.append(f"{p['tag_id']}: '{a['metric']}' cannot be '{p['data_type']}' (use {' or '.join(METRICS[a['metric']])})")
            key = (a["endpoint"], a["metric"], p["data_type"])
            if key in seen:
                errs.append(f"{p['tag_id']}: the same metric is already tag {seen[key]}")
            seen[key] = p["tag_id"]
        for e in eps.values():
            if e.get("video") is False and e.get("audio") is False:
                errs.append(f"connection/endpoints/{e['id']}: receive video, audio or both")
        return errs

    def _acq(self, config: dict | None = None) -> dict:
        return (config or self.config).get("acquisition") or {}

    def _blocked(self, request: str) -> None:
        if self.sink:
            self.sink.event("guard.blocked", "critical", f"Blocked WebRTC request {request}", attrs={"request": request})

    def _guard(self) -> ReadOnlyGuard:
        return ReadOnlyGuard("webrtc", ALLOW["webrtc"], on_block=self._blocked)

    def _ssl(self, config: dict):
        tls = config["connection"].get("tls") or {}
        ctx = sslmod.create_default_context()
        if tls.get("ca_cert_ref"):
            ctx.load_verify_locations(cafile=str(self.secret_path(tls["ca_cert_ref"])))
        if tls.get("insecure_skip_verify"):
            ctx.check_hostname, ctx.verify_mode = False, sslmod.CERT_NONE
        return ctx

    def _session(self, config: dict, e: dict) -> WhepSession:
        headers = {}
        if e.get("token_ref"):
            headers["authorization"] = f"Bearer {self.secret(e['token_ref'])}"
        return WhepSession(e["url"], headers=headers, ssl_context=self._ssl(config) if e["url"].startswith("https") else None,
                           timeout=config["connection"].get("timeout_ms", 10000) / 1000, guard=self._guard(),
                           video=e.get("video", True), audio=e.get("audio", True), video_codecs=e.get("video_codecs"))

    async def _open(self, config: dict, e: dict) -> WhepSession:
        s = self._session(config, e)
        await s.open()
        return s

    # ---------------------------------------------------------------- lifecycle
    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        for e in config["connection"]["endpoints"]:
            ep = self.endpoints[e["id"]] = Endpoint(e)
            ep.task = asyncio.create_task(self._run(ep))

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        if config.get("connection") != self.config.get("connection") or self._acq(config) != self._acq():
            return False
        self.config, self.table = config, table
        return True

    async def stop(self) -> None:
        tasks = [e.task for e in self.endpoints.values() if e.task]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for e in self.endpoints.values():
            if e.session:
                await e.session.close()
        self.endpoints = {}

    def _points(self, eid: str) -> list:
        return [p for p in self.table.points.values() if p.address["endpoint"] == eid]

    def _set_state(self, ep: Endpoint, state: str, exc: ConnectorError | None = None) -> None:
        if state != ep.state:
            ep.state = state
            self.sink.device_state(ep.id, state, exc)

    def _scan(self) -> float:
        return self._acq().get("default_scan_ms", 10000) / 1000

    async def _run(self, ep: Endpoint) -> None:
        delay = 2.0
        while True:
            try:
                ep.session = await self._open(self.config, ep.cfg)
                self.stats["sessions"] += 1
                ep.opened_at = time.monotonic()
                ep.error = None
                self._set_state(ep, "connected")
                self.sink.device_ok(ep.id)
                delay = 2.0
                if ep.cfg.get("monitor", "continuous") == "sample":
                    await asyncio.sleep(self._acq().get("sample_s", 5))
                    self._publish(ep)
                    await ep.session.close()
                    ep.session = None
                    await asyncio.sleep(self._scan())
                    continue
                await asyncio.sleep(min(self._scan(), 2.0))
                while ep.session.state == "connected":
                    self._publish(ep)
                    await asyncio.sleep(self._scan())
                raise ConnectorError("CONN_CLOSED", f"endpoint {ep.id}: {ep.session.closed_reason or 'session ended'}")
            except ConnectorError as exc:
                self._down(ep, exc)
            finally:
                if ep.session:
                    await ep.session.close()
                    ep.session = None
            await asyncio.sleep(delay * random.uniform(0.8, 1.2))
            delay = min(delay * 2, 60.0)

    def _down(self, ep: Endpoint, exc: ConnectorError) -> None:
        self.stats["failed_sessions"] += 1
        if exc.code == "AUTH_FAILED":
            self.stats["auth_errors"] += 1
        if ep.state == "connected":
            self.sink.event("webrtc.stream_down", "high", f"WebRTC stream {ep.id} is down: {exc}", device=ep.id,
                            attrs={"endpoint": ep.id, "reason": str(exc)})
        ep.error = exc
        self._set_state(ep, "unreachable", exc)
        for p in self._points(ep.id):
            m = p.address["metric"]
            if m in ("online", "receiving") and exc.code != "AUTH_FAILED":
                self.sink.value(p.tag_id, convert(False, p.data_type), Q.GOOD)
            else:
                self.sink.value(p.tag_id, None, Q.BAD if exc.code == "AUTH_FAILED" else Q.BAD_COMM_FAILURE,
                                flags=["AUTH"] if exc.code == "AUTH_FAILED" else [])

    def _measure(self, ep: Endpoint) -> dict:
        m = ep.session.measure(self._acq().get("stream_window_s", 5))
        m["receiving"] = bool(m.get("video_receiving") or m.get("audio_receiving"))
        m["resolution"] = f"{m['video_width']}x{m['video_height']}" if m.get("video_width") else None
        m["connect_ms"] = m.get("first_media_ms")
        m["uptime_s"] = round(time.monotonic() - ep.opened_at, 1)
        ep.last, ep.last_at = m, time.monotonic()
        return m

    def _publish(self, ep: Endpoint) -> None:
        m = self._measure(ep)
        for p in self._points(ep.id):
            k = p.address["metric"]
            v = m.get(k)
            if v is None:
                none_kind = "video" if k in VIDEO else "audio" if k in AUDIO else None
                flag = f"NO_{none_kind.upper()}" if none_kind and not any(x.startswith(none_kind) for x in m) else "UNKNOWN"
                self.sink.value(p.tag_id, None, Q.UNCERTAIN, flags=[flag])
                continue
            try:
                self.sink.value(p.tag_id, convert(v, p.data_type), Q.GOOD)
            except TypeError:
                self.sink.value(p.tag_id, None, Q.UNCERTAIN, flags=["UNKNOWN"])

    # ---------------------------------------------------------------- admin operations
    async def test_connection(self, config: dict) -> dict:
        out = []
        for e in config["connection"]["endpoints"]:
            t0 = time.monotonic()
            entry: dict = {"id": e["id"]}
            s = None
            try:
                s = await self._open(config, e)
                await asyncio.sleep(min(self._acq(config).get("sample_s", 5), 3))
                m = s.measure(3)
                info = {k: m.get(k) for k in ("server", "srtp_profile", "answer_ms", "ice_ms", "dtls_ms", "first_media_ms", "video_codec",
                                              "video_fps", "video_bitrate_kbps", "audio_codec") if m.get(k) not in (None, "")}
                if m.get("video_width"):
                    info["resolution"] = f"{m['video_width']}x{m['video_height']}"
                if not s.streams:
                    info["media"] = "none received"
                entry.update(ok=True, info=info)
            except ConnectorError as exc:
                entry.update(ok=False, error=exc.as_dict())
            finally:
                if s:
                    await s.close()
            entry["latency_ms"] = round((time.monotonic() - t0) * 1000, 1)
            out.append(entry)
        return {"devices": out}

    async def browse(self, args: dict) -> dict:
        cfg = args.get("config") or self.config
        if not cfg:
            raise ConnectorError("CFG_INVALID", "no configuration to browse")
        path = str(args.get("path") or "")
        eps = {e["id"]: e for e in cfg["connection"]["endpoints"]}
        if not path:
            return {"items": [{"path": eid, "name": f"{e.get('name') or eid} ({e['url']})", "kind": "folder", "has_children": True,
                               "info": {"state": self.endpoints[eid].state if eid in self.endpoints else "not running"}} for eid, e in eps.items()]}
        if path not in eps:
            raise ConnectorError("ADDR_INVALID", f"no endpoint '{path}'")
        run = self.endpoints.get(path)
        m = run.last if run and run.last and time.monotonic() - run.last_at < 120 else None
        if m is None and not (run and run.session):
            res = await self.test_connection({**cfg, "connection": {**cfg["connection"], "endpoints": [eps[path]]}})
            m = res["devices"][0].get("info")
        items = []
        for k, name in NAMES.items():
            if (k in VIDEO and eps[path].get("video") is False) or (k in AUDIO and eps[path].get("audio") is False):
                continue
            v = (m or {}).get(k)
            items.append({"path": f"{path}/{k}", "name": name, "kind": "variable", "has_children": False, "address": {"endpoint": path, "metric": k},
                          "data_type": DEFAULT_TYPE[k], "info": {"sample": "" if v is None else str(v).lower() if isinstance(v, bool) else str(v)}})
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
            ep = self.endpoints.get(a["endpoint"])
            entry: dict = {"ts": now_iso()}
            if ep and ep.session and ep.session.state == "connected":
                m = ep.last if ep.last and time.monotonic() - ep.last_at < 2 else self._measure(ep)
                try:
                    entry.update(v=convert(m.get(a["metric"]), dt), q=Q.GOOD)
                except TypeError:
                    entry.update(v=None, q=Q.UNCERTAIN)
            elif a["metric"] in ("online", "receiving") and not (ep and ep.error and ep.error.code == "AUTH_FAILED"):
                entry.update(v=convert(False, dt), q=Q.GOOD)
            elif ep and ep.last and time.monotonic() - ep.last_at < 30:
                try:
                    entry.update(v=convert(ep.last.get(a["metric"]), dt), q=Q.UNCERTAIN, flags=["LAST_SAMPLE"])
                except TypeError:
                    entry.update(v=None, q=Q.UNCERTAIN)
            else:
                entry.update(v=None, q=Q.BAD_COMM_FAILURE)
            entry.update({"t": tag} if tag else {"address": a})
            out.append(entry)
        return {"values": out}

    async def diagnostics(self) -> dict:
        eps = {}
        for eid, e in self.endpoints.items():
            d = {"state": e.state, "error": str(e.error) if e.error else None}
            if e.session:
                d["session"] = {**e.session.stats, "remote": f"{e.session.remote[0]}:{e.session.remote[1]}" if e.session.remote else None,
                                "streams": len(e.session.streams), "srtp": e.session.measure().get("srtp_profile")}
            if e.last:
                d["last"] = e.last
            eps[eid] = d
        return {**self.stats, "endpoints": eps}
