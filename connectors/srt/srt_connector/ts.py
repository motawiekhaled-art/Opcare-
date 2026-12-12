"""MPEG-2 transport stream analysis (ISO/IEC 13818-1): PAT, PMT, stream types, continuity errors, PCR, and video
parameters (H.264 / H.265 SPS from the PES payload) and frame rate from PTS. Opcare's own code; no decoding."""
from __future__ import annotations

from dataclasses import dataclass, field

from . import h26x

STREAM_TYPES = {0x01: "MPEG-1 video", 0x02: "MPEG-2 video", 0x03: "MPEG-1 audio", 0x04: "MPEG-2 audio", 0x0F: "AAC", 0x11: "AAC (LATM)",
                0x15: "metadata", 0x1B: "H.264", 0x24: "H.265", 0x06: "private (PES)", 0x81: "AC-3", 0x87: "E-AC-3", 0x86: "SCTE-35",
                0x33: "VVC", 0x42: "AVS2"}
VIDEO = {0x01, 0x02, 0x1B, 0x24, 0x33}
AUDIO = {0x03, 0x04, 0x0F, 0x11, 0x81, 0x87}


@dataclass
class Pid:
    pid: int
    stream_type: int | None = None
    cc: int | None = None
    packets: int = 0
    pes: bytearray = field(default_factory=bytearray)
    pts: list = field(default_factory=list)


class TsAnalyzer:
    def __init__(self):
        self.pids: dict[int, Pid] = {}
        self.pmt_pids: set[int] = set()
        self.programs: dict[int, int] = {}      # program number -> PMT PID
        self.packets = 0
        self.sync_errors = 0
        self.cc_errors = 0
        self.scrambled = 0
        self.video: dict = {}
        self.buf = b""

    def feed(self, data: bytes) -> None:
        data = self.buf + data
        i = 0
        while i + 188 <= len(data):
            if data[i] != 0x47:
                self.sync_errors += 1
                j = data.find(b"\x47", i + 1)
                if j < 0:
                    i = len(data)
                    break
                i = j
                continue
            self._packet(data[i:i + 188])
            i += 188
        self.buf = data[i:] if len(data) - i < 188 else b""

    def _packet(self, p: bytes) -> None:
        self.packets += 1
        pusi = bool(p[1] & 0x40)
        pid = ((p[1] & 0x1F) << 8) | p[2]
        scr, afc, cc = p[3] >> 6, (p[3] >> 4) & 3, p[3] & 0x0F
        st = self.pids.setdefault(pid, Pid(pid))
        st.packets += 1
        if pid == 0x1FFF:
            return
        if afc & 1 and st.cc is not None and cc != (st.cc + 1) % 16 and cc != st.cc:
            self.cc_errors += 1
        if afc & 1:
            st.cc = cc
        if scr:
            self.scrambled += 1
            return
        off = 4
        if afc & 2:
            off += 1 + p[4]
        if not afc & 1 or off >= 188:
            return
        payload = p[off:]
        if pid == 0 or pid in self.pmt_pids:
            if pusi:
                payload = payload[1 + payload[0]:]
            self._section(pid, payload)
        elif st.stream_type in VIDEO:
            if pusi:
                self._pes(st)
                st.pes = bytearray(payload)
            elif st.pes and len(st.pes) < 512 * 1024:
                st.pes += payload

    def _section(self, pid: int, s: bytes) -> None:
        if len(s) < 8:
            return
        tid, length = s[0], ((s[1] & 0x0F) << 8) | s[2]
        body = s[8:3 + length - 4]
        if pid == 0 and tid == 0x00:
            for k in range(0, len(body) - 3, 4):
                prog, ppid = (body[k] << 8) | body[k + 1], ((body[k + 2] & 0x1F) << 8) | body[k + 3]
                if prog:
                    self.programs[prog] = ppid
                    self.pmt_pids.add(ppid)
        elif tid == 0x02 and len(body) >= 4:
            info_len = ((body[2] & 0x0F) << 8) | body[3]
            k = 4 + info_len
            while k + 5 <= len(body):
                stype, epid, es_len = body[k], ((body[k + 1] & 0x1F) << 8) | body[k + 2], ((body[k + 3] & 0x0F) << 8) | body[k + 4]
                self.pids.setdefault(epid, Pid(epid)).stream_type = stype
                k += 5 + es_len

    def _pes(self, st: Pid) -> None:
        d = bytes(st.pes)
        if len(d) < 9 or d[:3] != b"\x00\x00\x01":
            return
        flags, hlen = d[7], d[8]
        if flags & 0x80 and len(d) >= 14:
            pts = ((d[9] >> 1) & 7) << 30 | d[10] << 22 | (d[11] >> 1) << 15 | d[12] << 7 | d[13] >> 1
            st.pts.append(pts)
            if len(st.pts) > 300:
                del st.pts[:100]
        es = d[9 + hlen:]
        if not self.video.get("width"):
            self._sps(st.stream_type, es)

    def _sps(self, stype: int, es: bytes) -> None:
        i = 0
        while True:
            i = es.find(b"\x00\x00\x01", i)
            if i < 0 or i + 4 > len(es):
                return
            nal_start = i + 3
            j = es.find(b"\x00\x00\x01", nal_start)
            nal = es[nal_start:j if j > 0 else len(es)].rstrip(b"\x00")
            try:
                if stype == 0x1B and nal and nal[0] & 0x1F == 7:
                    self.video.update(h26x.h264_sps(nal))
                    return
                if stype == 0x24 and nal and (nal[0] >> 1) & 0x3F == 33:
                    self.video.update(h26x.h265_sps(nal))
                    return
            except (h26x.SpsError, IndexError, ValueError):
                pass
            i = nal_start

    def summary(self) -> dict:
        es = [p for p in self.pids.values() if p.stream_type is not None]
        v = next((p for p in es if p.stream_type in VIDEO), None)
        a = next((p for p in es if p.stream_type in AUDIO), None)
        fps = None
        if v and len(v.pts) >= 3:
            ts = sorted(set(v.pts))
            d = [(b - x) for x, b in zip(ts, ts[1:]) if 0 < b - x < 90000]
            if d:
                d.sort()
                fps = round(90000 / d[len(d) // 2], 2)
        return {"programs": len(self.programs), "codec": self.video.get("codec") or (STREAM_TYPES.get(v.stream_type) if v else None),
                "width": self.video.get("width"), "height": self.video.get("height"), "profile": self.video.get("profile"),
                "fps": fps, "audio_codec": STREAM_TYPES.get(a.stream_type) if a else None,
                "streams": ", ".join(f"{STREAM_TYPES.get(p.stream_type, hex(p.stream_type))} (PID {p.pid})" for p in es),
                "ts_packets": self.packets, "cc_errors": self.cc_errors, "sync_errors": self.sync_errors, "scrambled": self.scrambled}
