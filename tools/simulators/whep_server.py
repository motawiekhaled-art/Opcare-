"""Simulated WHEP endpoint for tests and the demo: a media server that plays out a live stream to WebRTC viewers.

POST /whep/<stream> with an SDP offer -> 201 with the answer (ICE-lite, DTLS server with a=setup:passive, or client with a=setup:active) and a Location;
DELETE that location ends the session. Each session gets its own UDP port and receives H.264 (SPS / PPS / IDR in a
STAP-A, slices in FU-A, at the configured size and frame rate) and Opus-like audio over SRTP. Options: bearer token,
packet loss, stopping the stream, unknown streams (404). Every HTTP request and every non-STUN, non-DTLS datagram a
viewer sends is recorded, so a test can prove the connector only watched.

Run on its own:  python tools/simulators/whep_server.py --port 8889
"""
from __future__ import annotations

import argparse
import asyncio
import os
import pathlib
import random
import secrets
import socket
import struct
import sys
import time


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

HERE = pathlib.Path(__file__).resolve().parent
for p in (HERE, HERE.parents[1] / "connectors" / "webrtc", HERE.parents[1] / "connectors" / "sdk-python"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from onvif_camera import H264_PPS, h264_sps  # noqa: E402
from webrtc_connector import sdp as SDP  # noqa: E402
from webrtc_connector import stun  # noqa: E402
from webrtc_connector.dtls import Dtls, fingerprint, make_certificate  # noqa: E402
from webrtc_connector.srtp import Context  # noqa: E402


class Viewer(asyncio.DatagramProtocol):
    def __init__(self, server: "WhepServer", stream: dict, offer: dict):
        self.server, self.stream, self.offer = server, stream, offer
        self.ufrag, self.pwd = secrets.token_hex(3), secrets.token_hex(12)
        self.transport = None
        self.peer = None
        self.dtls: Dtls | None = None
        self.srtp: Context | None = None
        self.task: asyncio.Task | None = None
        self.id = secrets.token_hex(6)
        self.role = server.dtls_role
        self.vssrc, self.assrc = random.getrandbits(32), random.getrandbits(32)
        self.vseq, self.aseq = random.getrandbits(16), random.getrandbits(16)
        self.received_media = 0                       # RTP / RTCP from the viewer: must stay 0
        self.stun_requests = 0
        video = next((m for m in offer["media"] if m["kind"] == "video"), None)
        self.vpt = next((pt for pt, c in (video or {"payloads": {}})["payloads"].items() if c["codec"].upper() == "H264"), None)
        audio = next((m for m in offer["media"] if m["kind"] == "audio"), None)
        self.apt = next((pt for pt, c in (audio or {"payloads": {}})["payloads"].items() if c["codec"].lower() == "opus"), None)

    async def open(self) -> int:
        loop = asyncio.get_running_loop()
        self.transport, _ = await loop.create_datagram_endpoint(lambda: self, sock=udp_socket(self.server.host, 0))
        return self.transport.get_extra_info("sockname")[1]

    def answer(self, port: int) -> str:
        sid = random.getrandbits(40)
        lines = ["v=0", f"o=- {sid} 2 IN IP4 {self.server.host}", "s=-", "t=0 0", "a=ice-lite"]
        mids = [m["mid"] for m in self.offer["media"]]
        lines.append(f"a=group:BUNDLE {' '.join(mids)}")
        first = True
        for m in self.offer["media"]:
            pt = self.vpt if m["kind"] == "video" else self.apt
            if pt is None:
                lines += [f"m={m['kind']} 0 UDP/TLS/RTP/SAVPF 0", f"a=mid:{m['mid']}", "a=inactive"]
                continue
            c = m["payloads"][pt]
            lines += [f"m={m['kind']} {port} UDP/TLS/RTP/SAVPF {pt}", f"c=IN IP4 {self.server.host}", f"a=mid:{m['mid']}", "a=sendonly",
                      "a=rtcp-mux", f"a=ice-ufrag:{self.ufrag}", f"a=ice-pwd:{self.pwd}",
                      f"a=fingerprint:sha-256 {fingerprint(self.server.cert_der)}", f"a=setup:{'active' if self.role == 'client' else 'passive'}",
                      f"a=rtpmap:{pt} {c['codec']}/{c['clock']}" + (f"/{c['channels']}" if c["channels"] else "")]
            if c["fmtp"]:
                lines.append(f"a=fmtp:{pt} {c['fmtp']}")
            lines.append(f"a=ssrc:{self.vssrc if m['kind'] == 'video' else self.assrc} cname:opcare-sim")
            if first:
                lines += [f"a=candidate:1 1 udp 2130706431 {self.server.host} {port} typ host", "a=end-of-candidates"]
                first = False
        return "\r\n".join(lines) + "\r\n"

    def datagram_received(self, data: bytes, addr) -> None:
        if stun.is_stun(data):
            try:
                msg = stun.parse(data)
            except stun.StunError:
                return
            user = msg["attrs"].get(stun.USERNAME, b"").decode("ascii", "replace")
            if msg["type"] != stun.BINDING_REQUEST or not user.startswith(self.ufrag + ":") or not stun.check_integrity(msg, self.pwd.encode()):
                return
            self.stun_requests += 1
            self.peer = addr
            self.transport.sendto(stun.build(stun.BINDING_SUCCESS, msg["tid"], [(stun.XOR_MAPPED_ADDRESS, stun.xor_address(addr[0], addr[1], msg["tid"]))],
                                             self.pwd.encode()), addr)
            if self.dtls is None:
                self.dtls = Dtls(self.role, lambda d: self.transport.sendto(d, self.peer), self.server.key, self.server.cert_der,
                                 self.offer["fingerprint"])
                self.dtls.done.add_done_callback(self._dtls_done)
                if self.role == "client":
                    self.dtls.start()
            return
        if 20 <= data[0] <= 63 and self.dtls is not None:
            self.dtls.feed(data)
        elif 128 <= data[0] <= 191:
            self.received_media += 1

    def _dtls_done(self, fut) -> None:
        if fut.cancelled() or fut.exception():
            return
        lk, ls, _, _ = self.dtls.srtp_keys()
        self.srtp = Context(lk, ls)
        self.task = asyncio.ensure_future(self._play())

    async def _play(self) -> None:
        s = self.stream
        start = time.monotonic()
        n = 0
        sps = h264_sps(s["width"], s["height"])
        while True:
            if not s["live"]:
                await asyncio.sleep(0.1)
                start, n = time.monotonic(), 0
                continue
            ts = int((time.monotonic() - self.server.t0) * 90000) & 0xFFFFFFFF
            if self.vpt is not None:
                idr = n % int(s["fps"]) == 0
                size = max(200, int(s["kbps"] * 1000 / 8 / s["fps"]))
                nal = bytes([0x65 if idr else 0x41]) + os.urandom(16) + b"\x5a" * (size - 17)
                pkts = []
                if idr:
                    stap = b"\x18" + struct.pack(">H", len(sps)) + sps + struct.pack(">H", len(H264_PPS)) + H264_PPS
                    pkts.append(stap)
                chunk = 1100
                if len(nal) <= chunk:
                    pkts.append(nal)
                else:
                    hdr, body = nal[0], nal[1:]
                    for k in range(0, len(body), chunk):
                        part = body[k:k + chunk]
                        fu_h = (0x80 if k == 0 else 0) | (0x40 if k + chunk >= len(body) else 0) | (hdr & 0x1F)
                        pkts.append(bytes([(hdr & 0xE0) | 28, fu_h]) + part)
                for i, pl in enumerate(pkts):
                    self._rtp(self.vpt, self.vssrc, "vseq", ts, pl, marker=i == len(pkts) - 1)
            if self.apt is not None:
                for _ in range(2):
                    self._rtp(self.apt, self.assrc, "aseq", int((time.monotonic() - self.server.t0) * 48000) & 0xFFFFFFFF, b"\xfc" + os.urandom(60))
            n += 1
            await asyncio.sleep(max(0.0, start + n / s["fps"] - time.monotonic()))

    def _rtp(self, pt: int, ssrc: int, seq_attr: str, ts: int, payload: bytes, marker: bool = True) -> None:
        seq = getattr(self, seq_attr)
        setattr(self, seq_attr, (seq + 1) & 0xFFFF)
        if self.stream["loss"] and random.random() < self.stream["loss"]:
            return
        pkt = struct.pack(">BBHII", 0x80, (0x80 if marker else 0) | pt, seq, ts, ssrc) + payload
        if self.transport and self.peer:
            self.transport.sendto(self.srtp.protect_rtp(pkt), self.peer)

    def close(self) -> None:
        if self.task:
            self.task.cancel()
        if self.transport:
            self.transport.close()


class WhepServer:
    def __init__(self, host: str = "127.0.0.1", port: int = 0, token: str | None = None):
        self.host, self.port, self.token = host, port, token
        self.key, self.cert_der = make_certificate("opcare-sim-media-server")
        self.streams: dict[str, dict] = {}
        self.viewers: dict[str, Viewer] = {}
        self.requests: list[tuple[str, str]] = []
        self.dtls_role = "server"                     # "client": answer a=setup:active and start the DTLS handshake
        self.server = None
        self.t0 = time.monotonic()

    def add_stream(self, name: str, width: int = 1280, height: int = 720, fps: float = 25.0, kbps: int = 1500, loss: float = 0.0) -> dict:
        s = self.streams[name] = {"width": width, "height": height, "fps": fps, "kbps": kbps, "loss": loss, "live": True}
        return s

    async def start(self) -> "WhepServer":
        self.server = await asyncio.start_server(self._http, self.host, self.port)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def stop(self) -> None:
        for v in self.viewers.values():
            v.close()
        if self.server:
            self.server.close()
            await self.server.wait_closed()

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    async def _http(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        try:
            head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 10)
            lines = head.decode("latin-1").split("\r\n")
            method, path, _ = lines[0].split(" ", 2)
            hdr = {ln.split(":", 1)[0].strip().lower(): ln.split(":", 1)[1].strip() for ln in lines[1:] if ":" in ln}
            body = await r.readexactly(int(hdr.get("content-length", "0") or 0))
            self.requests.append((method, path))
            status, headers, out = await self._route(method, path, hdr, body)
            hs = "".join(f"{k}: {v}\r\n" for k, v in headers.items())
            w.write(f"HTTP/1.1 {status}\r\n{hs}Content-Length: {len(out)}\r\nServer: opcare-whep-sim\r\nConnection: close\r\n\r\n".encode() + out)
            await w.drain()
        except (asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionError, ValueError):
            pass
        finally:
            w.close()

    async def _route(self, method: str, path: str, hdr: dict, body: bytes):
        if self.token and hdr.get("authorization") != f"Bearer {self.token}":
            return "401 Unauthorized", {"WWW-Authenticate": "Bearer"}, b""
        parts = path.strip("/").split("/")
        if method == "POST" and len(parts) == 2 and parts[0] == "whep":
            stream = self.streams.get(parts[1])
            if stream is None:
                return "404 Not Found", {}, b"no such stream"
            if hdr.get("content-type", "").split(";")[0] != "application/sdp":
                return "415 Unsupported Media Type", {}, b""
            try:
                offer = SDP.parse(body.decode())
            except SDP.SdpError as e:
                return "400 Bad Request", {}, str(e).encode()
            v = Viewer(self, stream, offer)
            port = await v.open()
            self.viewers[v.id] = v
            return "201 Created", {"Content-Type": "application/sdp", "Location": f"/whep/{parts[1]}/session/{v.id}",
                                   "ETag": f'"{v.id}"'}, v.answer(port).encode()
        if method == "DELETE" and len(parts) == 4 and parts[2] == "session":
            v = self.viewers.pop(parts[3], None)
            if v is None:
                return "404 Not Found", {}, b""
            v.close()
            return "200 OK", {}, b""
        if method == "OPTIONS":
            return "204 No Content", {"Accept-Post": "application/sdp"}, b""
        return "405 Method Not Allowed", {}, b""


async def _main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8889)
    ap.add_argument("--stream", default="cam1")
    ap.add_argument("--size", default="1280x720")
    ap.add_argument("--fps", type=float, default=25.0)
    a = ap.parse_args()
    w, h = (int(x) for x in a.size.split("x"))
    srv = await WhepServer(a.host, a.port).start()
    srv.add_stream(a.stream, w, h, a.fps)
    print(f"WHEP endpoint {srv.url}/whep/{a.stream}", flush=True)
    try:
        while True:
            await asyncio.sleep(3600)
    finally:
        await srv.stop()


if __name__ == "__main__":
    try:
        asyncio.run(_main())
    except KeyboardInterrupt:
        pass
