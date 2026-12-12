"""RTP (RFC 3550) receive statistics per stream — packets, losses from sequence numbers, interarrival jitter,
bitrate, frame rate — and the picture size from the payload without decoding: H.264 and H.265 sequence parameter
sets (single NAL, aggregation and fragmentation units), VP8 key frame headers and the VP9 scalability structure.
Opcare's own code, standard library only."""
from __future__ import annotations

import struct
import time
from collections import deque

from . import h26x


def parse_rtp(pkt: bytes) -> dict | None:
    if len(pkt) < 12 or pkt[0] >> 6 != 2:
        return None
    cc, x, pad = pkt[0] & 0x0F, pkt[0] & 0x10, pkt[0] & 0x20
    m, pt = pkt[1] >> 7, pkt[1] & 0x7F
    seq, ts, ssrc = struct.unpack(">HII", pkt[2:12])
    h = 12 + 4 * cc
    if x and len(pkt) >= h + 4:
        h += 4 + 4 * struct.unpack(">H", pkt[h + 2:h + 4])[0]
    end = len(pkt) - (pkt[-1] if pad and pkt[-1] <= len(pkt) - h else 0)
    return {"marker": m, "pt": pt, "seq": seq, "ts": ts, "ssrc": ssrc, "payload": pkt[h:end]}


def _h264_nals(p: bytes) -> list[bytes]:
    if not p:
        return []
    t = p[0] & 0x1F
    if 1 <= t <= 23:
        return [p]
    if t == 24:                                                    # STAP-A
        out, i = [], 1
        while i + 2 <= len(p):
            n = struct.unpack(">H", p[i:i + 2])[0]
            out.append(p[i + 2:i + 2 + n])
            i += 2 + n
        return out
    if t == 28 and len(p) >= 2 and p[1] & 0x80:                   # FU-A start: the NAL type is enough to find an SPS
        return [bytes([(p[0] & 0xE0) | (p[1] & 0x1F)]) + p[2:]]
    return []


def _h265_nals(p: bytes) -> list[bytes]:
    if len(p) < 2:
        return []
    t = (p[0] >> 1) & 0x3F
    if t < 48:
        return [p]
    if t == 48:                                                    # aggregation packet
        out, i = [], 2
        while i + 2 <= len(p):
            n = struct.unpack(">H", p[i:i + 2])[0]
            out.append(p[i + 2:i + 2 + n])
            i += 2 + n
        return out
    if t == 49 and len(p) >= 3 and p[2] & 0x80:                   # FU start
        ft = p[2] & 0x3F
        return [bytes([(p[0] & 0x81) | (ft << 1), p[1]]) + p[3:]]
    return []


def _vp8_size(p: bytes) -> tuple[int, int] | None:
    if not p:
        return None
    x, s, pid = p[0] & 0x80, p[0] & 0x10, p[0] & 0x07
    i = 1
    if x:
        if len(p) < 2:
            return None
        ext = p[1]
        i = 2
        if ext & 0x80:
            i += 2 if len(p) > i and p[i] & 0x80 else 1
        if ext & 0x40:
            i += 1
        if ext & 0x30:
            i += 1
    if not s or pid != 0 or len(p) < i + 10:
        return None
    f = p[i:]
    if f[0] & 1:                                                    # not a key frame
        return None
    if f[3:6] != b"\x9d\x01\x2a":
        return None
    w, h = struct.unpack("<HH", f[6:10])
    return w & 0x3FFF, h & 0x3FFF


def _vp9_size(p: bytes) -> tuple[int, int] | None:
    if not p:
        return None
    b = p[0]
    i_, p_, l_, f_, v_ = b & 0x80, b & 0x40, b & 0x20, b & 0x10, b & 0x02
    pos = 1
    if i_:
        pos += 2 if len(p) > pos and p[pos] & 0x80 else 1
    if l_:
        pos += 1 if f_ else 2
    if p_ and f_:
        while pos < len(p):
            more = p[pos] & 1
            pos += 1
            if not more:
                break
    if not v_ or pos >= len(p):
        return None
    ss = p[pos]
    n_s, y = (ss >> 5) + 1, ss & 0x10
    pos += 1
    if not y or len(p) < pos + 4 * n_s:
        return None
    sizes = [struct.unpack(">HH", p[pos + 4 * k:pos + 4 * k + 4]) for k in range(n_s)]
    return max(sizes)


class StreamStats:
    def __init__(self, kind: str, codec: str, clock: int):
        self.kind, self.codec, self.clock = kind, codec, clock
        self.packets = self.bytes = 0
        self.base_seq = self.max_seq = None
        self.cycles = 0
        self.jitter = 0.0
        self.last_transit = None
        self.frames = deque(maxlen=600)          # arrival times of frame ends (marker bit, or a new timestamp)
        self.last_ts = None
        self.width = self.height = None
        self.profile = None
        self.recent = deque(maxlen=4000)         # (time, bytes)
        self.first_at = self.last_at = None
        self.freezes = 0
        self.last_frame_at = None

    def add(self, r: dict, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        self.packets += 1
        n = len(r["payload"]) + 12
        self.bytes += n
        self.recent.append((now, n))
        self.first_at = self.first_at or now
        self.last_at = now
        seq = r["seq"]
        if self.base_seq is None:
            self.base_seq = self.max_seq = seq
        else:
            d = (seq - self.max_seq) & 0xFFFF
            if 0 < d < 3000:
                if seq < self.max_seq:
                    self.cycles += 1
                self.max_seq = seq
        transit = now * self.clock - r["ts"]
        if self.last_transit is not None:
            d = abs(transit - self.last_transit)
            if d < self.clock * 10:
                self.jitter += (d - self.jitter) / 16
        self.last_transit = transit
        if self.kind == "video":
            if r["marker"]:                                         # the last packet of a frame
                self._frame(now)
            self.last_ts = r["ts"]
            if self.width is None or self.packets % 50 == 0:
                self._size(r["payload"])

    def _frame(self, now: float) -> None:
        if self.last_frame_at is not None and now - self.last_frame_at > 0.5:
            self.freezes += 1
        self.last_frame_at = now
        self.frames.append(now)

    def _size(self, p: bytes) -> None:
        c = self.codec.upper()
        try:
            if c == "H264":
                for nal in _h264_nals(p):
                    if nal and nal[0] & 0x1F == 7:
                        sps = h26x.h264_sps(nal)
                        self.width, self.height, self.profile = sps["width"], sps["height"], sps.get("profile")
            elif c in ("H265", "HEVC"):
                for nal in _h265_nals(p):
                    if len(nal) > 2 and (nal[0] >> 1) & 0x3F == 33:
                        sps = h26x.h265_sps(nal)
                        self.width, self.height, self.profile = sps["width"], sps["height"], sps.get("profile")
            elif c == "VP8":
                s = _vp8_size(p)
                if s:
                    self.width, self.height = s
            elif c == "VP9":
                s = _vp9_size(p)
                if s:
                    self.width, self.height = s
        except (h26x.SpsError, IndexError, ValueError, struct.error):
            pass

    @property
    def expected(self) -> int:
        if self.base_seq is None:
            return 0
        return (self.cycles << 16) + self.max_seq - self.base_seq + 1

    def measure(self, window: float = 5.0) -> dict:
        now = time.monotonic()
        recent = [b for t, b in self.recent if now - t <= window]
        span = min(window, now - self.first_at) if self.first_at else window
        frames = [t for t in self.frames if now - t <= window]
        fps = None
        if self.kind == "video":
            fps = round((len(frames) - 1) / (frames[-1] - frames[0]), 2) if len(frames) >= 2 and frames[-1] > frames[0] else 0.0
        lost = max(self.expected - self.packets, 0)
        return {"codec": self.codec, "packets": self.packets, "packets_lost": lost,
                "loss_pct": round(100 * lost / self.expected, 3) if self.expected else 0.0,
                "jitter_ms": round(self.jitter / self.clock * 1000, 3), "bitrate_kbps": round(sum(recent) * 8 / max(span, 1e-3) / 1000, 1),
                "fps": fps, "width": self.width, "height": self.height, "freezes": self.freezes,
                "receiving": bool(self.last_at and now - self.last_at < 2.0)}
