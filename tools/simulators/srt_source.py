"""Simulated SRT source for tests and the demo: an encoder / gateway that sends an MPEG-TS over SRT (HSv5), as listener
(the receiver calls it, the usual case for an encoder output) or as caller (it pushes to a listening receiver).

The transport stream carries a PAT, a PMT, an H.264 video stream (a real SPS / PPS for the configured picture size, then
filler slices: the stream is not meant to be watched) with PTS at the configured frame rate, and an AAC audio stream.
Options: passphrase encryption (AES-CTR, key length 16 / 24 / 32), a stream id it requires, packet loss (dropped first
transmissions, sent again when the receiver reports them in a NAK), extra delay, and stopping and restarting the stream.

Run on its own:  python tools/simulators/srt_source.py --port 9000 [--passphrase ...] [--loss 0.02]
"""
from __future__ import annotations

import argparse
import asyncio
import os
import pathlib
import random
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
for p in (HERE, HERE.parents[1] / "connectors" / "srt", HERE.parents[1] / "connectors" / "sdk-python"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from onvif_camera import H264_PPS, h264_sps  # noqa: E402
from srt_connector import srt as S  # noqa: E402

TS_PER_PACKET = 7
VIDEO_PID, AUDIO_PID, PMT_PID = 256, 257, 4096


def crc32_mpeg(data: bytes) -> int:
    crc = 0xFFFFFFFF
    for b in data:
        crc ^= b << 24
        for _ in range(8):
            crc = (crc << 1) ^ 0x04C11DB7 if crc & 0x80000000 else crc << 1
            crc &= 0xFFFFFFFF
    return crc


class TsMux:
    """A minimal MPEG-TS multiplexer: PAT / PMT every 100 ms, PES for video and audio, continuity counters."""

    def __init__(self, width: int, height: int, fps: float, kbps: int, audio: bool = True, h265: bool = False):
        self.width, self.height, self.fps, self.kbps, self.audio = width, height, fps, kbps, audio
        self.cc: dict[int, int] = {}
        self.frame = 0
        self.sps = h264_sps(width, height)
        self.cc_glitch = False

    def _packets(self, pid: int, payload: bytes, pusi: bool, pcr: int | None = None) -> list[bytes]:
        out = []
        first = True
        while payload or first:
            cc = self.cc.get(pid, 15)
            cc = (cc + 1) % 16
            if self.cc_glitch and pid == VIDEO_PID:
                cc = (cc + 3) % 16                            # a continuity error, as after a lost TS packet
                self.cc_glitch = False
            self.cc[pid] = cc
            hdr = bytes([0x47, (0x40 if pusi and first else 0) | (pid >> 8), pid & 0xFF])
            af = b""
            if pcr is not None and first:
                base = pcr
                af = bytes([7, 0x10]) + struct.pack(">IH", (base >> 1) & 0xFFFFFFFF, ((base & 1) << 15) | 0x7E00)
            room = 184 - len(af)
            chunk = payload[:room]
            payload = payload[room:]
            if len(chunk) < room:                             # stuffing in the adaptation field
                need = room - len(chunk)
                if af:
                    af = bytes([af[0] + need]) + af[1:] + b"\xff" * need
                elif need == 1:
                    af = b"\x00"
                else:
                    af = bytes([need - 1, 0x00]) + b"\xff" * (need - 2)
            out.append(hdr + bytes([(0x30 if af else 0x10) | cc]) + af + chunk)
            first = False
        return out

    def _section(self, pid: int, tid: int, ext: int, body: bytes) -> list[bytes]:
        sec = bytes([tid]) + struct.pack(">H", 0xB000 | (len(body) + 9)) + struct.pack(">H", ext) + b"\xc1\x00\x00" + body
        sec += struct.pack(">I", crc32_mpeg(sec))
        return self._packets(pid, b"\x00" + sec, True)

    def psi(self) -> list[bytes]:
        pat = self._section(0, 0x00, 1, struct.pack(">HH", 1, 0xE000 | PMT_PID))
        es = bytes([0x1B]) + struct.pack(">HH", 0xE000 | VIDEO_PID, 0xF000)
        if self.audio:
            es += bytes([0x0F]) + struct.pack(">HH", 0xE000 | AUDIO_PID, 0xF000)
        pmt = self._section(PMT_PID, 0x02, 1, struct.pack(">HH", 0xE000 | VIDEO_PID, 0xF000) + es)
        return pat + pmt

    @staticmethod
    def _pts(v: int, marker: int = 0x21) -> bytes:
        return bytes([marker | ((v >> 29) & 0x0E), (v >> 22) & 0xFF, ((v >> 14) & 0xFE) | 1, (v >> 7) & 0xFF, ((v << 1) & 0xFE) | 1])

    def _pes(self, sid: int, pts: int, es: bytes) -> bytes:
        return b"\x00\x00\x01" + bytes([sid]) + struct.pack(">H", 0 if sid == 0xE0 else len(es) + 8) + b"\x80\x80\x05" + self._pts(pts) + es

    def next_frame(self) -> list[bytes]:
        """The TS packets of one video frame (with PSI every few frames and the audio of that frame time)."""
        n = self.frame
        self.frame += 1
        pts = 90000 + int(n * 90000 / self.fps)
        out = self.psi() if n % max(1, int(self.fps / 10)) == 0 else []
        size = max(200, int(self.kbps * 1000 / 8 / self.fps) - (300 if self.audio else 0))
        idr = n % int(self.fps) == 0
        es = b"\x00\x00\x00\x01\x09\xf0"                       # access unit delimiter
        if idr:
            es += b"\x00\x00\x00\x01" + self.sps + b"\x00\x00\x00\x01" + H264_PPS
        nal = bytes([0x65 if idr else 0x41]) + bytes(random.getrandbits(8) | 1 for _ in range(min(size, 64))) + b"\x55" * max(0, size - 64)
        es += b"\x00\x00\x00\x01" + nal
        out += self._packets(VIDEO_PID, self._pes(0xE0, pts, es), True, pcr=pts * 300 // 300)
        if self.audio:
            adts = bytes([0xFF, 0xF1, 0x50, 0x80, 0x02, 0x1F, 0xFC]) + b"\x21\x00\x49\x90\x02\x19\x00\x23\x80"
            alen = len(adts)
            adts = adts[:3] + bytes([(adts[3] & 0xFC) | ((alen >> 11) & 3), (alen >> 3) & 0xFF, ((alen & 7) << 5) | 0x1F]) + adts[6:]
            out += self._packets(AUDIO_PID, self._pes(0xC0, pts, adts), True)
        return out


class SrtSource(asyncio.DatagramProtocol):
    def __init__(self, host: str = "127.0.0.1", port: int = 0, *, mode: str = "listener", peer: tuple | None = None,
                 passphrase: str | None = None, key_length: int = 16, stream_id: str | None = None, require_stream_id: str | None = None,
                 width: int = 1920, height: int = 1080, fps: float = 25.0, kbps: int = 3000, audio: bool = True,
                 loss: float = 0.0, latency_ms: int = 120, version: int = 0x010503):
        self.host, self.port, self.mode, self.peer_addr = host, port, mode, peer
        self.passphrase, self.key_length, self.stream_id, self.require_stream_id = passphrase, key_length, stream_id, require_stream_id
        self.mux_args = (width, height, fps, kbps, audio)
        self.fps, self.loss, self.latency_ms, self.version = fps, loss, latency_ms, version
        self.transport = None
        self.my_id = random.getrandbits(30) | 1
        self.t0 = time.monotonic()
        self.cookie = random.getrandbits(32)
        self.peer: tuple | None = None
        self.peer_id = 0
        self.seq = 0
        self.sent: dict[int, bytes] = {}
        self.sek: bytes | None = None
        self.salt: bytes | None = None
        self.task: asyncio.Task | None = None
        self.running = True                    # False: the encoder stops sending (the receiver sees the stream go down)
        self.log: list[str] = []               # control packet types received ("ACK", "NAK", ...): the read-only check
        self.received_data = 0                 # data packets received from the receiver: must stay 0
        self.stats = {"sent": 0, "dropped": 0, "retransmitted": 0, "acks": 0, "naks": 0, "connections": 0, "rejected": 0}
        self.hs_future: asyncio.Future | None = None
        self.peer_stream_id: str | None = None

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> "SrtSource":
        loop = asyncio.get_running_loop()
        self.transport, _ = await loop.create_datagram_endpoint(lambda: self, sock=udp_socket(self.host, self.port))
        self.port = self.transport.get_extra_info("sockname")[1]
        if self.mode == "caller":
            self.task = asyncio.create_task(self._caller())
        return self

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        if self.peer:
            self._ctl(S.SHUTDOWN, 0, b"\x00\x00\x00\x00")
        if self.transport:
            self.transport.close()

    def hang_up(self) -> None:
        """The encoder closes the connection (SHUTDOWN) and stops: a listener waits for the next caller."""
        if self.task:
            self.task.cancel()
            self.task = None
        if self.peer:
            self._ctl(S.SHUTDOWN, 0, b"\x00\x00\x00\x00")
        self.peer = None

    def _ts(self) -> int:
        return int((time.monotonic() - self.t0) * 1e6) & 0xFFFFFFFF

    def _ctl(self, t: int, info: int, cif: bytes = b"") -> None:
        if self.transport and self.peer:
            self.transport.sendto(S.control(t, info, self._ts(), self.peer_id, cif), self.peer)

    # ------------------------------------------------------------------ receiving
    def datagram_received(self, data: bytes, addr) -> None:
        try:
            p = S.parse(data)
        except S.SrtError:
            return
        if not p["control"]:
            self.received_data += 1
            return
        t = p["type"]
        self.log.append({0: "HANDSHAKE", 1: "KEEPALIVE", 2: "ACK", 3: "NAK", 5: "SHUTDOWN", 6: "ACKACK"}.get(t, f"type {t}"))
        if t == S.HS:
            h = S.Handshake.decode(p["cif"])
            if self.mode == "caller":
                if self.hs_future and not self.hs_future.done():
                    self.hs_future.set_result(h)
            else:
                self._listener_hs(h, addr)
        elif addr != self.peer:
            return
        elif t == S.ACK:
            self.stats["acks"] += 1
            self._ctl(S.ACKACK, p["info"])
            if len(p["cif"]) >= 4:
                upto = struct.unpack(">I", p["cif"][:4])[0]
                for s in [s for s in self.sent if (upto - s) & 0x7FFFFFFF < 0x40000000 and s != upto]:
                    del self.sent[s]
        elif t == S.NAK:
            self.stats["naks"] += 1
            self._retransmit(p["cif"])
        elif t == S.SHUTDOWN:
            if self.task:
                self.task.cancel()
                self.task = None
            self.peer = None
        elif t == S.KEEPALIVE:
            pass

    def _retransmit(self, cif: bytes) -> None:
        i = 0
        seqs = []
        while i + 4 <= len(cif):
            a = struct.unpack(">I", cif[i:i + 4])[0]
            if a & 0x80000000 and i + 8 <= len(cif):
                b = struct.unpack(">I", cif[i + 4:i + 8])[0]
                seqs += list(range(a & 0x7FFFFFFF, b + 1))
                i += 8
            else:
                seqs.append(a)
                i += 4
        for s in seqs[:1000]:
            payload = self.sent.get(s)
            if payload is not None:
                self._data(s, payload, rexmit=True)
                self.stats["retransmitted"] += 1

    # ------------------------------------------------------------------ handshake as listener
    def _listener_hs(self, h: S.Handshake, addr) -> None:
        if h.hstype == S.HS_INDUCTION:
            r = S.Handshake(5, 0, S.SRT_MAGIC, h.isn, 1500, 8192, S.HS_INDUCTION, self.my_id, self.cookie, S.ip_field(addr[0]))
            self.transport.sendto(S.control(S.HS, 0, self._ts(), h.socket_id, r.encode()), addr)
            return
        if h.hstype != S.HS_CONCLUSION or h.cookie != self.cookie:
            return
        if self.peer == addr and self.task:                     # a repeated conclusion: answer again
            self.transport.sendto(S.control(S.HS, 0, self._ts(), h.socket_id, self.last_conclusion), addr)
            return
        reject, ext, sid = None, [], None
        km = None
        for t, body in h.ext:
            if t == S.EXT_KMREQ:
                km = body
            elif t == S.EXT_SID:
                sid = S.sid_decode(body)
        rcv_lat = self.latency_ms
        for t, body in h.ext:
            if t == S.EXT_HSREQ and len(body) >= 12:
                rcv_lat = max(self.latency_ms, struct.unpack(">IIHH", body[:12])[2])
        ext.append((S.EXT_HSRSP, struct.pack(">IIHH", self.version, S.SRT_FLAGS, rcv_lat, rcv_lat)))
        if self.passphrase:
            if km is None:
                reject = 11
            else:
                try:
                    _, self.salt, self.sek = S.km_parse(km, self.passphrase)
                    ext.append((S.EXT_KMRSP, km))
                except S.SrtError:
                    reject = 10
        elif km is not None:
            ext.append((S.EXT_KMRSP, struct.pack(">I", 3)))       # no secret here: libsrt would refuse an enforced encryption
            reject = 11
        if self.require_stream_id is not None and sid != self.require_stream_id:
            reject = reject or 2                                  # "peer": the access control refuses this stream id
        self.peer_stream_id = sid
        r = S.Handshake(5, h.encryption, S.FLAG_HSREQ | (S.FLAG_KMREQ if km is not None else 0), h.isn, 1500, 8192, 1000 + reject if reject else S.HS_CONCLUSION, self.my_id, 0,
                        S.ip_field(addr[0]), ext)
        self.transport.sendto(S.control(S.HS, 0, self._ts(), h.socket_id, r.encode()), addr)
        if reject:
            self.stats["rejected"] += 1
            return
        self.last_conclusion = r.encode()
        self.peer, self.peer_id, self.seq = addr, h.socket_id, h.isn
        self.sent.clear()
        self.stats["connections"] += 1
        if self.task:
            self.task.cancel()
        self.task = asyncio.create_task(self._send_loop())

    # ------------------------------------------------------------------ handshake as caller
    async def _caller(self) -> None:
        while True:
            try:
                await self._call_once()
                await self._send_loop()
            except (asyncio.TimeoutError, S.SrtError):
                pass
            self.peer = None
            await asyncio.sleep(1)

    async def _hs(self, h: S.Handshake) -> S.Handshake:
        self.hs_future = asyncio.get_running_loop().create_future()
        for _ in range(20):
            self.transport.sendto(S.control(S.HS, 0, self._ts(), 0, h.encode()), self.peer_addr)
            try:
                return await asyncio.wait_for(asyncio.shield(self.hs_future), 0.25)
            except asyncio.TimeoutError:
                continue
        raise asyncio.TimeoutError()

    async def _call_once(self) -> None:
        isn = random.getrandbits(31)
        r = await self._hs(S.Handshake(4, 0, 2, isn, 1500, 8192, S.HS_INDUCTION, self.my_id, 0, S.ip_field(self.peer_addr[0])))
        ext = [(S.EXT_HSREQ, struct.pack(">IIHH", self.version, S.SRT_FLAGS, self.latency_ms, self.latency_ms))]
        flags = S.FLAG_HSREQ
        if self.passphrase:
            self.sek, self.salt = os.urandom(self.key_length), os.urandom(16)
            ext.append((S.EXT_KMREQ, S.km_message(self.sek, self.salt, self.passphrase)))
            flags |= S.FLAG_KMREQ
        if self.stream_id:
            ext.append((S.EXT_SID, S.sid_encode(self.stream_id)))
            flags |= S.FLAG_CONFIG
        r = await self._hs(S.Handshake(5, S.KEYLEN_CODE[self.key_length] if self.passphrase else 0, flags, isn, 1500, 8192,
                                       S.HS_CONCLUSION, self.my_id, r.cookie, S.ip_field(self.peer_addr[0]), ext))
        if r.hstype != S.HS_CONCLUSION:
            self.stats["rejected"] += 1
            raise S.SrtError("CONN_REFUSED", f"rejected {r.hstype}")
        self.peer, self.peer_id, self.seq = self.peer_addr, r.socket_id, isn
        self.stats["connections"] += 1

    # ------------------------------------------------------------------ sending
    def _data(self, seq: int, payload: bytes, rexmit: bool = False) -> None:
        kk = 1 if self.sek else 0
        body = S.ctr(self.sek, self.salt, seq, payload) if self.sek else payload
        w1 = (3 << 30) | (kk << 27) | ((1 if rexmit else 0) << 26) | (seq & 0x03FFFFFF or 1)
        if self.transport and self.peer:
            self.transport.sendto(struct.pack(">IIII", seq & 0x7FFFFFFF, w1, self._ts(), self.peer_id) + body, self.peer)

    async def _send_loop(self) -> None:
        mux = TsMux(*self.mux_args)
        start = time.monotonic()
        pending: list[bytes] = []
        while self.peer:
            if not self.running:
                await asyncio.sleep(0.05)
                continue
            pending += mux.next_frame()
            while len(pending) >= TS_PER_PACKET:
                payload = b"".join(pending[:TS_PER_PACKET])
                del pending[:TS_PER_PACKET]
                seq = self.seq
                self.seq = (self.seq + 1) & 0x7FFFFFFF
                self.sent[seq] = payload
                if len(self.sent) > 20000:
                    for k in list(self.sent)[:5000]:
                        del self.sent[k]
                self.stats["sent"] += 1
                if self.loss and random.random() < self.loss:
                    self.stats["dropped"] += 1                  # "lost" on the way: sent again after the receiver's NAK
                    continue
                self._data(seq, payload)
            delay = start + mux.frame / self.fps - time.monotonic()
            await asyncio.sleep(max(0.0, delay))


async def _main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9000)
    ap.add_argument("--caller", help="push to this host:port instead of listening")
    ap.add_argument("--passphrase")
    ap.add_argument("--key-length", type=int, default=16)
    ap.add_argument("--stream-id")
    ap.add_argument("--size", default="1920x1080")
    ap.add_argument("--fps", type=float, default=25.0)
    ap.add_argument("--kbps", type=int, default=3000)
    ap.add_argument("--loss", type=float, default=0.0)
    a = ap.parse_args()
    w, h = (int(x) for x in a.size.split("x"))
    peer = None
    if a.caller:
        ph, _, pp = a.caller.rpartition(":")
        peer = (ph, int(pp))
    src = await SrtSource(a.host, 0 if a.caller else a.port, mode="caller" if a.caller else "listener", peer=peer, passphrase=a.passphrase,
                          key_length=a.key_length, stream_id=a.stream_id, width=w, height=h, fps=a.fps, kbps=a.kbps, loss=a.loss).start()
    print(f"SRT source {'calling ' + a.caller if a.caller else f'listening on {a.host}:{src.port}'} ({w}x{h} {a.fps} fps)", flush=True)
    try:
        while True:
            await asyncio.sleep(3600)
    finally:
        await src.stop()


if __name__ == "__main__":
    try:
        asyncio.run(_main())
    except KeyboardInterrupt:
        pass
