"""GigE Vision Streaming Protocol (GVSP) as a passive listener: joins the multicast group a camera streams to (set up by
the vision application that controls the camera) and measures the stream from leader, payload and trailer packets —
frames, frame rate, incomplete frames, lost packets, bandwidth, image size and pixel format. Pixels are not kept.

It never sends anything to the camera (no PACKETRESEND). Opcare's own implementation, standard library only.
"""
from __future__ import annotations

import asyncio
import socket
import struct
import time
from collections import deque

LEADER, TRAILER, PAYLOAD, ALL_IN, H264, MULTIZONE, MULTIPART, GENDC = 1, 2, 3, 4, 5, 6, 7, 8
PIXEL_FORMATS = {0x01080001: "Mono8", 0x01080002: "Mono8Signed", 0x010C0004: "Mono10Packed", 0x01100003: "Mono10", 0x01100005: "Mono12",
                 0x010C0006: "Mono12Packed", 0x01100007: "Mono16", 0x01080008: "BayerGR8", 0x01080009: "BayerRG8", 0x0108000A: "BayerGB8",
                 0x0108000B: "BayerBG8", 0x0110000C: "BayerGR10", 0x0110000D: "BayerRG10", 0x01100010: "BayerGR12", 0x01100011: "BayerRG12",
                 0x010C002A: "BayerGR12Packed", 0x010C002B: "BayerRG12Packed", 0x0110002E: "BayerGR16", 0x0110002F: "BayerRG16",
                 0x02180014: "RGB8", 0x02180015: "BGR8", 0x02200016: "RGBa8", 0x02200017: "BGRa8", 0x02100032: "YUV422_8",
                 0x0210001F: "YUV422_8_UYVY", 0x0210003B: "YCbCr422_8", 0x02180020: "YUV8_UYV", 0x0220001A: "RGB10", 0x02300033: "RGB16"}
PAYLOAD_TYPES = {0x0001: "image", 0x0002: "raw data", 0x0003: "file", 0x0004: "chunk data", 0x0006: "JPEG", 0x0007: "JPEG 2000",
                 0x0008: "H.264", 0x0009: "multi-zone image", 0x000A: "multi-part", 0x000B: "GenDC", 0x4001: "image + chunks"}


def pixel_format_name(v: int) -> str:
    return PIXEL_FORMATS.get(v, f"0x{v:08X}")


class Frame:
    __slots__ = ("block", "packets", "highest", "started", "bytes")

    def __init__(self, block: int, now: float):
        self.block, self.packets, self.highest, self.started, self.bytes = block, set(), 0, now, 0


class StreamMonitor(asyncio.DatagramProtocol):
    def __init__(self, source_ip: str | None):
        self.source_ip = source_ip
        self.transport = None
        self.frames: dict[int, Frame] = {}
        self.last_block: int | None = None
        self.done = deque(maxlen=400)                    # (time, complete, bytes) of finished frames
        self.counters = {"frames": 0, "frames_incomplete": 0, "frames_skipped": 0, "packets": 0, "packets_lost": 0, "bytes": 0,
                         "foreign_packets": 0}
        self.width = self.height = None
        self.pixel_format: int | None = None
        self.payload_type: str | None = None
        self.last_packet = 0.0
        self.started = time.monotonic()

    def datagram_received(self, data: bytes, addr) -> None:
        if self.source_ip and addr[0] != self.source_ip:
            self.counters["foreign_packets"] += 1            # 2 rule 4: only the camera's packets count
            return
        if len(data) < 8:
            return
        now = time.monotonic()
        self.last_packet = now
        c = self.counters
        c["packets"] += 1
        c["bytes"] += len(data) + 28
        status, block16, fmt_id = struct.unpack(">HHI", data[:8])
        fmt = (fmt_id >> 24) & 0x7F
        if fmt_id & 0x80000000:                              # extended ID: 64-bit block id, 32-bit packet id
            if len(data) < 20:
                return
            block, pid = struct.unpack(">QI", data[8:20])
            body = data[20:]
        else:
            block, pid, body = block16, fmt_id & 0xFFFFFF, data[8:]
        f = self.frames.get(block)
        if f is None:
            if self.last_block is not None and block > self.last_block + 1 and block - self.last_block < 1000:
                c["frames_skipped"] += block - self.last_block - 1         # frames of which not one packet arrived
            if self.last_block is None or block > self.last_block or self.last_block - block > 30000:
                self.last_block = block
            f = self.frames[block] = Frame(block, now)
        f.packets.add(pid)
        f.highest = max(f.highest, pid)
        f.bytes += len(body)
        if fmt == LEADER and len(body) >= 4:
            ptype = struct.unpack(">H", body[2:4])[0]
            self.payload_type = PAYLOAD_TYPES.get(ptype & 0xBFFF, f"0x{ptype:04X}")
            if ptype & 0xBFFF in (0x0001, 0x4001, 0x0009) and len(body) >= 24:
                self.pixel_format, self.width, self.height = struct.unpack(">III", body[12:24])
        elif fmt == TRAILER:
            self._finish(f, now, complete=len(f.packets) == f.highest + 1 and 0 in f.packets)
        # frames that never got a trailer
        for b in [b for b, x in self.frames.items() if now - x.started > 1.0]:
            self._finish(self.frames[b], now, complete=False)

    def _finish(self, f: Frame, now: float, complete: bool) -> None:
        self.frames.pop(f.block, None)
        c = self.counters
        c["frames"] += 1
        lost = f.highest + 1 - len(f.packets)
        if not complete:
            c["frames_incomplete"] += 1
            c["packets_lost"] += max(lost, 1 if 0 not in f.packets else 0)
        self.done.append((now, complete, f.bytes))

    def measure(self, window: float = 5.0) -> dict:
        now = time.monotonic()
        recent = [d for d in self.done if now - d[0] <= window]
        span = min(window, now - self.started)
        fps = None
        if len(recent) >= 2:
            span = max(recent[-1][0] - recent[0][0], 1e-3)
            fps = round((len(recent) - 1) / span, 2)
        elif self.done and now - self.done[-1][0] > window:
            fps = 0.0
        return {"fps": fps, "frames": self.counters["frames"], "frames_incomplete": self.counters["frames_incomplete"],
                "frames_skipped": self.counters["frames_skipped"], "packets_lost": self.counters["packets_lost"],
                "packets": self.counters["packets"],
                "bandwidth_mbps": round(sum(d[2] for d in recent) * 8 / max(span, 1e-3) / 1e6, 3) if recent else 0.0,
                "width": self.width, "height": self.height,
                "pixel_format": pixel_format_name(self.pixel_format) if self.pixel_format is not None else None,
                "payload_type": self.payload_type, "streaming": bool(self.last_packet and now - self.last_packet < 2.0),
                "foreign_packets": self.counters["foreign_packets"]}


async def listen(group: str, port: int, source_ip: str | None, interface: str = "0.0.0.0", guard=None) -> tuple[asyncio.DatagramTransport, StreamMonitor]:
    """Bind the stream port and join the multicast group (a unicast address binds the port only)."""
    if guard is not None:
        guard.check("LISTEN")
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    if hasattr(socket, "SIO_UDP_CONNRESET"):                  # Windows: ignore ICMP port-unreachable reports
        sock.ioctl(socket.SIO_UDP_CONNRESET, False)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if hasattr(socket, "SO_REUSEPORT"):
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        except OSError:
            pass
    for size in (8 << 20, 4 << 20, 1 << 20):                 # as large a receive buffer as the system allows (macOS caps it)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, size)
            break
        except OSError:
            continue
    multicast = 224 <= int(group.split(".")[0]) <= 239
    sock.bind(("" if multicast else group, port))
    if multicast:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, socket.inet_aton(group) + socket.inet_aton(interface))
    mon = StreamMonitor(source_ip)
    tr, _ = await asyncio.get_running_loop().create_datagram_endpoint(lambda: mon, sock=sock)
    mon.transport = tr
    return tr, mon
