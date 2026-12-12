"""A receive-only WebRTC session by WHEP (WebRTC-HTTP Egress Protocol, RFC 9725): the SDP offer is POSTed to the
endpoint, the answer comes back with the session's URL; ICE (as controlling agent, host candidates, aggressive
nomination, consent freshness), DTLS-SRTP, and SRTP reception into per-stream statistics; DELETE ends the session.
Nothing is ever sent on the media path except STUN and the DTLS handshake: no RTP, no RTCP feedback.
Opcare's own code."""
from __future__ import annotations

import asyncio
import ipaddress
import os
import secrets
import socket
import struct
import time
import urllib.parse

from opcare_connector_sdk import ConnectorError
from opcare_connector_sdk.http import request

from . import sdp as SDP
from . import stun
from .dtls import Dtls, DtlsError, SRTP_PROFILES, fingerprint, make_certificate
from .rtp import StreamStats, parse_rtp
from .srtp import Context, SrtpError


def no_connreset(s: socket.socket) -> None:
    """Windows only: WSAIoctl(SIO_UDP_CONNRESET, FALSE) — Python's socket.ioctl does not offer that control."""
    import sys
    if sys.platform != "win32":
        return
    try:
        import ctypes
        flag, returned = ctypes.c_uint32(0), ctypes.c_uint32(0)
        ctypes.windll.ws2_32.WSAIoctl(ctypes.c_size_t(s.fileno()), ctypes.c_uint32(0x9800000C), ctypes.byref(flag), 4, None, 0,
                                      ctypes.byref(returned), None, None)
    except Exception:                                              # noqa: BLE001 - best effort
        pass


def udp_socket(host: str, port: int, family: int = socket.AF_INET) -> socket.socket:
    """A bound UDP socket. On Windows an ICMP 'port unreachable' would otherwise make the socket's next receive fail
    (WSAECONNRESET) and stop asyncio's reading: that report is switched off (SIO_UDP_CONNRESET)."""
    s = socket.socket(family, socket.SOCK_DGRAM)
    no_connreset(s)
    s.bind((host, port))
    s.setblocking(False)
    return s


def _local_ip_towards(host: str) -> str:
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_loopback:
            return "127.0.0.1" if ip.version == 4 else "::1"
    except ValueError:
        pass
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((host, 9))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


class _Proto(asyncio.DatagramProtocol):
    def __init__(self, session: "WhepSession"):
        self.s = session

    def datagram_received(self, data, addr):
        self.s._on_datagram(data, addr)

    def error_received(self, exc):
        pass


class WhepSession:
    def __init__(self, url: str, *, headers: dict | None = None, ssl_context=None, timeout: float = 10.0, guard=None,
                 video: bool = True, audio: bool = True, cert=None, video_codecs: list[str] | None = None):
        self.url, self.headers, self.ssl_context, self.timeout, self.guard = url, headers or {}, ssl_context, timeout, guard
        self.video, self.audio, self.video_codecs = video, audio, video_codecs
        self.key, self.cert_der = cert or make_certificate()
        self.ufrag, self.pwd = secrets.token_hex(4), secrets.token_hex(12)
        self.tiebreaker = os.urandom(8)
        self.transport = None
        self.resource: str | None = None
        self.answer: dict | None = None
        self.remote: tuple | None = None
        self.pending: dict[bytes, tuple] = {}
        self.ice_done: asyncio.Future | None = None
        self.dtls: Dtls | None = None
        self.srtp: Context | None = None
        self.streams: dict[int, StreamStats] = {}
        self.payload_map: dict[int, tuple[str, str, int]] = {}
        self.t0 = time.perf_counter()
        self.timings: dict[str, float] = {}
        self.last_rx = time.monotonic()
        self.last_consent = time.monotonic()
        self.state = "new"
        self.closed_reason: str | None = None
        self.stats = {"stun_sent": 0, "stun_answered": 0, "rtp": 0, "rtcp": 0, "srtp_errors": 0, "dtls": 0, "foreign": 0}
        self.tasks: list[asyncio.Task] = []
        self.server: str | None = None

    def _check(self, name: str) -> None:
        if self.guard is not None:
            self.guard.check(name)

    # ---------------------------------------------------------- opening
    async def open(self) -> None:
        u = urllib.parse.urlparse(self.url)
        host = u.hostname or "127.0.0.1"
        loop = asyncio.get_running_loop()
        local_ip = _local_ip_towards(host)
        fam = socket.AF_INET6 if ":" in local_ip else socket.AF_INET
        self.transport, _ = await loop.create_datagram_endpoint(lambda: _Proto(self), sock=udp_socket(local_ip, 0, fam))
        port = self.transport.get_extra_info("sockname")[1]
        cand = f"a=candidate:1 1 udp {stun.priority()} {local_ip} {port} typ host generation 0"
        offer = SDP.build_offer(self.ufrag, self.pwd, fingerprint(self.cert_der), [cand], self.video, self.audio, self.video_codecs)
        self._check("POST_OFFER")
        try:
            r = await request("POST", self.url, {**self.headers, "content-type": "application/sdp", "accept": "application/sdp"},
                              offer.encode(), self.ssl_context, self.timeout, limit=256 * 1024)
        except ConnectorError:
            self.close_transport()
            raise
        self.server = r.headers.get("server")
        if r.status in (401, 403):
            self.close_transport()
            raise ConnectorError("AUTH_FAILED", f"the WHEP endpoint refused the session (HTTP {r.status})")
        if r.status == 404:
            self.close_transport()
            raise ConnectorError("POINT_NOT_FOUND", "the WHEP endpoint has no such stream (HTTP 404)")
        if r.status not in (200, 201):
            self.close_transport()
            raise ConnectorError("PROTOCOL_ERROR" if r.status < 500 else "DEVICE_BUSY",
                                 f"the WHEP endpoint answered HTTP {r.status} {r.reason}: {r.text()[:200]}")
        loc = r.headers.get("location")
        self.resource = urllib.parse.urljoin(self.url, loc) if loc else None
        self.timings["answer_ms"] = round((time.perf_counter() - self.t0) * 1000, 2)
        try:
            self.answer = SDP.parse(r.text())
        except SDP.SdpError as e:
            await self.close()
            raise ConnectorError("PROTOCOL_ERROR", str(e)) from None
        for m in self.answer["media"]:
            for pt, c in m["payloads"].items():
                self.payload_map[pt] = (m["kind"], c["codec"], c["clock"])
        cands = [c for c in self.answer["candidates"] if c["protocol"] == "udp" and not c["ip"].endswith(".local")
                 and (":" in c["ip"]) == (fam == socket.AF_INET6)]
        if not cands:
            cands = [{"ip": host, "port": m["port"], "priority": 1} for m in self.answer["media"][:1] if m["port"] > 9]
        if not cands:
            await self.close()
            raise ConnectorError("PROTOCOL_ERROR", "the answer has no usable ICE candidate")
        try:
            await self._ice(cands)
            self.timings["ice_ms"] = round((time.perf_counter() - self.t0) * 1000, 2)
            # we offer actpass: the answer decides (passive, the usual WHEP answer: we are the DTLS client; active: the server)
            role = "server" if (self.answer.get("setup") or "passive") == "active" else "client"
            self.dtls = Dtls(role, self._send_dtls, self.key, self.cert_der, self.answer["fingerprint"], guard=self.guard)
            self.dtls_role = role
            await self.dtls.handshake(self.timeout)
            lk, ls, rk, rs = self.dtls.srtp_keys()
            self.srtp = Context(rk, rs)
            self.timings["dtls_ms"] = round((time.perf_counter() - self.t0) * 1000, 2)
        except DtlsError as e:
            await self.close()
            raise ConnectorError(e.code, f"DTLS: {e}") from None
        except BaseException:
            await self.close()
            raise
        self.state = "connected"
        self.last_rx = self.last_consent = time.monotonic()
        self.tasks.append(asyncio.ensure_future(self._consent()))

    # ---------------------------------------------------------- ICE
    def _binding(self, addr: tuple, use_candidate: bool) -> None:
        self._check("STUN_BINDING")
        tid = stun.new_tid()
        attrs = [(stun.USERNAME, f"{self.answer['ice_ufrag']}:{self.ufrag}".encode()), (stun.PRIORITY, struct.pack(">I", stun.priority(110))),
                 (stun.ICE_CONTROLLING, self.tiebreaker)]
        if use_candidate:
            attrs.append((stun.USE_CANDIDATE, b""))
        self.pending[tid] = (addr, time.monotonic())
        self.stats["stun_sent"] += 1
        self.transport.sendto(stun.build(stun.BINDING_REQUEST, tid, attrs, self.answer["ice_pwd"].encode()), addr)

    async def _ice(self, cands: list[dict]) -> None:
        self.ice_done = asyncio.get_running_loop().create_future()
        cands = sorted(cands, key=lambda c: -c["priority"])
        end = time.monotonic() + self.timeout
        while not self.ice_done.done():
            for c in cands:
                self._binding((c["ip"], c["port"]), True)
            try:
                await asyncio.wait_for(asyncio.shield(self.ice_done), 0.2)
            except asyncio.TimeoutError:
                if time.monotonic() > end:
                    where = ", ".join(f"{c['ip']}:{c['port']}" for c in cands)
                    raise ConnectorError("CONN_TIMEOUT", f"ICE: no answer from {where}") from None
        self.remote = self.ice_done.result()

    async def _consent(self) -> None:
        while self.state == "connected":
            await asyncio.sleep(2.5)
            if self.remote:
                self._binding(self.remote, False)
            now = time.monotonic()
            if now - self.last_consent > 30:
                self.state, self.closed_reason = "failed", "ICE consent expired (no STUN answers for 30 s)"
            elif now - self.last_rx > 10:
                self.state, self.closed_reason = "failed", "nothing received for 10 s"

    def _send_dtls(self, data: bytes) -> None:
        if self.transport and self.remote:
            self.transport.sendto(data, self.remote)

    # ---------------------------------------------------------- receiving
    def _on_datagram(self, data: bytes, addr) -> None:
        if not data:
            return
        b = data[0]
        if b < 4 and stun.is_stun(data):
            self._stun(data, addr)
            return
        if self.remote is None or addr[:2] != self.remote[:2]:
            self.stats["foreign"] += 1
            return
        self.last_rx = time.monotonic()
        if 20 <= b <= 63:
            self.stats["dtls"] += 1
            if self.dtls:
                self.dtls.feed(data)
        elif 128 <= b <= 191 and self.srtp is not None and len(data) >= 12:
            pt = data[1] & 0x7F
            if 64 <= pt <= 95:                                       # RTCP (PT 192-223 with the marker bit)
                self.stats["rtcp"] += 1
                try:
                    self.srtp.unprotect_rtcp(data)
                except SrtpError:
                    self.stats["srtp_errors"] += 1
                return
            try:
                pkt = self.srtp.unprotect_rtp(data)
            except SrtpError:
                self.stats["srtp_errors"] += 1
                return
            r = parse_rtp(pkt)
            if r is None:
                return
            self.stats["rtp"] += 1
            st = self.streams.get(r["ssrc"])
            if st is None:
                kind, codec, clock = self.payload_map.get(r["pt"], ("video", f"PT {r['pt']}", 90000))
                st = self.streams[r["ssrc"]] = StreamStats(kind, codec, clock)
                if "first_media_ms" not in self.timings:
                    self.timings["first_media_ms"] = round((time.perf_counter() - self.t0) * 1000, 2)
            st.add(r)

    def _stun(self, data: bytes, addr) -> None:
        try:
            msg = stun.parse(data)
        except stun.StunError:
            return
        if msg["type"] == stun.BINDING_REQUEST:
            user = msg["attrs"].get(stun.USERNAME, b"").decode("ascii", "replace")
            if not user.startswith(self.ufrag + ":") or not stun.check_integrity(msg, self.pwd.encode()):
                return
            self._check("STUN_RESPONSE")
            self.stats["stun_answered"] += 1
            self.transport.sendto(stun.build(stun.BINDING_SUCCESS, msg["tid"], [(stun.XOR_MAPPED_ADDRESS, stun.xor_address(addr[0], addr[1], msg["tid"]))],
                                             self.pwd.encode()), addr)
            if self.remote and addr[:2] == self.remote[:2]:
                self.last_rx = time.monotonic()
        elif msg["type"] in (stun.BINDING_SUCCESS, stun.BINDING_ERROR):
            p = self.pending.pop(msg["tid"], None)
            if p is None or self.answer is None or not stun.check_integrity(msg, self.answer["ice_pwd"].encode()):
                return
            if msg["type"] == stun.BINDING_SUCCESS:
                self.last_consent = time.monotonic()
                if self.ice_done and not self.ice_done.done():
                    self.ice_done.set_result(addr)
                if len(self.pending) > 64:
                    self.pending = {k: v for k, v in self.pending.items() if time.monotonic() - v[1] < 10}

    # ---------------------------------------------------------- measuring and closing
    def measure(self, window: float = 5.0) -> dict:
        video = [s for s in self.streams.values() if s.kind == "video"]
        audio = [s for s in self.streams.values() if s.kind == "audio"]
        out = {"online": self.state == "connected", "srtp_profile": SRTP_PROFILES.get(self.dtls.srtp_profile) if self.dtls else None,
               "server": self.server, **self.timings}
        for kind, group in (("video", video), ("audio", audio)):
            if group:
                best = max(group, key=lambda s: s.packets)
                for k, v in best.measure(window).items():
                    if kind == "video" or k not in ("fps", "width", "height", "freezes"):
                        out[f"{kind}_{k}"] = v
        return out

    def close_transport(self) -> None:
        if self.transport:
            self.transport.close()
            self.transport = None

    async def close(self) -> None:
        self.state = "closed"
        for t in self.tasks:
            t.cancel()
        if self.dtls:
            self.dtls.close()
        if self.resource:
            try:
                self._check("DELETE_SESSION")
                await request("DELETE", self.resource, dict(self.headers), None, self.ssl_context, min(self.timeout, 5))
            except (ConnectorError, OSError):
                pass
            self.resource = None
        self.close_transport()
